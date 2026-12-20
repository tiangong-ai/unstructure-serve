---
docType: runbook
scope: repo
status: current
authoritative: true
owner: unstructure-serve
language: zh-CN
whenToUse: "When testing the optional shared parse scheduler outside production."
whenToUpdate: "When changing cluster contracts, transitions, configuration or lab tooling."
checkPaths:
  - src/cluster/**
  - tests/*cluster*.py
  - deploy/cluster-lab.cfg
lastReviewedAt: 2026-12-20
lastReviewedCommit: 867fd188f9f605b68edd0a22478cdbd11d664abb
---

# 单入口共享队列的隔离验证

**范围**　运行在独立工作树，API 仅监听回环地址。现有应用仍使用本地任务目录与 Celery，不导入集群依赖。两个请求上下文分别负责 API 后端与工作进程临时目录。不要把本实验接入真实客户、模型、NAS 同步目录或正式入库。严禁跨两套后端重投已绑定的任务。

## 一键回归

使用 Linux、Python 3.13、uv、可访问的本机 Docker。预先准备 `postgres:15-alpine` 和 `quay.io/minio/minio:latest` 两个本地镜像。脚本不拉镜像。长期复现实验时记录实际镜像摘要。

```bash
uv sync --locked --extra cluster
.venv/bin/python tests/cluster_lab.py
```

脚本创建两个临时容器并随机映射回环端口，生成临时凭证和私有桶，复制源码和公开模板到临时目录，执行 `tests/test_cluster.py` 后移除容器。测试只使用合成 PDF、真实 PDF 文本提取和页面渲染。用替身生成 SDK 的内容列表和图片描述。普通回归仍按[验证指南](validation.md)执行。脚本入口本身不需要实际的 API key。

集成测试用两份 API 实例和不同的工作会话。检查三种任务、原始与包装结果、未授权和提优、幂等冲突、回执丢失、断点、并发恢复、摘要错误、读者与回收竞争、节点排空、租约回收、过期写拒绝和分波边界。0/1/32/33/65 的批次边界使用小型账本测试，跨主机和进程崩溃须另行演练。

## 独立部署的组成

所有命令在业务仓库根目录执行。需要自行准备隔离数据服务、空私有桶、模板生成的专用应用配置及权限为 0600 的实验 JSON 文件，放在仓库外。禁止把真实凭证放在启动参数、示例或日志。测试容器限制 CPU、内存和进程数，只挂载自己的运行目录与套接字。禁止挂载 GPU 或生产配置。隔离 API 只访问实验数据库和桶，worker 仅在明确许可的推理环境使用实际模型。

| JSON 字段 | 含义 |
|---|---|
| `queue.dsn`、`queue.profile` | 空的测试 PostgreSQL 库及部署版本标识。先显式 init，创建 parse_cluster schema。所有角色使用相同 profile 及模型参数，按配置变化轮换 |
| `queue.lease`、`queue.stage_timeout` | 默认 60 秒执行租约、3600 秒单项硬截止。以数据库时间裁决，进程用单调时钟保守停工 |
| `queue.vision_limit`、`queue.merge_limit` | 同库独立执行上限，各默认 4。每个工作进程最多领取一项 |
| `queue.wave`、`queue.ordinary` | two-stage 与普通 images 每批最大图片数，默认 32、3 |
| `storage.endpoint`、`bucket`、`access_key`、`secret_key`、`region` | 同一 storage 对象内的 S3 参数，region 默认 us-east-1。桶须支持条件写和 SHA256 校验 |
| `clients` | 仅 API 需要。随机高熵 Bearer 字符串作键，至少 24 个可打印无空格 ASCII 字符。值含稳定的 name、modes 数组、urgent 布尔值、在途 window 和单文件 max_bytes。可选 require_key 默认真，require_urgent、monitor、resume 默认假 |
| 业务策略 | JJJ 使用 two-stage，urgent 和 require_urgent 都设真，SCI 只许 parse 且 urgent 为假。窗口分别不超过 13、20，实验从小窗口开始。客户端还要计入未知提交、下载与落盘。更换令牌保留 name |

独立启动示例，每个常驻进程用单独的终端或监督单元。init 与 node 只由实验管理员执行。示例中的 CFG 仅保存私有配置文件的路径。默认 worker 使用真实流水线，**没有隔离推理环境时只执行上述一键回归**。跨机模拟时，在独立测试进程内将 `durable_pipeline._parse_input`、`vision_completion` 分别替换为 `tests/cluster_fixture.py` 的 extract、describe，再构造 Worker。不要修改生产模型或向生产入口发送样本。

```bash
cluster_lab() {
    .venv/bin/python -m src.cluster --config "$CFG" "$@"
}
cluster_lab init
cluster_lab node lab-a --slots 1 --normal 1 --urgent 1
cluster_lab node lab-b --slots 1 --normal 1 --urgent 1
cluster_lab api --port 27751
cluster_lab api --port 27752
cluster_lab reaper
cluster_lab worker lab-a parse vision merge
cluster_lab worker lab-b parse vision merge
haproxy -c -f deploy/cluster-lab.cfg
haproxy -db -f deploy/cluster-lab.cfg
```

单入口为 `http://127.0.0.1:27750`。代理对无凭证 health 期待 401，仅检查 HTTP 进程，并关闭代理重试。带凭证访问 ready 检查桶和近 30 秒各角色登记，按调用方报告 parse、images。它无法证明模型实时可用。网关与数据服务在实验中仍有单点。

## 请求、调度和恢复

- multipart 提交需 Content-Length、Bearer、Idempotency-Key。保留 `/mineru/task`、`/mineru_with_images/task` 的 query 和 `/two_stage/task` 的 form。分别对应内部模式 parse、images、two-stage。按原地址加任务 ID 读取包装结果，或使用 `/tasks/{id}/status` 和 `/tasks/{id}/result`。流式下载前验证整个对象并保留私有文件描述符，临时空间须容纳单次文件。同步接口不在此入口。
- 上传先预登记随机对象键，再按 SHA256 条件写入。任务、对象归属与首个待办同事务提交。同一调用方和模式下同键同指纹返回原 ID，变更返回 409。若响应丢失，用原键请求 `GET /receipts/{mode}`。503 或短时 404 都不能排除仍在提交的事务。只用原键原参数重试。429 按 Retry-After 等待。旧无键模式仅可显式开启，无法保证重试去重。
- 领取时用短事务串行核算容量，按 urgent 优先和到期时间顺序锁定一条可领工作。接单节点在 parse 首领时占用业务名额，执行槽按阶段独立计数。解析重试释放旧接单名额，后续图片及合并可由其他主机执行。先上传阶段文件，再以代次、会话、租约和 epoch 核准提交。单图完成后仅最后一项推进下一批或唯一合并。没有独立 dispatch 服务。
- 续租失败或超过硬截止，专用 CLI 工作进程退出 75，外层须清理整个容器并重建进程。reaper 每两秒检查过期项，短暂 I/O 错误及过期工作最多尝试三次。重复计算可能发生，旧执行无权覆盖结果。失败经授权用 `POST /tasks/{id}/resume?generation=N` 和独立恢复键重试，先验证 parse 检查点，再补缺失图片。版本不符禁止复用。损坏或缺失对象先查备份。
- 有 monitor 授权时 `GET /two_stage/queue_status` 返回 PostgreSQL 就绪工作数，unacked 为已出租工作数，含到期但尚未回收的项。节点扩容先登记再启动进程。排空用同一 node 参数加 `--drain`，不再派新工作，等待已有租约结束。SIGTERM 正常退出，以原参数不带 drain 恢复接单。
- 仅在实验库用 `gc --retention 86400` 演练，单位秒。分批标记终态过期，保留幂等墓碑。下载读取期持有读者记录。未认领对象默认等待 24 小时。停写备份时排空、停止 GC，备份 schema 和引用对象，恢复到空库与独立桶，核对每个引用、SHA256、待办和归属后再启用消费者。退出实验时先撤入口和领取，再停 worker、reaper、API，移除专用容器和临时配置。

## 生产前仍需验证

按阶段验证真正的 SDK、Office 转换、模型能力与并发预算，覆盖混合负载、慢上传、断网、丢失对象和持续运行。纯正文可能没有类型标记，现有 SCI 回收要求至少一个带类型块，须保留失败对账。业务端持久调度、旧任务归属、云端归档和背压不由本服务接管。数据库当前面向可信隔离进程，尚需最小权限、可恢复迁移、主备切换、防双写、对象持久化及限额、入口鉴权防护和容量验收。未经这些验收不得指向正式数据服务。

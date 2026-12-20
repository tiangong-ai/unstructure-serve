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
lastReviewedCommit: 7b31eb21fc44c9ba8a431855ce2fda3ea946da46
---

# 单入口共享队列的隔离验证

**范围**　运行在独立工作树，API 仅监听回环地址。现有应用仍使用本地任务目录与 Celery，不导入集群依赖。两个请求上下文分别负责 API 后端与工作进程临时目录。不要把本实验接入真实客户、NAS 同步目录或正式入库。模型替身测试和显式授权的真实推理验收分开执行。严禁跨两套后端重投已绑定的任务。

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

## 真实推理验收

仅在获准的实验窗口执行。沿用回环代理和专用实验数据服务，禁用替身。Worker 在隔离目录内使用专用锁、CPU ONNX 资产副本和受限的模型访问权限。模型服务地址、权重与路由保持不变。每次仅运行一种 SDK 和一种分页配置，排空后更换 profile。工作进程的启动代码放在 `if __name__ == "__main__"` 下，防止渲染子进程重复启动消费者。

用 `tests/cluster_acceptance.py` 向回环代理提交 normal、advanced、chunk_type 和 return_txt。客户端只构造合成 PDF，不接受文件输入和自定义目标。输出包含原始响应和任务 ID，使用工作树外的私有临时目录，核对后清除。扫描区域的生成需要可用的 DejaVu Sans 字体。

1. 共享推理容量时，先只读采集全部目标实例的排队数和运行数，缺测时停止更新。用原子替换写入本机采样文件，内容为四个数字组成的 JSON 数组，依次为 Unix 秒、等待数之和、单实例最大运行数、运行总数。每两秒一轮。八实例试验门槛为采样小于 6 秒，等待为零，单实例运行不超过 9，总运行小于 56。门槛仅适用于本次规模。客户端只在提交时检查，另在测试 worker 发送每次模型请求前执行相同检查，缺测或持续繁忙时停止补充任务。
2. 先比较 mixed 的三页表格、双栏、含扫描区、超长单页。逐份对比源文件摘要、原响应字段、页码与块类型序列、正文摘要。用业务端原校验器在临时目录执行解码、压缩回读、清洗、分块和 token 限制检查，不接业务数据库或消息系统。
3. 用 short 的六份相同单页文件、不同幂等键，逐档测试 1 至 4 个客户端在途。每档结束才启动下一档。总时间包含等候容量、上传、领取、模型、合并、轮询与取回。单份响应时间从放行后提交算起。相同样本可能受缓存影响，短档不能外推整批真实论文速度。

```bash
.venv/bin/python tests/cluster_acceptance.py --config "$CFG" --headroom "$SAMPLE" --out "$LAB_DIR/mixed" --parallel 2 --batch mixed
.venv/bin/python tests/cluster_acceptance.py --config "$CFG" --headroom "$SAMPLE" --out "$LAB_DIR/short-1" --parallel 1 --batch short
```

新版出现页码漂移时，隔离重启候选进程，设置 `MINERU_LONG_PAGE_PAGINATION=off` 并用 long 重测。关闭分页只能验证页码行为，仍须比对内容和下游块边界。新旧结果禁止混写同一批次。

### 脱敏论文分档测试

使用 `tests/cluster_sustained.py` 单独验证真实推理下的普通解析链路。只有测试进程使用此入口。模型共享时，观察并限制测试负载，保持业务提交与回收继续运行。以下是本次八实例环境的复测条件。

1. 准备工作树外权限为 0700 的 `$LAB_DIR`，放入独立实验配置 `two.json`（0600，桶名前缀 `parse-lab-`，含无 urgent 权限的 sci 实验客户端）。确认回环代理 `127.0.0.1:27750` 只通实验 API。使用独立存储、队列与临时工作进程。锁定既有 MinerU 4.2.3、DocVortex 0.6.24，单进程限制一个并发模型请求。
2. 在 `papers` 子目录预置 `paper11.pdf`、`paper04.pdf`、`paper09.pdf`、`paper06.pdf`、`paper03.pdf`、`paper08.pdf`，数字为页数。使用已授权、预先脱敏的正文节选，覆盖双栏、表格和复杂图形。去除署名、联系信息、可识别页眉页脚、链接、注释、附件与元数据，检查图像和文本层。客户端仅防止明显的输入错误，不能代替脱敏审查。
3. 另行运行只读采样器，约每 1.5 秒原子替换 `obs`。格式为 14 个非负数的 JSON 数组，依次为 Unix 秒、推理等待总数、单实例最大运行数、运行总数、三台生产节点的 CPU 百分比（后两台兼做实验）、urgent 队列长度和、normal 队列长度和、活跃的提交回收服务数、重启次数和、最近五分钟发布数、业务健康标志、允许推理标志。采样器核对所有来源均新鲜、重启计数未变、后两台 CPU 均低于 76%、urgent 为零、normal 小于 4、六个服务均活跃且五分钟至少发布 170 份，才置业务健康为 1。额外满足推理无排队、单实例最多 9、总运行数小于 56 才允许推理。**实验 worker 每次发模型请求前也须检查许可**。数据缺失、超过 5 秒或存在 `pause` 文件就暂停放行。客户端不提供采样器或工作进程限流。持续阻塞、错误或生产异常时停止升档并对账。
4. 先用 `--once` 完成一轮预热。用独立组名逐档运行。总在途上限 4、6、8、10、12 分别对应两机的普通解析槽数 3+1、4+2、5+3、7+3、8+4。每次排空、核对业务保护和结果后再按下一档调整实验槽与工作进程。禁止使用业务凭据提交。

```bash
.venv/bin/python tests/cluster_sustained.py --lab "$LAB_DIR" --group warm --parallel 4 --seconds 900 --once
.venv/bin/python tests/cluster_sustained.py --lab "$LAB_DIR" --group c4 --parallel 4 --seconds 900
```

按文件列表顺序循环分配，每份用独立幂等键。每个在途位置下载并校验结果后才补下一份。每档从空队列计时，900 秒内完成的页数和份数除以 15，包含让行。另报从开始到全部排空的页速，以及放行后从提交到读回校验的单份 P50、P95。预热不参与排名。重复样本可能命中缓存，最后一轮的样本构成和生产负载也可能变化。比较时保留完整样本轮数、窗口分段与保护触发比例。

每组的 `results.jsonl` 记录页数、时序和摘要，`summary.json` 汇总吞吐，`end` 表示客户端正常完成。用编号响应逐份离线运行消费端解码、压缩回读、清洗与分块，不能向实际业务入库。异常退出先查实验待办和终态，禁止直接叠加下一轮。最终仅保留汇总，清理输入、响应和所有私有临时文件。

### 4.2.3 到 4.4.6 的兼容性

2026-12-20 的合成回归使用相同 CPU ONNX 资产和同一外部 VLM 路由。应用 SDK 由 MinerU 4.2.3 / DocVortex 0.6.24 切到测试目录里的 4.4.6 / 0.8.13。原应用锁文件不变。两组的 `mineru-vl-utils` 都是 2.0.9。

表格、双栏与扫描区域样本的整个 result 一致。long 样本从单页 16 块变成三页 22 块，消费端仍能解码，清洗后的 9 个分块内容发生变化。按 [4.4.0 发布说明](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.4.0-released)关闭自动分页后重测，页码、块、正文和清洗结果全部恢复一致。参考 [4.4.6 发布说明](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.4.6-released)核对渲染和 DocVortex 要求。

保留原批次 SDK，另建候选版本和独立 profile。需要保留物理页码时，候选进程统一关闭长页自动分页。核对标题、页眉页脚、跨页表格及页码定位后再决定是否为新批次更新锁文件。保持原模型名称并不能固定 SDK 生成的内容。

## 生产前仍需验证

扩大版式覆盖，另测 Office 转换、混合负载、慢上传、断网、丢失对象和持续运行。纯正文可能没有类型标记，现有 SCI 回收要求至少一个带类型块，须保留失败对账。业务端持久调度、旧任务归属、云端归档和背压不由本服务接管。数据库当前面向可信隔离进程，尚需最小权限、可恢复迁移、主备切换、防双写、对象持久化及限额、入口鉴权防护和容量验收。未经这些验收不得指向正式数据服务。

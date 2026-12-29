---
docType: runbook
scope: repo
status: current
authoritative: true
owner: unstructure-serve
language: zh-CN
whenToUse: "When configuring or testing the optional shared parse scheduler."
whenToUpdate: "When changing cluster contracts, transitions, configuration or lab tooling."
checkPaths:
  - src/cluster/**
  - tests/*cluster*.py
  - deploy/cluster-lab.cfg
lastReviewedAt: 2026-12-23
lastReviewedCommit: 35430b86a5ea2a4a217e23d6f9d4ab4f4e226891
---

# 单入口与整份文档调度

网关只决定整份文件去哪个节点。原服务保持现有 FastAPI、Celery、本地检查点及模型配置。各节点继续通过已配置的 GPUStack 入口使用模型。业务端的提交、回收与入库策略在各自仓库维护。下文实验必须与生产隔离。

## 文档工作台

可选的 `deploy/gateway-web/` 静态客户端与网关共用一个 HTTPS 来源。浏览器访问 `/` 进入工作台，`/#api` 查看示例。连接时以项目的 Bearer 密钥请求 `GET /ready`。密钥、文件和任务记录只保留在当前页面内存中，断开或刷新后需重新连接。任务在服务端继续执行，离开前复制任务 ID，可按同一项目身份重新查询。

一次提交一个文件，默认纯解析、`advanced` 和 `normal`。两种图片增强模式和加急队列取决于项目权限。上传响应丢失时先凭原键查回执，原键重试由用户明确触发。轮询只请求状态，点击下载时才读取结果。部署边界见 [部署说明](mineru_4_upgrade_usage.md#可选的文档工作台)。

## 调度周期

调度器每轮用一次 Redis 流水线读取在途 ID 和两条优先级队列是否有积压。队列为空时跳过节点选择和领取事务，仍须检查已派任务。看到积压后继续由原领取事务复核优先级和容量。读完后才入队的任务在下一轮可见。

空闲轮次等待 150 毫秒，有在途或排队任务时等待 50 毫秒。收到节点任务 ID 后，成功查单与下一次检查之间至少间隔 200 毫秒。失联或操作异常仍退避 500 毫秒。每个任务同时至多有一次调度器发起的节点操作。调度器心跳约每秒写一次，有效期 5 秒。节点状态接口的请求频率会增加，评估时一起观察节点 CPU、状态请求量与取回延迟。

## 一键回归

使用 Linux、Python 3.13、uv 和 PATH 中的 redis-server，执行以下命令。

```bash
uv sync --locked --group dev
.venv/bin/python tests/cluster_lab.py
```

脚本只复制源码、测试和配置模板，在私有临时目录中启动回环 Redis、两个 HTTP 节点和两个真实 Celery solo worker。两个节点使用不同队列和本地任务目录。SDK 提取、图片推理、模型健康与下游分发由测试替身处理。真实执行上传、鉴权、回执、分配、HTTP 转发、Celery 解析任务、文件校验、组装及下载。覆盖断线、响应丢失、过期、迟到结果、排空、并发窗口、幂等冲突和跨入口查询。测试不需要生产配置、客户文档或 GPU。

## 实验部署

1. 每个节点使用独立的测试应用、Celery 队列、结果后端、本地工作目录和锁目录。建议每个节点单独使用一个 Redis 实例或逻辑库，避免 Celery 消费到其他节点的本地任务 ID。节点须运行全部所需的本地解析、普通后处理及 two-stage 工作进程。节点内部 API 只允许网关访问，使用独立 Bearer。模型沿用获准的配置，未获准时仅运行上述替身测试。
2. 网关调度使用单独的 Redis 逻辑库和独立命名空间。启用持久化、备份和禁止淘汰，限制访问。仅保存任务归属、窗口、回执摘要、队列、心跳和必要状态。网关主机的多个 API 进程和一个 dispatch 进程共用同一私有暂存目录。文件锁防止同一目录并行运行两个调度器。不要把同一命名空间分配给不同磁盘的网关。
3. 在工作树外准备权限为 0600 的 UTF-8 JSON 文件，通过 `CFG` 指向它。以下只描述结构，节点端口和容量仅作实验示例。用独立随机凭证替换示例占位符。远程链路应使用受信任的 TLS 或专用隧道，禁止客户端指定转发地址。

```json
{
  "namespace": "parse-lab-example",
  "redis_url": "redis://127.0.0.1:16379/7",
  "spool": "../private-gateway/inputs",
  "outage": 180,
  "deadline": 7200,
  "retention": 86400,
  "failover": true,
  "nodes": {
    "alpha": {"url":"http://127.0.0.1:27761","token":"<node-a>","slots":8,"normal":5,"urgent":3},
    "beta": {"url":"http://127.0.0.1:27762","token":"<node-b>","slots":4,"normal":3,"urgent":1,"drain":false}
  },
  "clients": {
    "<replace-with-random-sci-token>": {
      "name":"sci","modes":["parse"],"urgent":false,"window":8,"max_bytes":40000000
    },
    "<replace-with-random-jjj-token>": {
      "name":"jjj","modes":["two-stage"],"urgent":true,"require_urgent":true,"require_key":true,
      "window":4,"max_bytes":40000000
    }
  }
}
```

在仓库根目录分别运行两个进程。两个进程使用同一配置和相同工作目录。

```bash
.venv/bin/python -m src.cluster --config "$CFG" dispatch
.venv/bin/python -m src.cluster --config "$CFG" api --port 27750
```

API 只绑定回环。双 API 实验使用 27751 和 27752 各一份，再按 `deploy/cluster-lab.cfg` 启动隔离代理监听 27750。健康检查不应提交任务。凭证校验发生在 multipart 解析前。

## 本机授权管理

在网关主机使用与 API 相同的系统账号。授权文件独立于节点凭证，管理命令只需 Python 标准库。网关主配置的 `clients` 支持原有内联对象或授权文件的绝对路径字符串。内联模式只在启动时加载，旧实验脚本仍使用内联配置。

在工作树外的本机私有目录初始化。下面的 `CFG` 是已有网关配置文件的路径。目录权限设为 0700。首次迁移前在原机保留私有备份。

```bash
umask 077
PRIVATE="$(dirname "$(realpath "$CFG")")"
STORE="$PRIVATE/access.json"
gateway_access() {
  .venv/bin/python -m src.cluster.access --store "$STORE" "$@"
}
gateway_access init --from-config "$CFG"
gateway_access list
```

新环境使用 `gateway_access init` 创建空文件。初始化拒绝覆盖已有文件。导入保留原身份、权限和原令牌，旧密钥沿用无到期日设置。同名身份若策略不同，先确认归属。检查导入后用授权文件绝对路径字符串替换主配置的整个 `clients` 对象，保持其他字段不变。第一次启用需切换 API，先核对在途任务和原凭证。无需改动调度器或清理队列。

```bash
gateway_access create reports --out "$PRIVATE/reports.token"
gateway_access set reports --modes parse --queue both --window 2 --max-mib 128
gateway_access issue reports --out "$PRIVATE/reports-next.token" --days 90
gateway_access list
# 用新钥确认就绪、回执和取件后，将 OLD_ID 替换为 list 中的旧密钥编号。
gateway_access revoke OLD_ID
```

- 每个独立调用方使用唯一项目名。新项目默认仅允许 `parse`、普通队列、1 份在途和 32 MiB 单件，强制幂等键，没有监控和恢复权限。可在 `create` 或 `set` 中选择 `--modes parse images two-stage` 的子集。`--queue normal` 仅普通，`both` 允许两种，`urgent` 强制加急。未传的策略项保持不变。
- `create` 和 `issue` 仅将新密钥写入不存在的私有文件，默认有效 90 天。`list` 显示策略、编号、状态和 UTC 到期时间，无法还原密钥。原机私密交付后按项目保管密钥，勿粘贴到日志或命令行。定期按到期时间提前轮换。
- 同项目所有密钥共用权限、任务、回执和窗口。轮换须用 `issue`，不同人员需要任务隔离时分别 `create`。吊销不可撤销，移除全部访问时须逐把吊销。已受理任务继续执行，后续查询需该项目的有效密钥。
- 每个新请求读取同一份本地快照。命令串行写入并原子替换，无需重新加载进程。授权文件只保存令牌摘要、策略和密钥元数据。文件缺失、权限过宽或内容损坏时，带凭证的请求返回 503。检查文件属主、权限和完整性，恢复时避免重新启用已吊销的密钥。

## 请求、分配与故障恢复

- 三个 POST 接口为 `/mineru/task`、`/mineru_with_images/task`、`/two_stage/task`。沿用原表单与 query，仍支持原来的 GET 包装、`/tasks/{id}/status` 和 `/tasks/{id}/result`。入口返回统一 ID，内部节点 ID 只用于代理。下载在原节点校验后直接转发，节点掉线时返回不可用，结果不会复制到其他节点。网关不代理同步接口。
- 每个调用方使用独立 name。默认要求 Idempotency-Key，按调用方、模式和键隔离。相同文件名、内容与参数重试返回同一 ID，冲突为 409。上传先在网关持久化原件和参数，再以 Redis WATCH/MULTI 原子登记回执、窗口及队列。窗口含排队和执行中的任务，满时返回 429。提交不确定时按同一键查 `GET /receipts/{mode}` 或同键重试，不能换键。仅为兼容旧客户端才显式设 require_key 为 false，此时响应丢失可能导致重复。
- Redis 提交回包丢失时，网关核对同一回执、新建 ID、调用方及指纹，完全匹配才确认。客户端未收到 HTTP 回包时仍需用原键查回执。two-stage 的路径为 `GET /receipts/two-stage`，请求头携带原 Idempotency-Key 和原身份。
- 节点显式配置 urgent 时，normal、urgent 是相互独立的非负整数名额，两者之和必须等于正整数 slots。按同级在途数占该级名额的比例选节点，先派 urgent。同级满时保留排队，另一等级有余量仍可派单。重启后用 active 关联原任务的优先级计算，原在途 ID 不变。移除旧策略前先排空需改归属的客户端。调度器和 API 使用相同配置。
- 未配置节点 urgent 字段时沿用共享计数，普通任务受 normal 限制，紧急任务最多用到 slots。两种方式都不抢占已运行任务。文件名额只统计经过网关的任务，CPU、节点进程与模型仍共享。监控凭证须有 monitor 权限，`GET /two_stage/queue_status` 仅展示网关排队、已分配文件和各节点占用。
- `GET /health` 只确认 API 进程。`GET /ready` 检查调度心跳和适合该调用方的就绪节点。调度每约 8 秒探测节点 `/ready`，该探测覆盖节点 API、VLM 端点连通性与节点本机 `MinerU-4_models_onnx` 必需文件就绪状态，不能保证全部 Celery 消费者就绪。上线前要以真实任务验收。
- 网关入口在持久化原件前只读文件头校验扩展名与魔数，伪装为 PDF 的 HTML 错误页或空文件直接返回 400，不占用暂存或并发窗口。调度器重启后根据 active 中的记录继续查询。转发回执不明确时用原节点、原代次幂等键重试。持续失联达到 outage 秒且有其他就绪节点时，默认第一次可从网关原件重新排队，优先换节点，统一 ID 不变。节点明确返回 `error_kind=InvalidInput`（例如损坏/加密 PDF）时直接以 `InvalidInput` 终态失败，不重派；若返回普通 `NodeFailure`，调度器会立即复探该节点 `/ready` 并在 `generation=0`、开启 `failover` 且存在其他就绪节点时重派一次，避开原节点。代次校验阻止旧结果覆盖。网络分区下可能发生重复计算。若不允许自动重算，设 failover 为 false。单次分配超过 deadline 秒、已重派后再次失败/失联或没有候选时，按失败处理。
- 失败后的人工恢复需要 resume 权限、独立幂等键和 `POST /tasks/{id}/resume?generation=N`。同一恢复键和代次可重试。新代次从原文件开始，每个节点只复用本机同一内部任务的检查点。已成功的任务固定回原节点取件。失联时恢复原节点和任务目录，不能把原地址改指空节点。
- 终态保留 retention 秒后清理网关原件和参数并保留过期回执；节点结果由原有本机保留策略管理，期限应覆盖取件窗口。Redis 提交异常或进程在上传中断时可能留下未登记目录。停写后核对文件夹 UUID、回执和任务记录再处理，禁止按文件年龄直接删除。长期运行需规划回执容量和归档。备份须同时覆盖 Redis、网关输入与节点本地目录，网关磁盘及 Redis 仍为故障点。

## 扩容与回退

新增节点时先独立验收模型配置、消费者、私有凭证和本地结果，再加入 nodes。节点名和 URL 固定。更新网关配置后逐个重启 API，再重启调度器。缩容先设 drain 为 true，保留原地址以回收结果。确认无在途且保留期结束才移除。回退时停止新提交，继续处理已登记任务和下载，排空后停 dispatch 和 API。不要跨入口重投或清空 Redis。

## 真实推理验收

仅在获准的隔离实验窗口执行。禁用替身，保留原模型、权重和路由。每次只比较一种变量。节点的文件并发、每进程模型并发、ONNX 线程和 CPU 配额均单独记录。使用上面的私有网关配置和实验命名空间。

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

1. 准备工作树外权限为 0700 的 `$LAB_DIR`，放入上述配置 `two.json`，使用 parse-lab- 前缀和无 urgent 权限的 sci 实验客户端。确认 27750 只通实验 API。保持 MinerU 4.2.3 和 DocVortex 0.6.24。受保护的单请求实验与生产同参数验证分开记录。
2. 在 `papers` 子目录预置 `paper11.pdf`、`paper04.pdf`、`paper09.pdf`、`paper06.pdf`、`paper03.pdf`、`paper08.pdf`，数字为页数。使用已授权、预先脱敏的正文节选，覆盖双栏、表格和复杂图形。去除署名、联系信息、可识别页眉页脚、链接、注释、附件与元数据，检查图像和文本层。客户端仅防止明显的输入错误，不能代替脱敏审查。
3. 另行运行只读采样器，约每 1.5 秒原子替换 `obs`。格式为 14 个非负数的 JSON 数组，依次为 Unix 秒、推理等待总数、单实例最大运行数、运行总数、三台生产节点的 CPU 百分比（后两台兼做实验）、urgent 队列长度和、normal 队列长度和、活跃的提交回收服务数、重启次数和、最近五分钟发布数、业务健康标志、允许推理标志。采样器核对所有来源均新鲜、重启计数未变、后两台 CPU 均低于 76%、urgent 为零、normal 小于 4、六个服务均活跃且五分钟至少发布 170 份，才置业务健康为 1。额外满足推理无排队、单实例最多 9、总运行数小于 56 才允许推理。**实验 worker 每次发模型请求前也须检查许可**。数据缺失、超过 5 秒或存在 `pause` 文件就暂停放行。客户端不提供采样器或工作进程限流。持续阻塞、错误或生产异常时停止升档并对账。
4. 先用 `--once` 完成一轮预热。用独立组名逐档运行。仅在独立节点上调整实验容量，客户端并发支持 4 至 12。排空并核对业务保护和结果后再升档。禁止使用业务凭据提交。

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

本版先在隔离环境完成调度和接口回归。真实推理、长期混合负载、生产切流、入口磁盘故障和数据恢复仍需另行验收。早期 SDK 对比只用于版本决策，旧调度实验的吞吐量不能代表本版。

---
docType: runbook
scope: repo
status: current
authoritative: true
owner: unstructure-serve
language: zh-CN
whenToUse: "When initializing, starting, stopping, upgrading or recovering the deployment."
whenToUpdate: "When runtime versions, configuration, process groups or recovery behavior change."
checkPaths:
  - deploy/**
  - src/config/**
  - .env.example
  - pyproject.toml
  - uv.lock
lastReviewedAt: 2026-12-23
lastReviewedCommit: 28c2c8587ffebf17ff9a934cef1d55eb463f0b81
---

# 部署、维护与恢复

[cluster 隔离验证](cluster.md) 通过独立网关和调度进程接入测试节点的异步 API，不加入本手册的应用或模型进程组。双 API 测试才使用 `deploy/cluster-lab.cfg`，不替换现有监听或代理。

仓库应用基线为 Python 3.13.15、MinerU 4.2.3、DocVortex 0.6.24、mineru-vl-utils 2.0.9 和 CPU ONNX。大模型由独立 Docker vLLM 提供，GPUStack 与原生模板的模型镜像使用 MinerU 4.1.4。应用依赖以 uv.lock 为准，不在应用环境安装 vLLM。模板更新不会自动切换运行中的环境或模型，部署时另核对实际版本与镜像。接口选择见 [README](../README.md#如何调用)，验证方法见[验证指南](validation.md)。

所有 shell 命令在仓库根目录执行，文件示例使用相对路径。跨进程或容器的共享目录由部署配置决定，必须指向同一位置；本文不预设机器目录。

## 可选的文档工作台

已启用共享网关的环境可以通过 HTTPS 前置代理提供工作台。只把 `deploy/gateway-web/index.html` 映射为 `/`，其余五个文件 `app.js`、`api.js`、`style.css`、`mark.svg`、`papers.svg` 分别映射为同名的 `/web/` 资源，仅允许 GET 和 HEAD。不要开放目录或将其他路径回退为首页。静态内容不含凭证，限制脚本、样式、图片和连接为同源，禁止嵌入。保留现有 API 的 Bearer 验证、方法与路径限制。

在隔离端口验证页面、鉴权和既有任务取件后，按同一版本整体切换静态文件和平滑重载前置代理。回退时只撤销静态映射或恢复原版本。不要变更集群身份、Redis、暂存目录或应用进程。

## 首次安装

准备 Linux、NVIDIA 驱动及 Container Toolkit、Docker Compose 2.24.4+、PM2 和 uv。Compose 需要已注册的 nvidia runtime，三卡模板要求 GPU 0/1/2 可用，四卡模板要求 GPU 0/1/2/3 可用。Python 由 uv 管理，不替换操作系统 Python。

```bash
sudo apt install -y libmagic-dev poppler-utils libreoffice fontconfig fonts-noto-cjk pandoc graphicsmagick
uv python install 3.13.15
uv sync --locked --group dev
mkdir -p .secrets
cp -n deploy/secrets.example.toml .secrets/secrets.toml
cp -n .env.example .env
```

根据实际部署填写 .env 与私有 TOML。即使凭证主要来自环境变量，仍需保留 TOML 中 FASTAPI、OPENAI、GOOGLE、VLLM 必需段落。已有部署合并配置，保留凭证、模型缓存和结果。

Celery 需要 Redis；图片增强另需独立多模态服务。本仓库的 PM2 配置不负责创建这两个依赖，先确认其可用地址、认证和归属。已有服务直接复用；新建依赖按各自运维方式管理，不因本项目重启而重建共享实例。

### Office 字体

各解析节点在项目根目录运行 `install -d -m 700 output/office-fonts`，放入已授权的仿宋（simfang.ttf）、楷体（simkai.ttf）、仿宋_GB2312、楷体_GB2312 和方正小标宋简体。标准版和 GB2312 版可同时安装，按文档指定的字体名称匹配。目录由 Git 忽略，随部署单独保留，清理结果时排除它。缺少专用字体时可用系统 Noto CJK，也可把 Noto CJK 连同许可放入该目录。更新后刷新缓存并核对字体内部名称及实际匹配路径。

```bash
FONTCONFIG_FILE="$PWD/deploy/office-fonts.conf" fc-cache -f output/office-fonts
for family in 仿宋 FangSong 楷体 KaiTi 仿宋_GB2312 楷体_GB2312 方正小标宋简体 宋体 黑体; do
  FONTCONFIG_FILE="$PWD/deploy/office-fonts.conf" fc-match -f '%{family} %{file}\n' "$family"
done
```

服务只为 LibreOffice 子进程加载 deploy/office-fonts.conf，已有 FONTCONFIG_FILE 覆盖优先。仅更新字体文件时，下次转换即生效。用包含五种字体的文档转 PDF，通过 pdftohtml -xml -fontfullname 核对各段实际字体，用 pdftotext 核对文字。别名和缺字回退保留系统匹配，替换可能改变换行与页码。

当带嵌入字体的 DOCX/DOCM 文本层严重缺失时，服务仅在临时副本中解除嵌入引用重试一次。两轮共用 MINERU_OFFICE_CONVERT_TIMEOUT_SECONDS。重试后覆盖仍不足会失败，核对源文档可见内容、隐藏文字、字体和 Poppler，再决定是否恢复。回退时排空受影响的解析进程，切回原版本，再逐个恢复消费者和 API。已完成的解析检查点不会重做，要重新解析请创建新任务。

### CPU 小模型

```bash
MINERU_MODEL_SMALL_BACKEND=onnx MINERU_MODEL_ONNX_DEVICE=cpu \
  uv run mineru-kit models download --tier basic --small-backend onnx --source modelscope
MINERU_MODEL_SMALL_BACKEND=onnx MINERU_MODEL_ONNX_DEVICE=cpu \
  uv run mineru-kit models verify --tier basic --small-backend onnx
```

如需覆盖模型目录，在部署配置中设置 MINERU_HOME。Docker 模型及下载缓存使用命名卷，与应用小模型目录分开。

## 配置规则

应用配置优先级为 **进程环境 > .env > TOML 回退值**。PM2 env 属于进程环境，load_dotenv 不会覆盖它；部分空字符串会回退到 TOML，不表示清除原配置。模型启动器对 Docker 端口与显存键有明确例外：先清除历史 PM2 环境覆盖，再让 Compose 读取仓库 `.env`。Python 读取 `.env` 不会替 shell 导出变量。

小模型执行固定为 CPU ONNX。API、普通 worker、全部 parse worker 和直接服务调用都需使用 `MINERU_MODEL_SMALL_BACKEND=onnx`、`MINERU_MODEL_ONNX_DEVICE=cpu`。适配层读取 `.env` 后只补缺失值，并在首次使用上游 `get_config()` 时检查实际配置；已有进程环境的 gpu/auto/torch 不会被覆盖，而是作为不支持的执行配置拒绝。修改 `.env` 不能覆盖 PM2 中的旧值，也不能重置进程已经缓存的 SDK 配置，须排空并重载受影响组件。直接执行上游 `mineru-kit` 不经过本服务的运行策略，按上例显式传入 CPU 环境。

| 配置 | 代码缺省或部署模板 | 作用 |
| --- | --- | --- |
| MINERU_DEFAULT_TIER | advanced | 直接 SDK 服务调用的兜底；HTTP 缺省固定 advanced |
| MINERU_DEFAULT_METHOD | auto | SDK ocr_mode，可选 auto/txt/ocr |
| MINERU_MODEL_SMALL_BACKEND | 代码缺省及模板 onnx | 本服务仅接受 ONNX 小模型后端 |
| MINERU_MODEL_ONNX_DEVICE | 代码缺省及模板 cpu | 本服务仅接受 CPU，拒绝 auto/gpu；大模型 vLLM 仍在 GPU |
| MINERU_TELEMETRY_DISABLED | 部署模板 1 | 禁用上游默认开启的可选 Doclib 遥测；当前无状态 parser 不使用 Doclib |
| MINERU_INTRA_OP_NUM_THREADS / MINERU_INTER_OP_NUM_THREADS | .env.example、API 和 parse 模板 16/1 | 每个 ONNX 模型会话线程数 |
| MINERU_MODEL_VLM_SERVER_URL | 模板 http://127.0.0.1:30000 | MinerU 模型端点，不是业务 API 或独立图片模型 |
| MINERU_MODEL_VLM_MODEL | 模板 mineru4 | 容器公开模型名 |
| MINERU_MODEL_VLM_API_KEY | 可选 | 解析模型认证，需与服务端一致 |
| MINERU_MODEL_VLM_HTTP_TIMEOUT / MINERU_MODEL_VLM_MAX_CONCURRENCY | 模板 600 秒 / 8 | 每个解析进程的模型请求预算 |
| MINERU_PROCESSING_WINDOW_SIZE | 模板 64 页 | 内部窗口，不是文件页数上限 |
| MINERU_PARSE_SLOTS | 代码及模板 3 | 本机同步、公共解析与旧解析消费者的共享实际解析上限 |
| MINERU_PARSE_SLOT_DIR | 未设置时使用系统临时目录中的 tiangong_mineru_parse_slots | 参与进程必须使用同一锁目录 |
| MINERU_PARSE_SLOT_WAIT_SECONDS | 代码及模板 1800 秒 | 等待共享槽位的上限；计入 scheduler hard timeout |
| MINERU_SCHEDULER_WORKERS / GPU_IDS | 模板 3 / 0 | 每个应用调度池的派发进程数 / 池标识；不控制 Docker GPU |
| MINERU_DOCKER_GPU_MEMORY / MINERU_DOCKER_GPU_MEMORY_MODEL4 | 单卡/三卡缺省 0.10；四卡缺省 0.45 | vLLM 启动空闲显存检查；未固定 KV 时还参与 KV 容量计算 |
| MINERU_DOCKER_KV_CACHE_MEMORY_BYTES / MINERU_DOCKER_KV_CACHE_MEMORY_BYTES_MODEL4 | 单卡默认未设置；三卡/四卡默认每卡 3221225472 字节（3 GiB） | 可用正整数字节数覆盖；显式设为空值可恢复按比例计算 KV 容量 |
| CELERY_BROKER_URL / CELERY_RESULT_BACKEND | 模板为本机 Redis DB 0 | 节点内 API 与 worker 必须一致，跨节点用不同 Redis 实例或 DB |
| CELERY_SHARED_PARSE_QUEUE | 代码及模板 queue_parse_shared | 三个异步入口共用，API 与公共解析 worker 的配置值一致 |
| CELERY_VISIBILITY_TIMEOUT / CELERY_RESULT_EXPIRES | 模板 21600 / 86400 秒 | 三个 app 共用的 Redis 消息确认期限 / 结果保留时间；任务执行期限独立设置 |
| MINERU_TASK_STORAGE_DIR | 未设置时使用系统临时目录中的 tiangong_mineru_tasks | 旧任务临时工作区 |
| MINERU_JOB_STORE_DIR | 未设置时使用仓库 output/jobs | 新任务的持久输入、检查点和结果，本机 API、worker 和恢复进程共用 |
| MINERU_HANDOFF_RECOVERY_INTERVAL_SECONDS / MINERU_HANDOFF_RECOVERY_LIMIT | 30 秒 / 64 条 | 自动补交接扫描间隔 / 每轮处理上限 |
| MINERU_VISION_WAVE_SIZE | 代码及模板 32 | two-stage 每波派发的缺失图片数 |
| VLLM_BASE_URLS / VISION_* | 按部署填写 | 独立图片描述模型；采样与并发见调优指南 |

HTTP 的 tier 支持 flash/basic/standard/advanced。直接调用兼容的旧 backend 仅用于映射档位，不恢复本机大模型引擎。完整依赖维护方法见[依赖指南](dependencies.md)。

### 超时区别

- scheduler 的全局 hard timeout 代码缺省为 600 秒；.env.example 将普通/图片解析设为 1800 秒。API PM2 env 也显式设为 1800 秒；公共解析 worker 读取自身环境及 .env，需逐进程核对有效值。
- 科研 API 模板的 HTTP 等待为 110 秒、子进程 hard timeout 为 300 秒；Office 转换模板为 600 秒。
- Gunicorn timeout/graceful_timeout 缺省为 1900 秒，API PM2 停止窗口为 1900 秒。worker PM2 停止窗口也为 1900 秒，模型 PM2 为 70 秒、容器为 60 秒。
- 持久 two-stage 的转换/parse 通过隔离子进程执行，MINERU_TWO_STAGE_HARD_TIMEOUT_SECONDS 缺省回退任务预算 1800 秒；普通/图片任务分别读取对应 hard timeout。该预算包含排队槽位和结果传输，不含所有后续图片请求；客户端等待和 PM2 停止窗口均不能替代执行期限。千页任务还需检查消息确认和结果保存期限，见[长任务准入](performance-tuning.md#12-4001000-页整本批量的专项准入)。

## 启动与维护

如果模型由 GPUStack 托管，应用配置参考 `deploy/gpustack/application.env.example`，启动使用 app4 与 ordinary，模型生命周期交给 GPUStack。本文 model/model4、原生 Compose 和按本机 GPU 数选组的步骤只用于独立部署；共享模型部署按 [GPUStack 手册](gpustack-workers.md)操作。所有节点使用相同应用提交和锁文件，主机差异留在私有配置。

### 持久任务恢复与磁盘保留

新异步任务将原始输入、整本解析检查点、单图结果及最终业务 JSON 保存在 `MINERU_JOB_STORE_DIR`，缺省仓库 `output/jobs`。部署应使用可靠持久磁盘，API 和全部 worker 解析到同一路径；备份时包含该目录。旧任务仍使用原临时工作区和 Redis 结果，不自动迁移。

恢复依赖完成阶段的原子文件及本机文件锁。解析在完成前被中断时，仍需重做整本解析；已完成解析但图片失败时，可以在执行配置匹配的前提下复用解析及已完成图片。profile 包含 MinerU/DocVortex 版本、`small_backend`、`onnx_device`、模型、prompt 和采样等设置；4.1.4 应用检查点不能直接在 4.2.3 应用 resume，即使两边都使用 CPU。需要续算旧任务时恢复原代码、锁文件及配置，或明确创建新任务，不手工补字段或重算旧 manifest 摘要。同名模型替换权重时更新 `MINERU_EXECUTION_PROFILE_REVISION`，客户端无法自行识别服务端权重更换。

```bash
# 仅显示身份、状态和阶段，不打印原文、请求参数或错误正文
uv run python -m src.scripts.manage_jobs list

# 首次发布未确认，或完成解析但后续交接未确认：沿用原代次恢复
uv run python -m src.scripts.manage_jobs recover "$TASK_ID"

# 修复失败原因并确认没有活跃阶段后：增加代次，复用完成阶段
uv run python -m src.scripts.manage_jobs resume "$TASK_ID"

# 默认仅预览；核对保留策略与已下载结果后再 --apply
uv run python -m src.scripts.manage_jobs gc --retention-days 7
uv run python -m src.scripts.manage_jobs gc --retention-days 7 --apply
```

`publication` 记录首次发布。公共解析完成后另记本代 `handoff`（`pending` / `uncertain` / `published`）；首次发布已确认、当前代已进入 STARTED、有有效解析检查点且后续发布还未确认时，`recover` 在同代补交接。后续发布最多重试两次，仍不确定时保留 STARTED、`handoff=uncertain` 和已解析产物。接收方已取到消息时可确认交接。进程中断且没有检查点，或后续已标记发布但消息丢失时，确认原因和没有活跃阶段后用 `resume` 新开代次。已成功、已过期或有活跃阶段的任务拒绝 `resume`。恢复期间保留任务 ID 和输入，broker 恢复后再处理。

生产 `app` / `app4` 包含 `parse-handoff-recovery`，可通过 `./deploy/manage.sh start handoff-recovery` 单独管理，入口为 `.venv/bin/python -m src.services.handoff_recovery`。它在同一持久目录中读取初次发布前写入的 `.handoffs` 任务及代次索引，轮转检查索引，沿用同代补交接条件。resume 后即使有旧代检查点，新代仍须先在公共队列等待领取并进入 STARTED，恢复进程不会提前交接处于 PENDING 的任务。已结束、旧代次和已确认交接的索引会被移除。该进程不会重做解析或自动重发首次发布未确认的任务。发现 handoff 长时间停在 pending/uncertain 时，检查恢复进程状态、其日志、broker 和磁盘可用性；按同一 task ID 查询及人工恢复。

清理仅处理超过保留期的 SUCCESS/FAILURE，执行中或下载中的共享租约会阻止删除；保留身份墓碑，避免旧幂等键意外创建新任务。默认未配置自动定时清理；需要周期执行时由运维按容量设置，不能无差别删除共享目录。失败且需要续算的任务应在保留期内恢复。Redis 的 `CELERY_RESULT_EXPIRES` 控制阶段引用/chord 与旧任务结果，不控制新任务的磁盘保留期。

公共解析可在图片后处理积压时继续执行。应对子队列最老等待时长、未完成任务及任务目录可用空间设告警阈值，按本机文件体积和正常后处理速率校准。超过阈值时暂停或压低新增批量提交，保留已接受任务并继续处理，恢复到安全水位再放开。

统一入口为 deploy/manage.sh。start 跳过已 online/launching 的组件；修改代码或配置后使用 restart。配置从 deploy/pm2 的模板读取，日志进入 output/logs。

| 组名 | 包含组件 |
| --- | --- |
| model | 三卡 MinerU 模型，PM2 名 mineru-vlm-docker-parallel |
| model4 | 四卡 MinerU 模型，PM2 名 mineru-vlm-docker-parallel4 |
| api | Gunicorn，PM2 名 unstructured-gunicorn |
| workers | 三个公共解析 worker，加 two-stage 的 vision/dispatch/merge |
| workers4 | 默认四个公共解析 worker，加 two-stage 的 vision/dispatch/merge |
| ordinary | 普通后续 worker，兼容旧普通任务，PM2 名 celery-worker |
| vision-health | 独立图片端点探测，PM2 名 vision-health-monitor |
| handoff-recovery | 本机解析交接恢复，PM2 名 parse-handoff-recovery |
| app | api 加 workers、vision-health、handoff-recovery，不含 model 或 ordinary |
| app4 | api 加 workers4、vision-health、handoff-recovery，不含 model4 或 ordinary |

### 按 CPU 容量调整共享解析池

使用 Node.js 22 或更高版本。只在本机项目根目录的 `.env` 中设置以下两项，避免 PM2 或服务单元同时覆盖它们。

```dotenv
MINERU_PARSE_SLOTS=6
MINERU_PARSE_POOL_THREADS=12
```

`deploy/manage.sh` 在 app4 和 workers4 组中读取这两项。设置 `MINERU_PARSE_POOL_THREADS` 后，公共解析进程数与 `MINERU_PARSE_SLOTS` 一致（1 至 12），每个 solo 进程的 ONNX 算子内线程数为 `MINERU_PARSE_POOL_THREADS`（1 至 16）。保留每进程一个任务、预取 1 和原优先级队列。省略线程选项时仍使用原四进程模板。app、workers、模型组和 GPUStack 路由配置保持独立。

变更前备份私有配置与 PM2 清单，暂停提交，保留回收并等待在途归零。用旧配置停止 app4 和 ordinary，缩容时用 pm2 delete 逐个移除多余的已停止解析进程。修改参数后启动 app4 和 ordinary，检查解析进程数量、唯一的 Celery 节点名、就绪状态和普通及紧急样本，再保存 PM2 清单并恢复提交。回退时按同样顺序恢复旧参数。只执行 start 会跳过已在线的进程。

启动顺序：

```bash
./deploy/manage.sh start model
# 首次权重下载与编译可能较久，等待此检查成功后继续
curl --fail http://127.0.0.1:30000/health
./deploy/manage.sh start vision-health
./deploy/manage.sh start workers
./deploy/manage.sh start ordinary
./deploy/manage.sh start handoff-recovery
./deploy/manage.sh start api
./deploy/manage.sh status
pm2 save
```

四卡主机改用 `start model4`，等待 30000 端口健康后使用 `start app4` 与 `start ordinary`。同一主机只选一种模型拓扑；管理脚本会拒绝另一种模型组已在线时的启动/重启，不要直接对整份 PM2 cjs 执行不带 `--only` 的 start。配置 `MINERU_PARSE_SLOTS=4`，让 API 与四个解析 worker 使用同一槽目录；三卡主机仍使用上述默认组。

图片端点探测使用与调用方相同的私有地址、鉴权和共享槽目录。配置更新时同时重启 vision-health 与受影响 API/worker；仅部署同步或 ordinary 时也可单独启动 vision-health。未配置图片端点时探测进程空闲。用 `uv run python -m src.services.vision_health --status` 查看本地状态的新鲜度、可用性与熔断阶段；健康探测不执行图片推理，故障恢复仍须真实 PDF 验收。探测间隔、过期与半开规则见[调优指南](performance-tuning.md#82-主动健康探测与恢复)。

model 的 PM2 online 不代表模型已就绪。脚本的 status 显示该用户的全部 PM2 进程；logs 仅跟踪所选组的第一个进程，检查其他 worker 时用其完整 PM2 名称。

```bash
./deploy/manage.sh logs model
pm2 logs celery-two-stage-vision --lines 100
pm2 logs parse-handoff-recovery --lines 100
uv run celery -A src.services.shared_parse_app:celery_app inspect active_queues --timeout=5
uv run celery -A src.services.celery_app inspect active_queues --timeout=5
uv run celery -A src.services.two_stage_pipeline inspect active_queues --timeout=5
```

公共解析默认三个 solo/1，app4 增加第四个 solo/1，prefetch=1、late ack；保留原 PM2 名 celery-two-stage-parse、-2、-3、-4，改由 shared_parse_app 消费 queue_parse_shared。普通后续为 threads/16，vision 为 threads/32，dispatch/merge 各 threads/4，均 prefetch=1。三个 app 的注册与订阅按[普通任务](mineru_with_images_task_usage.md)及[two-stage](two_stage_task_usage.md#队列与配置)对应。不要让普通 worker 消费 two-stage merge 的 default 队列。

### 检查就绪

以下 curl 要求 shell 已有 FASTAPI_BEARER_TOKEN；无鉴权部署可省略该头。

```bash
curl --fail -H "Authorization: Bearer $FASTAPI_BEARER_TOKEN" http://127.0.0.1:7770/health
curl --fail -H "Authorization: Bearer $FASTAPI_BEARER_TOKEN" http://127.0.0.1:7770/ready
curl --fail -H "Authorization: Bearer $FASTAPI_BEARER_TOKEN" http://127.0.0.1:7770/two_stage/queue_status
```

health 只检查 API 存活；ready 并行检查配置的 MinerU VLM 端点健康，不检查 Redis、独立视觉模型，也不实际推理。还需核对队列消费者、queue_status 的两档公共解析 ready 数、下游积压与磁盘余量，并用允许测试的 PDF 检查真实 SUCCESS 与内容，见[验证指南](validation.md)。

### 恢复与停止

恢复时用 start 补起缺失组件；有配置修改时，等待受影响任务收敛后 restart 对应组。首次设置开机恢复执行 pm2 startup，按其提示配置系统服务，再 pm2 save。pm2 resurrect 会恢复该用户保存的全部项目，只恢复本项目时使用上述分组入口。

计划停机先停止新增提交。统一客户端可停止后按原命令加 --resume-only 收取已有任务，保持原输入和输出目录；该选项不取消服务端任务。等待相关队列 ready/unacked 和 worker active/reserved/scheduled 收敛，并保存结果后执行：

```bash
./deploy/manage.sh stop api
./deploy/manage.sh stop ordinary
./deploy/manage.sh stop workers
./deploy/manage.sh stop handoff-recovery
./deploy/manage.sh stop vision-health
./deploy/manage.sh stop model
pm2 save
```

仅停止已启动的组。共享 Redis、独立模型及其他项目按各自归属管理。不要全局删除 PM2、清空 Redis、删除共享任务目录或模型卷。未知提交、长时间无进展任务应按 ID 定位，不能通过无差别清理恢复。

## Docker 与多卡

`.env.example` 不主动覆盖模型镜像标签，初始化时继承 Compose 的当前默认值。已有私有 `.env` 若设置了 `MINERU_DOCKER_IMAGE_TAG`，升级时须核对该标签对应的实际依赖并显式选择已验收镜像；启动器会复用本地同名镜像，不会因仓库 Dockerfile 更新而自动重建。

三卡由一份基础 Compose 加一份 parallel 覆盖文件定义，project 为 mineru-vlm-parallel。一个容器绑定 GPU 0/1/2，DP=3、TP=1，每卡完整模型副本，通过单地址分配请求。应用无需设置三个 URL；单次模型生成不会自动分成三卡计算。

现有模板覆盖单卡、三卡与四卡；其他卡数须新增 Compose 覆盖并同步 GPU ID、DP 数、每机显存预算、解析 worker 与共享槽数。

四卡使用 `compose.mineru.parallel4.yaml` 和独立 project `mineru-vlm-parallel4`，绑定 GPU 0/1/2/3，DP=4、TP=1，仍向应用提供单个 30000 端点。所有拓扑都默认把 MinerU2.5 Pro 的 `tie_word_embeddings` 显式传给 vLLM；2026-10-08 前缓存的解析模型配置可能没有该字段，覆盖参数仍须保留。上游此轮只更新 config.json，权重未变，无需重新下载权重。更换模型时按权重结构核对 `MINERU_DOCKER_TIE_WORD_EMBEDDINGS`。不要同时运行三卡与四卡 project。

`serve.sh` 从 Compose 解析当前配置的最终镜像标签：本机已有该标签时直接以 `--no-build --pull never` 启动，未找到时按原流程构建。PM2 开机恢复走同一入口，不会因已导入的最终镜像而重新拉取基础镜像。跨机导入前须核对最终镜像内容和标签；修改 Dockerfile、依赖或上游版本后，使用新标签构建并重新验收，旧标签存在不代表代码已更新。启动器不打印展开的 Compose 配置或私有 `.env`。

模型端口和显存预算由本机私有 `.env` 控制。启动器会清除旧 PM2 进程环境残留的这些键，再由 Compose 读取 `.env`；更新后使用 `deploy/manage.sh restart model` 或 `restart model4`。单卡/三卡用 `MINERU_DOCKER_GPU_MEMORY`，缺省 0.10；四卡用独立 `MINERU_DOCKER_GPU_MEMORY_MODEL4`，缺省 0.45，**不会继承**通用 0.10。两种比例都是各拓扑的启动缺省，需根据本机共驻留服务和实际请求峰值调节。四卡机器切换配置前先填写或核对 `_MODEL4` 键，避免旧 PM2 环境消失后预算发生意外变化。

三卡和四卡 Compose 默认将每卡 KV 缓存固定为 `3221225472` 字节（3 GiB），单卡默认不固定。可分别在私有 `.env` 中把 `MINERU_DOCKER_KV_CACHE_MEMORY_BYTES` 或四卡专属的 `MINERU_DOCKER_KV_CACHE_MEMORY_BYTES_MODEL4` 设为其他正整数字节数；显式设为空值会恢复按比例计算 KV 容量。容器始终传 `--gpu-memory-utilization`，固定 KV 时再传 `--kv-cache-memory-bytes`。固定 KV 不使用比例计算缓存容量，但 vLLM 仍按 GPU 总显存乘以比例检查启动时的空闲显存；与其他模型共卡时，比例过高会导致重启失败。3 GiB 是已完成四卡 Ada 短时联合试跑的模板起点，其他机器须按共驻留负载和实际请求峰值重新验收，不能把它当作进程显存上限。权重、激活和运行时仍额外占用显存。目标 vLLM 版本须支持该参数；[vLLM 0.28 的启动检查](https://docs.vllm.ai/en/v0.28.0/api/vllm/v1/worker/utils/)与[KV 分配实现](https://docs.vllm.ai/en/v0.28.0/api/vllm/v1/worker/gpu_worker/)说明两个参数的作用。重启后查看容器实际启动参数、KV 容量及真实 PDF 解析，不能只看 `/health`。

| 项目 | 配置位置与模板值 |
| --- | --- |
| 基础镜像 | Dockerfile 的 VLLM_IMAGE 参数，缺省 vllm/vllm-openai:v0.21.0；vLLM 0.28.0 通过 MINERU_DOCKER_BASE_IMAGE=vllm/vllm-openai:v0.28.0、MINERU_DOCKER_VLLM_VERSION=0.28.0 覆盖 |
| 镜像内 Web 依赖 | 默认 FastAPI 0.141.1 / Starlette 1.7.0；vLLM 0.28.0 镜像需通过 MINERU_DOCKER_FASTAPI_VERSION=0.136.3、MINERU_DOCKER_STARLETTE_VERSION=1.6.0 覆盖并通过 pip check |
| 应用模型镜像 | 默认 tiangong/mineru-vlm:4.1.4-dv0.6.11-vllm0.21.0；vLLM 0.28.0 使用 tiangong/mineru-vlm:4.1.4-dv0.6.11-vllm0.28.0，通过 MINERU_DOCKER_IMAGE_TAG 及匹配的基础镜像/版本参数覆盖，并在切换前构建验收 |
| 上下文 / 并发序列 | Compose command 的 max-model-len=8192、max-num-seqs=16 |
| 对外端口 / 每卡显存预算 | 私有 .env 的 MINERU_DOCKER_PORT；单卡/三卡比例缺省 0.10，四卡专属比例缺省 0.45，均用于启动检查；三卡/四卡 KV 默认每卡 3 GiB，单卡未固定，按实际硬件重新验收 |
| GPU 绑定 / DP / TP | 三卡由 compose.mineru.parallel.yaml 设置，四卡由 compose.mineru.parallel4.yaml 设置 |
| 输出层权重绑定 | Compose 通过 --hf-overrides 设置顶层 tie_word_embeddings=true；当前 MinerU2.5 Pro 权重不含独立 lm_head.weight |
| 模型卷 / 下载缓存卷 | 默认 mineru-vlm-models / mineru-vlm-cache，可用 MINERU_DOCKER_MODEL_VOLUME / MINERU_DOCKER_CACHE_VOLUME 覆盖 |

复用已有命名卷时确认两卷存在，再设置 MINERU_DOCKER_VOLUMES_EXTERNAL=true。不要删除缓存卷以解决普通启动问题。端口默认仅绑定 loopback；跨机器访问需另外配置可达地址与认证。

```bash
docker compose --env-file .env -p mineru-vlm-parallel -f deploy/mineru-vllm/compose.mineru.yaml -f deploy/mineru-vllm/compose.mineru.parallel.yaml ps
curl --fail http://127.0.0.1:30000/metrics
docker compose --env-file .env -p mineru-vlm-parallel -f deploy/mineru-vllm/compose.mineru.yaml -f deploy/mineru-vllm/compose.mineru.parallel.yaml exec -T mineru-vlm python3 -c 'import torch; assert torch.cuda.device_count() == 3; print([torch.ones(1, device=f"cuda:{i}").item() for i in range(3)])'
```

向解析服务提交 PDF 后，除检查非空正文和页码外，再检查 metrics 的 vllm:request_success_total 中 engine 0/1/2（三卡）或 0/1/2/3（四卡）的增量；短文档或 flash/basic 任务不一定产生足够请求，不能要求每份文档均分。性能规划见[调优指南](performance-tuning.md)。

### GPU 重启故障排查

nvidia-smi 正常不保证容器内 CUDA 可用。检查宿主 UVM 设备节点、Compose 中 nvidia-uvm 与 nvidia-uvm-tools 映射、Container Toolkit/CDI 配置及容器日志。启动器会等待设备就绪，约 120 秒后仍缺失则失败。

驱动升级后，CDI 可能遗漏设备或引用过期的驱动库挂载。先备份并核对实际配置，再按安装方式刷新 CDI；不要盲删缺失挂载、重启共享 Docker 或卸载驱动。修复后执行实际 CUDA 运算和 PDF 验收。

### 可选拓扑与监控

单卡使用 deploy/pm2/ecosystem.vllm.config.json；该模板不在 manage.sh 的 model 组中，需要在仓库根目录直接管理，并同步应用模型地址。单卡、三卡与四卡择一运行，不能让多套启动器争用同一端口或 GPU。

独立端点模板和多 API 模板是可选示例，不自动扩展模型容量。MINERU_VLLM_SERVER_URLS 只在解析进程内轮换，缺少跨进程调度和故障切换保证，不等同于三卡内部 DP。

两份 Flower 模板分别对应普通和 two-stage app，均默认端口 5555；需要监控时单独选择启动，同时运行时先改端口。它们不包含在 app 组中。

## 升级与回滚

1. 记录部署提交、uv.lock、Python 版本、镜像标识和有效配置，备份到私有 output 子目录；保留模型卷和业务结果。
2. 在隔离分支或 worktree 中按[依赖维护](dependencies.md)完成兼容检查和[回归验证](validation.md)。
3. 停止新增提交，收取结果并核对所有相关任务与队列。SDK 版本或执行 profile 变化时，即使 HTTP 载荷未变，也须处理完旧任务或保留其原版本恢复环境，再共同切换 API 与 worker。
4. 停妥受影响组件再同步环境；不要覆盖或移动运行中的虚拟环境。虚拟环境可执行文件可能记录创建位置，回滚应恢复原环境位置，或按原 Python 与锁文件重新创建。
5. 模型变更重建对应 Compose project；应用变更补起 API 与 worker。检查实际推理、鉴权、文档入口及任务生命周期，通过后 pm2 save。
6. 失败时同步恢复代码、依赖、配置和必要的模型版本；只恢复其中一项可能造成不兼容。

公共解析与应用 SDK 切换按节点滚动。先准备新环境并确认本节点 broker、任务目录、槽位和队列订阅，短暂停止旧版本接受新增异步任务，保留旧队列、任务目录和可恢复环境。已接受的任务优先由原消费者排空；若结束旧进程时仍有任务，依据已知 ID 和阶段确认重投或原版本恢复，禁止清空或改写 Redis。普通后续消费者继续兼容旧普通消息；旧 two-stage 解析队列只能由匹配旧工作流和检查点的消费者排空。单靠调用方续查任务 ID 不能恢复 broker 消息。随后启动本节点公共解析、后续 worker 和交接恢复进程，再启动 API。

先确认普通、图片及 two-stage 三入口可以提交、查询并得到完整结果。用受控 normal 积压验证空闲公共解析 worker 优先领取已排队的 urgent，期间避免同步及旧解析流量竞争槽。下游、任务磁盘和正常工作流均通过后恢复该节点投递，再切换其他节点。回滚前暂停新增投递，让新任务排空或保留可恢复的新版本环境，然后恢复旧 API、消费者和锁定依赖。

已完成升级的提交与操作过程由 Git 历史追溯。当前文档不维护机器私有目录、历史进程状态或逐轮增长的测试数量。

## 默认图片描述模型

默认视觉模型为 `nv-community/Qwen3.8-Flash-Next-NVFP4`，由独立 Docker vLLM 服务提供。将其真实地址写入私有 `VLLM_BASE_URLS`，逗号分隔多个端点，保留 `/v1`。无鉴权的模型服务无需真实 API key；若清空环境变量，须一并检查 TOML 的 VLLM.API_KEY，避免空值回退到旧配置。不要改动 MinerU 的模型地址或解析模型。

模型切换应同步 `VISION_MODEL`、`VISION_MODELS_VLLM`、`VISION_DEFAULT_MODEL_VLLM`、PM2 API 模板与代码默认值；模板执行 revision 为 2。排空任务后重载 API、普通 worker 和 two-stage worker，检查 OpenAPI 模型枚举及各端点真实图片请求。旧模型结果的检查点因配置摘要不同不能直接续用。

---
lastReviewedAt: 2026-12-23
lastReviewedCommit: 28c2c8587ffebf17ff9a934cef1d55eb463f0b81
docType: runbook
scope: repo
status: current
authoritative: true
owner: unstructure-serve
language: zh-CN
whenToUse: "When submitting, operating or recovering two-stage document tasks."
whenToUpdate: "When two-stage parameters, queue behavior, vision routing or recovery changes."
checkPaths:
  - src/services/two_stage_pipeline.py
  - src/services/durable_pipeline.py
  - src/services/vision_service_vllm.py
  - src/routers/two_stage_router.py
---

# 两段式 MinerU + 视觉任务

下文适用于原有部署。[独立集群实验](cluster.md) 保留表单、优先级与结果格式。网关只分配整份文件，节点内部继续使用原 two-stage 队列。客户端只用入口返回的统一 ID 回收。

> 新批次使用[统一批量客户端](batch-processing.md)：`--mode parse` 为普通纯解析，`--mode images` 为普通图片增强，`--mode two-stage` 为分阶段图片增强。默认在途 2，JSON 落盘并保存任务记录；旧脚本仅保留兼容续跑。

新批次以识别质量为优先，默认及推荐调用使用 `advanced`；`standard` 只作为代表性业务样本质量验收通过后的可选档位，四档均保留。调用示例和验收要求见 [AI 接入指南](ai-integration.md#31-推荐档位与调用方式)。改变已有批次档位时使用新输出目录，旧任务按原参数续查。

入口为 `POST /two_stage/task`、`GET /two_stage/task/{task_id}` 和 `GET /two_stage/queue_status`。解析使用 `src.services.shared_parse_app`，与[普通异步任务](mineru_with_images_task_usage.md)共享本节点的解析队列。two-stage 后续分发、图片识别与合并由 `src.services.two_stage_pipeline` 执行。

处理顺序：保存文件 → MinerU parse → dispatch 分发图片 → vision 并行识别 → merge 按原阅读顺序回填并原子保存结果；工作区按保留策略清理。模型和环境准备见[部署说明](mineru_4_upgrade_usage.md)。

POST 支持 `Idempotency-Key`；统一状态、下载及恢复入口见 [AI 指南 §5.4](ai-integration.md#54-提交幂等轻量查询与阶段恢复)。新任务在磁盘保存全文和逐图检查点，队列消息仅带 ID；`MINERU_VISION_WAVE_SIZE` 缺省 32，完成一波后再派发下一波缺失图片。进度中的图片数是去重后的请求数，不是页数或所有图片位置数。任一阶段失败保留已完成内容，修复原因后显式 resume；解析中途失败仍重做整本解析。

完成阶段只有在执行 profile 一致时才能复用，摘要包含 SDK/DocVortex 版本、小模型后端和 `onnx_device`。4.1.4 应用检查点不能直接在 4.2.3 环境 resume，即使仍为 CPU，也不能手工补字段或改摘要来续用旧阶段；切换前排空任务，需要恢复旧任务时使用其原代码、锁文件和配置，或明确重新提交。旧视觉输出版本的兼容只在其余执行配置完全一致时适用。

`Configured vision providers failed` 后的异常类型用于区别超时、连接等推理故障；只有没有可调用 provider 时才提示检查配置与 key。超时不代表 key 失效，也不意味着已完成解析和图片检查点丢失。确认没有活跃阶段、端点恢复后按原 ID 显式 resume，再让客户端沿原输出目录续取；不重新上传整本文件，不把恢复后成功计为首次成功。

## 队列与配置

`.env.example` 和 PM2 模板约定的队列如下：

| 阶段 | normal | urgent | PM2 进程 / 池 |
| --- | --- | --- | --- |
| 公共 parse | `queue_parse_shared`（9） | `queue_parse_shared`（0） | `celery-two-stage-parse`、`-2`、`-3`，四 worker 部署另加 `-4` / 各 solo 1 |
| vision | `queue_vision` | `queue_vision_urgent` | `celery-two-stage-vision` / threads 32 |
| dispatch | `queue_dispatch` | `queue_dispatch_urgent` | `celery-two-stage-dispatch` / threads 4 |
| merge | `default` | `queue_merge_urgent` | `celery-two-stage-merge` / threads 4 |

`queue_parse_gpu`、`queue_parse_urgent` 仅兼容仍在旧解析队列的消息；新公共解析 worker 不订阅这两个队列。所有 API/parse worker 使用 onnx/cpu，大模型请求由独立 vLLM 服务执行。

同节点的 API 和全部 worker 共用 broker、result backend、工作区路径及队列设置；不同节点各自使用 Redis 实例或 DB：

```dotenv
CELERY_BROKER_URL=redis://localhost:6379/0
CELERY_RESULT_BACKEND=redis://localhost:6379/0
CELERY_SHARED_PARSE_QUEUE=queue_parse_shared
CELERY_TASK_VISION_QUEUE=queue_vision
CELERY_TASK_DISPATCH_QUEUE=queue_dispatch
CELERY_TASK_MERGE_QUEUE=default
```

下游 urgent 配置为 `CELERY_TASK_VISION_URGENT_QUEUE`、`CELERY_TASK_DISPATCH_URGENT_QUEUE`、`CELERY_TASK_MERGE_URGENT_QUEUE`。公共解析的 `priority` 是 Redis 消息优先级，0 先于 9；后续阶段仍按命名队列路由。

上表是**部署约定**。公共解析默认使用 `queue_parse_shared`；修改 `CELERY_SHARED_PARSE_QUEUE` 时需同步发布端与公共解析 worker，公共解析 app 据此订阅唯一队列。未配置 dispatch/merge 时回退到 `CELERY_TASK_DEFAULT_QUEUE`（通常 `default`）；应设置与 PM2 模板一致的队列。

检查当前进程解析出的配置：

```bash
uv run python - <<'PY'
from src.services.shared_parse_app import SHARED_PARSE_PRIORITY, SHARED_PARSE_QUEUE
from src.services.two_stage_pipeline import resolve_two_stage_queues
print("parse:", SHARED_PARSE_QUEUE, SHARED_PARSE_PRIORITY)
for priority in ("normal", "urgent"):
    queues = resolve_two_stage_queues(priority)
    print(priority, {stage: queues[stage] for stage in ("dispatch", "vision", "merge")})
PY
```

## 启动和监控

```bash
./deploy/manage.sh start vision-health
./deploy/manage.sh start workers
uv run celery -A src.services.shared_parse_app:celery_app inspect active_queues --timeout=5
uv run celery -A src.services.two_stage_pipeline inspect active_queues --timeout=5
pm2 status
```

图片任务默认提示词优先提取图中事实，避免重复 caption；固定前缀清理不代替内容校验。OpenAI-compatible 空响应在端点层判失败并尝试备选；各备选仍无内容时单图以 `[图片内容无法识别]` 完成，截断输出仍使任务失败。未闭合的 `<think>` 属于不完整响应，即使端点返回 stop 或未提供结束原因也不能作为无内容成功保存；可用备选耗尽后按原 ID 显式恢复，重试该缺失图片。采样和实测见[图片服务调优](performance-tuning.md#8-独立多模态图片服务调优)。`VISION_BATCH_SIZE` 只影响同步/普通图片任务，two-stage 受 vision worker 的 `-c 32`、每波派发数及本机共享端点槽位共同约束。

配置多个 vLLM 图片端点时，连接失败、超时或临时服务错误会自动尝试其他端点；普通图片响应若清理后只剩 thinking/位置标记等包装内容，也会在同一次调用中冷却并切换。故障端点冷却后仅允许一个真实推理请求，清理后有可用内容才自动恢复正常轮换，无需客户端重新提交任务。空/截断响应也会冷却并切换；最终仅内容不可识别时记录单图标记，备选耗尽后仍有其他故障则任务失败并保留检查点；400 等请求错误直接失败。该行为也适用于同步及普通图片任务，与 MinerU 文档解析端点分开管理。独立探测进程提前排除离线或缺少目标模型的端点，记录过期后回退业务探测；健康检查通过仍需半开推理成功才恢复并发。只启动 workers 或 ordinary 时另启动 vision-health；start app 已包含它。

公共解析 worker 及三个后续阶段 worker 均需在线。公共解析使用不同 Celery 节点名，每个进程并发 1、prefetch=1、late ack。空闲 worker 优先领取 Redis 中已等待的 urgent；已领取的任务继续运行。同步入口仍能直接占用同机解析槽，不能计入这个队列的优先级。每个解析进程的 VLM 请求并发为 8，由单地址后端分配至三张卡；worker 与 GPU 没有一一绑定关系。parse 池不能使用 daemonic prefork，因为 SDK 还需要创建渲染子进程。dispatch 使用 `self.replace` 触发 chord，不在任务内同步等待 `result.get()`；Redis result backend 必须可用。

parse 的 PM2 停止窗口为 1900 秒，让在途任务完成；这不是任务 hard timeout，维护前仍需等待 active/reserved 清空。API 和 parse 模板的 SDK 窗口均为 64 页，整本结果仍统一后处理。并发基准和配置选择见[调优指南](performance-tuning.md)。

需要监控时启动 `deploy/pm2/ecosystem.two_stage.flower.json`，默认 5555；普通 Celery Flower 使用另一个 app，同机同时开两个需改端口。

```bash
API_BASE=http://127.0.0.1:7770
curl --fail-with-body "$API_BASE/two_stage/queue_status" \
  -H "Authorization: Bearer $FASTAPI_BEARER_TOKEN"
pm2 logs celery-two-stage-parse --lines 100
```

`queue_status` 在 Redis 下返回 `queues`（ready）及 `unacked`（已取走未确认）的逐队列计数，包含旧队列与公共解析队列总数。`shared_parse` 提供公共队列名及 `urgent`、`normal` 的 ready 数。调整投递窗口时还需结合下游积压和任务磁盘余量；单份任务的最终状态按任务 ID 查询。API/worker 跨容器时，共享 `MINERU_JOB_STORE_DIR` 且容器内路径一致；旧任务另共享 `MINERU_TASK_STORAGE_DIR`。

## 请求字段

本接口以下字段**全部为 multipart 表单字段**；与普通接口的 query 开关不同。

| 字段 | 默认值 / 含义 |
| --- | --- |
| `file` | 必填；支持类型见 [README](../README.md#如何调用)，Office 先转 PDF |
| `tier` | `advanced`；`flash/basic/standard/advanced`，非法值返回 422，任务保留提交时选择 |
| `chunk_type` | `false`；保留标题、页眉、页脚和图片类型及阅读顺序 |
| `return_txt` | `false`；返回拼接纯文本 |
| `priority` | `normal`；仅 `normal/urgent`。urgent 在公共解析队列中优先领取，后续三个阶段仍使用各自 urgent 队列 |
| `provider` / `model` | 可选，通常使用服务配置；未知值会在此接口返回 422 |
| `prompt` | 可选图片提示词；空白串视为未设置 |

此接口不启用同步 DOCX 的原生 TXT-only 分支。图片先按面积、分辨率、体积和长宽比筛选，不设每页图片数截断；印刷图题与 SDK 生成正文分别处理。相同图片字节及相同语义上下文只请求一次，结果仍回填到每个保留位置；标题或上下文不同则分别识别。无可用内容的图片保留原位并写入明确标记；连接、截断、请求和资产故障使任务失败，不用 caption/base_text 冒充识别结果。

## 提交和结果

shell 中先设置实际 `FASTAPI_BEARER_TOKEN`；Python 会读取 `.env`，curl 不会自动读取。关闭 API 鉴权时可省略 Authorization。

```bash
API_BASE=http://127.0.0.1:7770
curl --fail-with-body "$API_BASE/two_stage/task" \
  -H "Authorization: Bearer $FASTAPI_BEARER_TOKEN" \
  -F 'file=@input/p2.pdf' -F 'tier=advanced' \
  -F 'chunk_type=true' -F 'return_txt=true' -F 'priority=normal'
```

返回 `task_id` 和初始 `state` 后轮询：

```bash
TASK_ID=example-task-id
curl --fail-with-body "$API_BASE/two_stage/task/$TASK_ID" \
  -H "Authorization: Bearer $FASTAPI_BEARER_TOKEN"
```

`PENDING` 可能是未开始、未知或已过期 ID；`STARTED` 表示某阶段已开始，`SUCCESS` 返回结果，`FAILURE` 返回错误，另可能出现 `REVOKED`。成功结构：

```json
{
  "task_id": "example-task-id",
  "state": "SUCCESS",
  "result": {
    "result": [{"text": "解析文本或图片识别内容", "page_number": 1, "type": "image"}],
    "txt": "可选纯文本输出"
  }
}
```

成功结果中的未设置字段可为 null，普通正文/表格不保证有非空 type。解析结果为空且所选 PDF 页文本层明显非空时，parse 阶段转为 FAILURE，修复模型后按原任务 ID 的恢复流程处理；无文本层的扫描件和空白页不按该文本阈值判错。任务 FAILURE/REVOKED 查询使用 HTTP 200 返回带 error 的状态体；入队或查询基础设施错误仍可返回 4xx/5xx，调用方需同时检查 HTTP 状态与任务 state。

## 批量解析

使用统一客户端的 `two-stage` 模式。先准备 `input/batch` 中的 PDF，再从仓库根目录执行：

```bash
uv run python -m src.scripts.batch_parse \
  --mode two-stage --base-url http://127.0.0.1:7770 \
  --input-dir input/batch --output-dir output/batch-images-advanced \
  --tier advanced --max-in-flight 2
```

默认 chunk_type=true、return_txt=false，结果为 JSON；需要全文增加 `--return-txt`。客户端只维持小窗口任务，成功保存结果后补下一份，不需要一次上传整个目录。任务记录、超时、`--resume-only` 和结果恢复见[统一批量客户端](batch-processing.md)。

400–1000 页 PDF 先按 [AI 指南的大文件流程](ai-integration.md#53-多份-4001000-页-pdf-的投递流程)完成整本单文件验收，再试 2、3 个在途。客户端默认六小时等待不会改变 Redis 消息重投或服务端执行期限。

### 兼容 pickle 批次

`src/scripts/two_stage_enqueue.py` 用于已有 pickle 批次续跑，不与统一客户端混用输出目录。它跳过已有同名 `<stem>.pkl`；已有结果不会因输入内容改变而自动重算，更换内容或参数应使用新目录。

```bash
TWO_STAGE_BASE=http://127.0.0.1:7770 \
TWO_STAGE_INPUT_DIR=input/batch \
TWO_STAGE_OUTPUT_DIR=output/legacy-pickle \
TWO_STAGE_PRIORITY=normal TWO_STAGE_MAX_IN_FLIGHT=2 \
TWO_STAGE_CHUNK_TYPE=true TWO_STAGE_RETURN_TXT=true \
uv run python src/scripts/two_stage_enqueue.py
```

| 环境变量 | 兼容脚本缺省值 / 作用 |
| --- | --- |
| `TWO_STAGE_BASE` | `http://localhost:8770`；生产模板需显式改为 7770，兼容 `MINERU_TASK_BASE` |
| `TWO_STAGE_INPUT_DIR` / `TWO_STAGE_OUTPUT_DIR` | `pdfs` / `pickle`；兼容 `ESG_INPUT_DIR` / `ESG_OUTPUT_DIR` |
| `TWO_STAGE_PRIORITY` | `normal` |
| `TWO_STAGE_CHUNK_TYPE` / `TWO_STAGE_RETURN_TXT` | `false` / `false` |
| `TWO_STAGE_MAX_IN_FLIGHT` | `6`；上例显式使用 2，不是服务端全局限流 |
| `TWO_STAGE_POLL_INTERVAL` / `TWO_STAGE_POLL_TIMEOUT` | `1` / `800` 秒；每次提交或恢复后起算，包含排队 |
| `VISION_PROVIDER` / `VISION_MODEL` / `VISION_PROMPT` | 可选，提交给 API 校验 |

认证优先进程环境 / `.env`，再回退 TOML 的 `FASTAPI.BEARER_TOKEN`。兼容脚本不传 tier，使用 HTTP 默认 `advanced`；选择其他档位请用统一客户端。日志默认 `output/logs/celery_two_stage.log`，可用 `TWO_STAGE_LOG_FILE` 改位置。

`.tasks/` 保存待完成文件摘要、请求及 task_id；网络查询故障和本地超时续查原 ID，只有明确 FAILURE/REVOKED 才有界重试，缺省最多 3 次。提交结果未知时保留 SUBMITTING 并停止，必须核查服务端后处理，不能直接删记录重投。读取结果示例：`uv run python src/scripts/read_pickle.py output/legacy-pickle/p2.pkl --field result`。

## 排查

- 长期 PENDING：检查队列映射、四类阶段的六个 worker、Redis DB 和共享工作区；普通 worker 不负责 two-stage 队列。
- parse 后无结果：查看 `celery-two-stage-dispatch`、`celery-two-stage-vision`、`celery-two-stage-merge` 日志及 result backend；不能仅启动 parse/vision。
- vision 积压：检查独立 `VLLM_BASE_URLS` 服务吞吐与错误，再调整 vision 并发；增加应用并发不会扩大模型容量。
- 422：检查 tier、priority、provider/model 枚举及字段类型。
- FAILURE：查看返回 error，检查 `MINERU_MODEL_VLM_SERVER_URL`、CPU 模型、生成的 MiddleJson/图片、LibreOffice；持久 parse 有独立子进程及 hard timeout，长期无结果还须检查阶段 worker、持久状态和消息确认期限。
- 停机或清理前使用 `inspect active` / `inspect reserved` 核对当前任务；只处理确认结束的具体任务目录，避免删除普通任务共用的工作区。

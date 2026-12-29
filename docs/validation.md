---
docType: runbook
scope: repo
status: current
authoritative: true
owner: unstructure-serve
language: zh-CN
whenToUse: "When developing or validating this repository independently or in a workspace."
whenToUpdate: "When governance commands, entrypoints or validation requirements change."
checkPaths:
  - .docpact/config.yaml
  - .github/workflows/docpact.yml
lastReviewedAt: 2026-12-23
lastReviewedCommit: 28c2c8587ffebf17ff9a934cef1d55eb463f0b81
---

# 开发验证与验收范围

所有命令在仓库根目录执行。本文件供开发运维使用，不经服务文档路由提供。原始 PDF、凭证、任务记录和测试输出保存在私有目录；公共文档只保留验证方法、适用条件和结论边界。

## 常规检查

修改网关授权时用 `tests/cluster_lab.py` 覆盖旧配置导入、不同 API 实例即时生效、并行发钥、文件权限及异常拒绝。验证原任务可由同项目新密钥查询回执并下载，其他项目不可见，撤销和过期不影响其余有效密钥。见[本机授权管理](cluster.md#本机授权管理)。

独立窗口回归在 cluster_lab 中用普通 10/8/2 和紧急 6/5/2 交替先占满，验证第 21 和第 14 个请求分别受限，33 个名额可同时分配。另测旧预占、节点排空、禁止借用、重派、错误容量和 Redis 提交回包丢失。生产只以低并发合成样本核对两种身份的任务可见性、回执、结果结构和业务连续性。

真实验收入口 `tests/cluster_acceptance.py` 不随 pytest 运行。使用受限 API、合成 PDF 和独立保留目录，先按[真实推理验收](cluster.md#真实推理验收)配置容量保护。升级比较要覆盖结构、页码、实际消费端清洗和分块，不能只检查 HTTP 状态或单次吞吐。

持续负载入口 `tests/cluster_sustained.py` 也须单独授权，准备步骤见[脱敏论文分档测试](cluster.md#脱敏论文分档测试)。`.venv/bin/python -m pytest tests/test_cluster_sustained.py -q` 在离线环境检查采样失效、输入限制、窗口截止和排空统计。真实验收另核对所有任务的终态、重试、节点归属与下游分块，检查同一时段生产提交、回收及暂存的变化。

改动 cluster 时，在独立工作树运行 `uv sync --locked --group dev` 和 `.venv/bin/python tests/cluster_lab.py`。使用独立的本机 Redis、双 HTTP 节点、Celery 工作进程和合成 PDF，替换模型、下游分发及就绪探针。覆盖三个接口、丢失回执、节点失联、优先级、幂等、迟到结果与保留期。见 [cluster 实验](cluster.md)。

调整[调度周期](cluster.md#调度周期)后检查两条队列从空闲到排队、仅在途和终态的切换，确认最后一份结果可取、窗口释放。真实对照时逐对核对输入摘要，轮换两条链路的运行顺序。记录批次总页数、含尾单耗时、模型让行、任务创建至节点完成耗时和客户端总耗时；后两者之差含网络与客户端查单，不能单独归因于 Redis。

Office 字体验收运行 `python -m pytest tests/test_file_conversion.py`。每台节点对同一份中文嵌入字体文档核对原件哈希、转换前后汉字计数、段落和表格。另用仿宋和楷体的中英文名、两种 GB2312 版及方正小标宋简体分别检查 PDF 中各段的字体和中文内容，隔离专用字体后验证 Noto CJK 回退。统计文字覆盖不能证明版面、单位和数字准确。最后用原始 DOCX 走实际异步入口核对首尾段和正文。

公开环境模板的单卡、三卡和四卡 Compose 配置须选择当前默认模型镜像，避免模板覆盖到旧标签；配置测试不要求启动 Docker daemon 或 GPU。视觉回归区分完整但无内容与未闭合推理：后者在端点间可切换，耗尽后不保存失败图片的成功检查点，恢复时复用已完成解析/图片并重试缺失图片。

`test_vision_service.py` 另外验证缺少 provider 配置与真实上游超时有不同错误，异常类型可用于诊断，日志和任务错误不泄露上游正文；内容不可识别标记和其他错误失败规则保持。

常规测试的 autouse fixture 同时隔离任务存储、解析槽和视觉槽目录，不竞争运行服务的 flock。借用既有虚拟环境检查独立 worktree 时，使用该 worktree 为工作目录并运行 `python -m pytest`，避免控制台脚本加载虚拟环境原项目的 editable 路径；真实模型验收仍显式启用。

```bash
uv sync --locked --group dev --check
uv run --group dev black .
uv run --group dev ruff check src
uv run --group dev pytest
```

`uv sync --check` 可能仅因 README/项目元数据变化而提示重建本项目的 editable 安装；先检查具体变更项，不把它直接当作第三方库漂移。只检查代码、且现有依赖已满足时，可用 `uv run --no-sync --group dev ...` 运行检查，避免同步运行环境；依赖变更仍须在隔离环境验证。

常规测试用替身隔离外部依赖，覆盖路由参数、SDK 适配、资产完整性、阅读顺序、视觉失败、上传清理、共享解析槽和批量恢复；`test_mineru4_adapter.py` 还用真实小 PDF 文本层验证“明显有字却零块”必须失败、仅选中空白页可保持空结果；不代表模型解析质量或生产容量已验证。

`test_mineru_cpu_runtime.py` 在新进程读取真实 SDK 配置，验证四档在进入解析器前都缺省为 onnx/cpu，显式 gpu/auto/torch 和提前缓存的非 CPU 配置会被拒绝；它不加载真实模型。`test_health_router.py` 与持久流水线测试核对相同的配置入口和 profile，`test_mineru4_adapter.py` 保持旧诊断参数可调用，同时要求保存真实结构化产物、不再期待 `model_output.json`。这些合同检查不能替代运行时 CPU provider、源文档质量和真实模型请求验收。

`test_mineru_deployment.py` 验证 Compose 的三卡/四卡默认每卡固定 3 GiB KV、拓扑专属覆盖与显式空值回退、PM2 不覆盖私有配置、旧进程环境在模型启动器中被清除、已有最终镜像免构建且禁止拉取、缺失镜像走构建路径，以及容器入口始终传启动检查比例、固定 KV 时再传 KV 字节数。它只验证参数组装；共享 GPU 的真实峰值和 PDF 正确性仍须运行下方验收。
应用升级至 MinerU 4.2.3 / DocVortex 0.6.24 / mineru-vl-utils 2.0.9 时，先在独立虚拟环境检查锁文件和常规测试，再用 p2 四档、含图论文、长于处理窗口的 PDF 验证词间空格、页码、关键数字、科学下标、勾选项和可解码图片；以相同既有 VLM 端点对照 4.1.4，另外核对原生 PDF 正文、表外行内公式与混合文本、跨行和跨页表格，以及损坏或加密 PDF 的错误传播。实际小模型会话应使用 CPU provider，不能仅凭 `small_backend=onnx` 或没有安装 Torch 推定 CPU，也不能把可用 WebGPU provider 当成已使用 GPU。若单独升级模型镜像，构建时检查 `pip check`、CUDA 张量运算、真实 PDF 及 DP 副本。切换应用后验证同步、普通任务和 two-stage 的响应合同。未对照相同文件与负载前，不把上游性能数据写成本项目提速结论。

`test_benchmark_mineru.py` 验证显式档位贯穿预热与实测、默认 advanced、非法值拒绝、真实图片解码校验、元数据不暴露连接凭证，以及 SDK/渲染池退出顺序。该组测试不读取私有 `.env`，并恢复初始化器直接写入的并发/窗口环境，避免完整套件出现测试顺序依赖。正式档位对照使用 `benchmark_mineru --tier standard` 与 `--tier advanced`，每轮新输出目录；仍须人工复核质量，不把页数与资产校验当成语义正确。质量优先的默认和常规示例保持 advanced；采用 standard 前须对代表性业务样本完成原文及 advanced 对照并记录质量验收，性能数字不能替代该准入。

升级验收还须验证 profile 中的版本和 `onnx_device`：4.1.4 应用检查点不能直接在 4.2.3 环境 resume，旧 SDK 或缺失设备字段的阶段检查点不能被手工补写后继续复用；恢复旧任务须使用其原代码、锁文件及配置。完成旧任务或明确保留可恢复环境之后，才能共同切换 API 和相关 worker。常规配置测试、隔离真实解析以及生产切换是不同证据，分别记录实际完成范围。
Compose 配置测试的临时 `--env-file` 写入 Git 忽略的 `output` 并在测试后删除；Snap Docker 看不到宿主 pytest 默认的 `/tmp`，将文件放在该处会让配置检查直接失败。

`test_vision_capacity_http.py` 使用本地真实 TCP/HTTP 连接模拟 TLS 握手不响应和 HTTP 503，验证快速切换、跨调用冷却及恢复后重新分配；正常响应刻意晚于连接预算，确保不会误用短预算截断推理。`test_vision_endpoint_routing.py` 另以固定响应验证普通图片清理后空内容在同一次调用中切换、只编码图片一次、全部端点无内容及半开不误恢复；图片流程测试验证仅无内容时写入 `[图片内容无法识别]` 并继续，连接故障仍失败，严格 OCR 不执行普通图片清理。固定响应不能证明小图或二维码的真实识别质量，仍须使用下面的真实 PDF 验收。`test_vision_health.py` 覆盖探测鉴权/前缀、有限兼容回退、模型匹配、总超时、禁止重定向、跨实例 leader 租约、状态过期和关闭时取消；健康成功不得直接恢复并发。

持久任务的针对性测试包括 `test_durable_jobs.py`、`test_durable_pipeline.py`、`test_job_api.py` 和 `test_manage_jobs.py`：覆盖发布结果不明、元数据落盘失败、旧代消息、逐阶段复用、文件校验、下载租约与保留期清理。共享视觉容量包含真实 fork/spawn/进程死亡、跨进程半开独占、失败后继续熔断及旧在途成功不能覆盖新故障，以及本地 HTTP fixture；只有显式模型回归才算实际推理。

`test_parse_render_cleanup.py` 覆盖隔离子进程的完整结果发布与资源收尾：先发布，再关闭已加载的 MinerU runtime，最后独立关闭 DocVortex；SDK 关闭异常不能改变结果或跳过渲染清理，未加载 SDK 的任务不额外初始化模型。与原有硬超时、崩溃、后代清理和大结果传输测试一起验证 watchdog 边界。MinerU 4.1.3 的空闲 runtime 退出修复不替代上述主动生命周期；升级实测还需从全新日志窗口核对同步、普通与 two-stage 子进程退出，不能用测试插件中的提前关闭掩盖生产路径的 atexit 错误。

配置检查另核对应用模板、模型容器与 GPUStack 后端的 `MINERU_TELEMETRY_DISABLED=1`，并在运行服务验收时确认其有效值。4.1.3 可选 Doclib 遥测默认开启，当前 parser 路径不使用 Doclib；该开关和上游 Router 新功能不扩大本服务的 HTTP/任务验收范围。

公共解析优先级回归需安装 `redis-server`，测试启动独立 Redis 和四个 `solo` worker，使用隔离任务目录和受控阻塞任务。运行：

```bash
MINERU_RUN_SHARED_PARSE_REDIS=1 uv run --no-sync --group dev pytest tests/test_shared_parse_redis.py -q
```

四个 normal 占满 worker 后先排 normal，再从三个入口各提交一个 urgent。逐个释放 worker，确认 urgent 优先领取且不打断运行中的 normal；已无等待的 urgent 时，normal 可与执行中的 urgent 并行。更换哈希种子、重启 worker 后复验。测试用探针替代文档解析，切换时另用真实 PDF 检查三个入口最终结果，并结合任务 ID、节点、领取顺序与 ready 桶区分上传、排队及解析时间。严格顺序验证期间隔离直接竞争解析槽的同步及旧解析流量。

阶段恢复检查覆盖首次发布与后续交接分别丢确认、同代重复消息、旧代消息、解析检查点缺失/不匹配、交接重复或耗尽，以及已经收到后续任务但尚未保存最终结果的场景。确认只有最终结果完成才标为 SUCCESS，交接中断后仍可按原 ID 恢复。发布重试耗尽时应保留解析产物，状态保持 STARTED 且 handoff 为 uncertain。验证恢复进程读取同代持久索引，重启后补发已有有效解析检查点的未确认交接。测试应包括排队任务数量超过单轮扫描上限、旧代次索引、任务已结束，以及 resume 后有旧检查点但新代仍处于 PENDING 的情况。确认恢复进程只在公共 worker 将当前代标为 STARTED 后补交接，同时确认其不重做解析或重发未确认的首次发布。已收到消息的接收方可以完成任务，迟到的发布错误不应覆盖接收证据。

故障回归须保留故障前后的输入摘要、任务 ID/generation、parse manifest 和已完成图片的 SHA256/mtime。实测九页论文在指定单图请求前注入一次失败，恢复后原解析及三张已完成图片未改变，六张最终图片各实际调用模型一次。另对真实 SDK 子进程定点 SIGKILL，检查快速失败、同 ID 恢复及任务进程组收尾。注入故障与上游实际超时分开报告，不全局停止共享模型或清空队列。

部署更新后，确认独立视觉探测进程在线、私有端点的状态持续更新；按三卡或四卡拓扑核对相应 worker，并用实际 API 验证 p2 的三类幂等任务、轻量下载和旧响应合同，以及同步解析、含图论文和 Office 转换。随后确认队列及 active/reserved/scheduled 收敛，核对本项目进程、共享服务状态并保存 PM2。该验收不代表低清图片语义或长期满载测试通过，具体质量与长文档边界见调优指南。

Black 排除任意层级的 `.venv` 和根目录的 input/output/pdfs/pickle，避免格式化模型环境或结果。Ruff 规则以 `pyproject.toml` 为准。

`test_legacy_api_compatibility.py` 使用真实 HTTP 参数解析和上传落盘，替换 parser/broker 边界，覆盖上传字段、Bearer 鉴权、query/form 冲突、源页/顺序/TXT 及旧 Redis 任务的模式差异；不能替代真实模型与消息系统验证。`test_content_projection.py` 对共享投影及其实际调用路径固定普通/图片模式的行为，特别保留清理后空文本、SCI 参考文献、筛除图片与缺失视觉结果的不同处理。

## 真实 PDF 回归

GPUStack 迁移按 [托管与回退](gpustack-workers.md) 验证。逐卡测试将 `MINERU_TEST_VLM_URL` 指向单 deployment 的通用代理路由，`MINERU_TEST_VLM_API_KEY` 在进程内从私有文件加载；测试对指标和解析使用同一 Bearer。不要对多目标路由做逐卡计数差分。多副本分流另外读取每个实例的计数，执行统一路由请求后检查两端增量。

这些测试会调用已配置服务，先确认没有繁忙的生产任务，再按改动范围启用。缺少必需样本或模型时不能用替身冒充通过。

| 测试文件 | 启用变量 | 覆盖范围 |
| --- | --- | --- |
| `test_mineru_input_pdfs.py` | `MINERU_RUN_INPUT_PDFS=1` | 固定样本清单的首页、第 11 页或末页；p2 缺省及四档整本；九页论文与 46 页 fese 整本 |
| `test_vision_input_pdf.py` | `MINERU_RUN_VISION_PDFS=1` | 论文第五页实际图片及远端主动健康检查、独立测试状态的半开恢复，验证描述中的关键数值和单位 |
| `test_durable_input_pdfs.py` | `MINERU_RUN_DURABLE_PDFS=1` | input/p2 三类真实异步任务、重复幂等键、轻量状态、文件下载和旧结果合同 |
| `test_mineru_data_parallel.py` | `MINERU_RUN_DP_PDFS=1`；四卡另设 `MINERU_TEST_DP_SIZE=4` | p2、九页论文整本及每个 DP engine 的成功请求增量；首次请求前计数器可不存在 |
| `test_live_api_pdfs.py` | `MINERU_RUN_API_PDFS=1` | 部署 API 的同步/普通任务/two-stage，以及从 p2 文本构造的 DOCX 转换 |
| `test_batch_input_pdfs.py` | `MINERU_RUN_BATCH_PDFS=1` | 三个批量模式的 p2/九页论文整本、JSON 结果及续跑 |

例如验证实际 API 与批量客户端：

```bash
mkdir -p output/validation/run-01
MINERU_RUN_API_PDFS=1 MINERU_RUN_BATCH_PDFS=1 \
  uv run --group dev pytest tests/test_live_api_pdfs.py tests/test_batch_input_pdfs.py -v \
  --basetemp=output/validation/run-01/pytest
```

`--basetemp` 会清理指定目录，每轮使用新目录。按测试代码配置 `MINERU_TEST_API_URL`、`MINERU_TEST_INPUT_DIR` 或 `MINERU_TEST_VLM_URL`；不同测试支持的覆盖变量不同，不把其中一个变量当作所有测试的全局设置。输入回归的文件清单由测试中的 `PDF_NAMES` 固定，往 input 添加文件不会自动扩大回归范围。

任务成功后检查源页号、首尾有效内容、关键表格/数字、checkbox、阅读顺序与图片文件。真实 PDF 回归须按 SDK 保存后的图片引用加载完整像素，验证可解码且尺寸非零；图片命名和分辨率变更还需检查视觉筛选及图中数字，不能只检查非空文件。空白页可能没有业务块，不能只看最大 page_number 判断整本完整性；对有明显文本层的 PDF 还要检查结果非空，`/ready` 成功不足以证明推理正常。

## 运行设施验收

在有 Node.js 22 或更高版本的环境运行 `python -m pytest -q tests/test_mineru_deployment.py tests/test_handoff_recovery_deployment.py`。解析池用临时模板、临时配置和模拟 PM2 验证 app4、workers4 的进程选择、节点名、线程数与越界拒绝。实际部署后还要核对共享解析槽、PM2 进程和两种优先级的任务回执。

| 检查 | 可以确认什么 | 不能据此确认什么 |
| --- | --- | --- |
| PM2 online | 启动命令或进程存活 | 模型已加载、队列有人正确消费 |
| API `/health` | API 可响应 | 模型或队列就绪 |
| API `/ready` | 配置的 MinerU VLM 端点健康且本机 CPU ONNX 必需小模型文件齐备 | Redis、独立视觉模型或实际推理成功 |
| `inspect active_queues` | worker 消费的队列 | 已提交任务最终成功 |
| `/two_stage/queue_status` | ready/unacked 数量 | 任务 ID 的最终状态或全部调度任务已清空 |
| 实际 PDF 与 engine 计数 | 该样本的结果与请求分配 | 长期稳定性或千页容量 |

批量客户端还需检查：POST 结果未知时不重投，GET 失败后续查同一 ID，成功结果落盘，重复运行不重复提交，`--resume-only` 不补交或重试文件。任务停止与恢复流程见[批量指南](batch-processing.md#中断与续跑)。

## 性能证据与限制

4.1.4 的三轮档位对照、资源参数筛选、原生长文档窗口与问题页 OCR 复测见[调优指南第 16 节](performance-tuning.md#16-mineru-414-的档位与参数选择)。区分结构性验收与逐页语义质量：保留全页/资产不表示低清证书、单位或引用上标全部准确。窗口变化产生的内容差异也应保留，不只记录较快的一轮。

性能报告至少记录代码/依赖/镜像版本、文件摘要、页数与图片数、有效参数、预热方式、重复次数、错误率和资源峰值。保留报告到私有 output 子目录，在版本提交中说明报告位置；不要把执行过程中不断增长的测试数量写入每份说明。

共享 GPUStack 主路由的多节点对照另记录每台 parse 进程数、共享解析/视觉槽、实际采样和在途文件数。用单 deployment 指标确认各 DP rank 增量；跨主机时钟偏差不能算作阶段耗时。同步/普通与 two-stage 的图片筛选不同，需记录实际增强图片数。字段检查先核对合法 Unicode/HTML/LaTeX 表达，格式误报与真实遗漏分别保留；完整方法见调优指南第 15 节。

可复现的 API 派发对照保留在[调优指南](performance-tuning.md#13-api-与解析容量分离)。其短样本结果不能外推为 Python 升级收益，也不能作为单卡/三卡的完整吞吐对照。

已完成合成 400/1000 页与原生 1016 页整本 SDK 实测，条件和结果见[调优指南](performance-tuning.md#14-长文档与图片回归测量)。固定 input pytest 清单仍按上述范围执行，不能把 SDK 测量等同于所有入口或 20 万页批量容量承诺。正式处理前按[大文档流程](ai-integration.md#53-多份-4001000-页-pdf-的投递流程)先做整本单文件，再测试 2、3 个在途文件及故障恢复。

## 长文档样本构造

`src/scripts/build_pdf_case.py` 将输入 PDF 按顺序循环复制到指定页数，不修改原件、不拆分服务任务。输出目录必须新建；case.pdf 与 manifest.json 保存文件摘要和逐页来源，仅留在私有 output。

```bash
uv run python -m src.scripts.build_pdf_case --sources input/p2.pdf input/fese.pdf \
  --pages 400 --output output/long-cases/mixed-400
```

复制扩页用于检查页号、重复图片、内存和任务生命周期，不等同于同规模不同内容文档的性能；须同时测试原生长文档。质量断言应从实际源页建立，不能只要求返回 SUCCESS。

## 私有图片提示词对照

从真实 PDF 的解析资产选图，逐张核对后编写 JSON 数组清单。图片路径相对仓库根目录，`required`/`forbidden` 为 Python 正则；同一清单对所有候选使用同一规则，保留失败结果。示例仅示意结构，实际数字必须来自原图：

```json
[{"name":"figure-a","image":"output/cases/figure.jpg","context":"原文标题及相邻正文","required":["52\\s*%"],"forbidden":["Image Description:"]}]
```

```bash
uv run python -m src.scripts.benchmark_vision \
  --cases output/cases/vision.json --output output/vision-benchmark \
  --concurrency 3 --repetitions 3
```

`--prompt-file` 替换默认提示词用于对照；采样由 `VLLM_VISION_*` 环境覆盖。输出目录必须新建，保存清单/图像摘要、逐请求原始响应、检查结果、token 和耗时；出现空/截断响应或检查失败时退出非零。每张图遍历每个配置端点及每个 seed，随机化执行顺序；记录分端点耗时与容量等待，不启用故障切换掩盖单端点问题。该工具直接调用图片模型，不测完整 PDF/Celery。人工复核数字归属、流程关系与遗漏，不能只凭正则通过采用更短的提示词。上下文、响应和图像均保持私有。

## 文档工作台浏览器检查

在安装了 Playwright 及其 Chromium 的独立开发环境运行 `python tests/browser_gateway.py`。测试在浏览器内拦截全部请求，以模拟网关检查桌面和手机布局、鉴权、拖放、模式与队列、回执恢复、相同幂等键重试、进度、下载与断开。测试不读取生产凭证，不连接真实节点。另用 `node --check deploy/gateway-web/app.js` 和 `node --check deploy/gateway-web/api.js` 校验模块语法。

获准上线时，在候选入口用非敏感合成文件核对真实结果。正式切换后核对原任务 ID 能继续查询，匿名请求仍被拒绝，旧 API 和在途任务未中断。

## 文档治理检查

独立仓库使用固定 docpact 0.1.9；无需父 workspace 或运行服务。

```bash
cargo install docpact --version 0.1.9 --locked
docpact route --root . --paths src/routers/job_router.py --format json
docpact validate-config --root . --strict
docpact lint --root . --staged --mode enforce
```

`--staged` 包含新文件。也可用明确 `--base <sha> --head <sha>` 检查提交；实际复核后用 `docpact review mark --root . --path <文档>` 记录证据。配置按 API、处理/持久化、批量客户端、部署/依赖和验证分组复用现有 docs，不引入第二套架构说明。CI 对 PR 的 base/head 运行同样的强制检查，push 只检查配置有效性。治理检查不能替代上面的 Python 或真实服务验收。

---
docType: agent-contract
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

# TianGong AI Unstructure Serve 代理说明

仓库为 `tiangong-ai/unstructure-serve`。仓库应用依赖基线是 MinerU 4.2.3 + DocVortex 0.6.24 + mineru-vl-utils 2.0.9 + CPU ONNX 小模型，由 `uv.lock` 固定，部署使用 Python 3.13.15。GPUStack 和原生 Docker vLLM 模型镜像使用独立的 MinerU 4.1.4 基线。API 与 worker 仍在应用环境运行，`.venv` 使用基础 mineru + CPU ONNX，不安装 Torch/vLLM；四档不依赖 all/full extra。仓库基线和模板不代表某台运行中的服务已经升级，切换前须按实际依赖与镜像验收。验证范围与命令见 [验证指南](docs/validation.md)。


## 文档治理

[文档工作台](docs/cluster.md#文档工作台) 的静态资源在 `deploy/gateway-web/`。保持同源，只通过现有网关鉴权，不持久化密钥。修改后运行 [隔离浏览器检查](docs/validation.md#文档工作台浏览器检查)。发布静态资源不重启 API、调度器或执行节点。

共享网关使用 [本机授权管理](docs/cluster.md#本机授权管理) 的 `python -m src.cluster.access`。调整鉴权时在隔离实验中验证原令牌兼容、跨项目隔离、同项目共用窗口、轮换取件、到期和吊销。令牌只在私有文件交付，不得输出或写入仓库。

[cluster 隔离实验](docs/cluster.md) 使用独立 Redis 命名空间和私有输入暂存目录。调度器按整份文件选择节点，节点复用现有 API、Celery 和本地检查点。改动 `src/cluster/` 后运行 `.venv/bin/python tests/cluster_lab.py`，需要本机 redis-server。测试与生产的队列、节点、工作目录和凭证严格分开。真实模型验收需另行获准，单独报告。

共享入口的客户端窗口按调用方独立计算。节点显式配置 urgent 名额时，两级任务各自计数，不互借。变更调度时验证两种占满顺序、在途任务跨版本接续及回执隔离。

持续负载用 [脱敏论文分档测试](docs/cluster.md#脱敏论文分档测试) 的独立客户端。先确认脱敏、外部采样与 worker 逐请求让行均有效。按固定时窗比较完成页数，排空与下游校验通过才可升档。实验文件不得进仓库或业务入库流程。

直连与网关按固定工作量对照时，须固定输入顺序、节点容量和模型并发，把排空算入耗时。生产共享和暂停提交时的结果分开统计。改调度周期时复核空队列、仅有在途任务、普通与紧急排队、失联重试和心跳。

GPUStack 应用可按主机配置共享解析池。使用 `deploy/manage.sh` 的 app4 或 workers4，核对本机 `MINERU_PARSE_SLOTS` 与 `MINERU_PARSE_POOL_THREADS`。缩容前排空任务并用旧配置停止旧组，清理多余的 PM2 进程。参见[部署与恢复](docs/mineru_4_upgrade_usage.md)。

本仓库使用本地 `.docpact/config.yaml`（`layout: repo`），独立 clone 也必须执行；workspace 配置负责跨仓集成，不能代替本仓库检查。使用 docpact 0.1.9（`cargo install docpact --version 0.1.9 --locked`），先按修改路径执行 `docpact route --root . --paths <路径列表> --format json`，阅读命中的说明；修改后执行严格配置检查和显式 diff lint，见 [验证指南](docs/validation.md#文档治理检查)。GitHub PR 使用同一版本强制检查。新文件须显式暂存或传 `--files`，不要用仅检查 tracked diff 的方式遗漏。

`route --paths` 的多个路径以逗号分隔。首次为受管 Markdown 添加复核记录时，补齐文档类型、用途和 checkPaths 等元数据；`review mark` 只填写复核日期与提交。提交前检查 staged，提交后以 PR 基准与最终 HEAD 再检查完整变更范围。

## 文档与修改约定

- 未闭合的 `<think>` 输出属于不完整推理，按端点故障冷却/尝试备选；备选耗尽后任务失败，不能写为“图片内容无法识别”的成功检查点。完整但清理后无内容的响应仍保留既有标记规则。
- `.env.example` 默认继承 Compose 的当前模型镜像标签；按主机显式覆盖标签时，须与实际镜像版本及验收结果一致，避免复用旧模型环境。

- GPUStack 多应用部署使用同一份 main 与锁文件；共享应用参数骨架在 `deploy/gpustack/application.env.example`，主机端点、key、Redis、存储和锁目录仍由私有配置维护。启动/恢复/停止指令必须区分 app4/ordinary 与 GPUStack 模型生命周期，不按本机卡数启动原生 model/model4。历史实验工作区先逐项比较祖先提交并保全差异，不把旧接口方案覆盖到当前 main。
- 图片 provider 已配置但调用失败时，任务错误保留脱敏的异常类型链（包括上游超时），不能统一报成缺少 key；日志与公开错误不附带上游异常正文。仅无可用图片内容仍按原规则处理，超时仍失败并保留检查点，不隐式重投整份文档。
- 常规测试隔离任务目录与 parse/vision 容量锁；独立 worktree 借用虚拟环境时用 `python -m pytest` 确保测试当前源码，不能让测试竞争生产槽位。
- GPUStack 专用部署在所有 API 与 worker 明确设置 `VISION_PROVIDER_CHOICES=vllm`；只设置首选 provider 不会禁用其他已配置 provider 的回退。变更允许列表会改变执行 profile，须先排空任务，不复用不同回退策略的图片检查点。

- **每次修改代码、配置或说明，都同步更新本文件涉及的规则或入口。**
- 当前文档入口：[README](README.md)、[部署与恢复](docs/mineru_4_upgrade_usage.md)、[AI 接入](docs/ai-integration.md)、[批量客户端](docs/batch-processing.md)、[普通任务](docs/mineru_with_images_task_usage.md)、[two-stage](docs/two_stage_task_usage.md)。
- 开发维护资料：[依赖](docs/dependencies.md)、[架构](docs/architecture.md)、[调优](docs/performance-tuning.md)、[验证](docs/validation.md)。均纳入 Git，但只有 AI 接入指南通过指定文档路由提供；不能挂载整个 docs 或在 llms.txt 中链接开发资料。
- 文档与示例仅使用相对文件路径；shell 命令以仓库根目录为工作目录。HTTP 路由和服务 URL 不是文件路径，保留实际写法。共享目录在部署时解析并保持所有进程一致，不在说明中写机器目录。
- 已完成的升级评估、过期依赖清单、逐轮操作流水账由 Git 历史追溯，不追加到当前指南。保留有明确条件、复现方法和边界的测量依据；不要把测试数量或私有机器状态重复写入每份说明。
- `.env`、`.secrets/`、输入文件、模型、结果、日志和回滚环境保持私有。公共配置骨架为 `deploy/secrets.example.toml`；不要在 PM2 模板写凭证或实际视觉服务地址。
- README 保持功能和入口简明；部署细节集中到部署说明，队列/字段细节集中到对应任务文档。例子中的默认值必须区分代码缺省、模板值和本机覆盖。
- README 顶部提供以当前工作区为定位方式、可复制给 AI 的初始化启动、故障恢复、安全停止指令，覆盖 model/app/ordinary 三个部署组及依赖检查。停止须先停提交来源并等已提交任务及阶段队列收敛；共享 Redis/独立图片模型先识别归属，不随本项目停机。CLI 中断不取消服务端任务，恢复保留原记录；不以 /health 或 /ready 单项成功代替完整验收。

- 根目录文档只保留 README.md 与 AGENTS.md；专题说明位于 docs，PM2 模板位于 deploy/pm2，Compose/Docker 位于 deploy/mineru-vllm。统一运维入口为 deploy/manage.sh，start 跳过已 online/launching 的进程，更新配置用 restart；PM2 cjs 根据配置文件位置解析项目目录；直接调用 JSON 模板必须在仓库根目录。Gunicorn 参数集中 deploy/gunicorn.conf.py，缺省 4 worker、5000+0..500 请求回收，PM2 退出窗口 1900 秒。

## 主要入口

| 文件 / 目录 | 职责 |
| --- | --- |
| `src/main.py` | FastAPI 路由、Bearer 鉴权、日志和 shutdown；退出时等待 scheduler 收敛 |
| `src/routers/guides_router.py` | 仅提供 `/llms.txt` 索引和 `/guides/ai-integration.md` 原始 Markdown，继承全局 Bearer；不挂载 docs 或仓库目录 |
| `src/routers/` | 同步/异步解析、Markdown、健康检查与队列状态 |
| `src/scripts/batch_parse.py` / `batch_runner.py` | 三个异步入口的统一批量 CLI、流式上传、滚动任务与 JSON 续跑；旧 two-stage 脚本复用调度核心 |
| `src/services/mineru_service_full.py` | MinerU 4 SDK 兼容层、保存资产、归一化 Content List V1 |
| `src/services/content_projection.py` | 普通、同步图片与 two-stage 共享的旧业务块投影；图片选择/增强留在调用方 |
| `src/services/gpu_scheduler.py` | 排队、进程隔离、hard timeout、任务进程组收尾 |
| `src/services/mineru_with_images_service.py` | 图片描述并发及同步 DOCX TXT 增强 |
| `src/services/mineru_task_runner.py` / `tasks/mineru_tasks.py` | 普通 Celery 任务，复用 scheduler 与响应合同 |
| `src/services/shared_parse_app.py` / `shared_parse.py` | 公共解析队列、按优先级领取、清单持久化后的后续交接 |
| `src/services/handoff_recovery.py` | 本机按代次索引恢复有效解析检查点对应的未确认交接 |
| `src/services/two_stage_pipeline.py` | two-stage 下游 dispatch/vision/merge 及旧解析消息兼容 |
| `src/services/job_store.py` / `durable_pipeline.py` | 持久身份、输入、阶段锁、解析/单图检查点、原子结果和过期墓碑 |
| `src/services/job_submission.py` / `src/routers/job_router.py` | 幂等提交、轻量状态、结果下载和显式恢复 |
| `src/scripts/manage_jobs.py` | 本地清单、发布恢复、阶段恢复和保留期清理（默认预览） |
| `src/services/vision_service.py` / `vision_service_openai_compatible.py` | provider/model 兜底与 OpenAI-compatible 客户端池 |
| `src/services/vision_capacity.py` / `vision_health.py` | 本机共享容量、半开恢复、定时健康探测与本地状态查询 |
| `src/services/vision_prompts.py` | 视觉提示词；原生 DOCX 图片使用严格 OCR |
| `src/services/pdf_text_layer_reconcile.py` | 按同页 PDF 文本层修正 checkbox 状态 |
| `src/utils/file_conversion.py` / `file_validation.py` / `mineru_support.py` | Office/图片转 PDF、上传文件头魔数校验与 `InvalidInput` 分类、本服务扩展名边界 |
| `src/utils/text_output.py` | 共享 Unicode 清理、TXT 拼接和视觉标记清理；不重复 UTF-8 编解码 |

## 解析合同

- 六个 POST 入口均有 `tier` 表单枚举：`flash/basic/standard/advanced`，不传固定 `advanced`，非法值 422。枚举位于 `src/utils/mineru_backend.py`；任务通过现有 `backend` / `backend_value` 字段保存提交时的选择。
- 识别质量优先：HTTP/CLI 默认和常规调用示例统一使用 advanced。standard 只作为经过代表性业务样本质量验收后的可选档位，不以耗时改善或结构检查通过推定质量等价；四档和资源参数继续可调。关键正文、阅读顺序、表格、公式/单位、引用及图片须对照原页核验；实测条件与限制集中在调优指南第 16 节。改变 tier 使用新批次目录，旧批次按原参数续跑。
- `/mineru`、`/mineru_sci`、`/mineru_with_images` 和两个普通 `/task` 的 `chunk_type`、`return_txt` 是 **query 参数**；仅 `/two_stage/task` 将它们定义为 form。文档、curl 和脚本示例必须按真实 OpenAPI 编写。
- 直接服务调用未指定档位时读取 `MINERU_DEFAULT_TIER`，再兼容旧 backend；两者均未配置时使用 `advanced`。旧映射：pipeline→basic、hybrid→standard、vlm→advanced。旧名称只影响档位，大模型推理仍走 Docker；不要重新引入本机引擎。
- OCR 策略仍由 SDK `method=auto/txt/ocr` 或服务环境 `MINERU_DEFAULT_METHOD` 控制；HTTP/统一批量 CLI 不公开 ocr_mode，客户端设置该环境不会传给服务。问题页可在隔离 SDK 中对照 OCR，切换生产模式需排空并按 profile 边界重载，不据两页诊断全局强制 OCR。
- PDF、受支持图片和 Office 转 PDF 清单才是服务输入边界；Markdown/TXT 拒绝。不要因上游新增格式而自动扩大接口范围。入口上传先按固定 4 KiB 头部只读校验非空及声明扩展名对应的文件头魔数（例如 `.pdf` 首 1024 字节须含 `%PDF-`、HTML 伪装成 PDF 或空文件返回 400），再写盘或入队；受支持图片（`.png/.jpg/.jpeg/.webp/.bmp/.tif/.tiff`）在解析前经 `file_conversion.py` 展平透明通道、按 EXIF 转正并转成 96 DPI（长边上限 A2 1684 pt）PDF 再送入 MinerU，避免上游 200 DPI 缩放导致密集表格漏检。隔离解析与 `job_store` 保留 `InvalidInput` 错误分类（含 MinerU `InvalidRequestError` 与损坏图片），与节点/运行故障区分。
- `parse_doc()` 使用无状态 `mineru.parser.parse`，默认 PDF `page_range=all`。零基 start/end 转成一基范围，保留源页号；返回 `(content_list, artifact_dir, None)`。先通过公开 `ParseResult.save()` 保存 MiddleJson/图片，再渲染 V1 并补齐旧字段；图片引用缺失必须失败。MinerU 4.1 已移除原始 `model_output.json` 导出；保留 `dump_debug_intermediate` 参数以兼容调用，传 true 时明确警告但不伪造诊断文件，`log_debug_intermediate` 继续控制结构化产物的 debug 日志。
- 所有解析档位、`/ready` 和持久执行 profile 共用 `mineru_service_full.get_mineru_config()`。先以不覆盖进程环境的方式读取 `.env`，再为缺失值设置 `MINERU_MODEL_SMALL_BACKEND=onnx`、`MINERU_MODEL_ONNX_DEVICE=cpu`，最后惰性调用上游 `get_config()` 并检查实际值。显式 `gpu`、`auto` 或 `torch` 不会被静默改写，而是在进入解析器前拒绝；SDK 被提前缓存为非 CPU 配置也必须拒绝。不要引入全局 GPU 自动探测、混合调度或重置上游私有配置缓存。
- `img_caption/img_footnote`、chart/code/index/page_footnote 映射和 bbox 单位需保持下游兼容；同时写旧命名 `_content_list.json` 供诊断。异常继续冒泡，不返回空值伪装成功。解析结果为空时，仅对所选 PDF 页文本层累计至少 32 个非空白字符的情形抛错；空白页、无文本层扫描件和非 PDF 不按这个阈值误判。
- Office 主结果先经 LibreOffice 转 PDF，再使用所选 tier。项目字体按部署手册放在私有 output/office-fonts，只给转换子进程加载。带嵌入字体的中文 DOCX/DOCM 按 src/utils/office_fonts.py 校验文本层，覆盖不足只在临时副本取消嵌入引用重试一次，仍不足就失败。每次转换独立 profile，共用原超时预算，不改原件或既有检查点。
- 仅同步 `/mineru_with_images` 的 `.docx + return_txt=true` 使用额外原生 DOCX flash 分支生成 txt，result/页码仍来自 PDF。该分支图片按原文顺序插入严格可见内容 OCR，不附加 caption/footnote 或根据上下文推断实体。普通任务和 two-stage 不启用该分支。
- `chunk_type=true` 保留 title/header/footer 和原阅读顺序，视觉增强的图片块标 image，忽略 page_number 块；普通正文/表格可能没有 type。txt 按同序拼接，标题段后两个换行，普通段后一个换行。普通响应省略 null 字段、任务失败查询返回 500；two-stage 保留 null、任务失败查询返回 200 状态体，调用方仍须检查 state。
- 旧业务结果转换集中在 `content_projection.py`，保留 plain 与图片模式的清理后空文本、图片类型及原位增强差异；不修改 `/mineru_sci` 当前参考文献保留行为。适配层仍保存完整 MiddleJson/资产，再渲染 V1；不因上游新增 API 而采用其任务 ID、24 小时回收或同步 202 合同。
- checkbox 修正在已有 checkbox 符号时触发 `pdftotext -bbox`，按源页和选项匹配；缺工具、超时或抽取失败则跳过。补回缺失首符号仅允许同页唯一完整选项组、至少两个其他符号仍在、首标签至少四字；歧义、短标签、额外文字或跨页不得补。环境开关与超时见部署配置。

## 视觉与资产

- 默认视觉 provider 为 vLLM，默认模型为 `nv-community/Qwen3.8-Flash-Next-NVFP4`；代码兜底、模型枚举、`.env.example` 与 PM2 模板须同步。真实视觉端点仅写私有配置，不替换 MinerU 解析模型端点。模型切换后更新执行配置 revision、排空并重载 API 与相关 worker，旧检查点不得混用。
- OpenAI/Gemini 实现仍可显式配置。未知 provider/model 在同步图片接口及普通图片任务中宽松接收，由服务兜底；two-stage 则在路由层校验枚举并可返回 422。
- vLLM 必须有 `VLLM_BASE_URL(S)` 才可用，API key 可选。此地址是独立图片描述模型，与 `MINERU_MODEL_VLM_SERVER_URL` 不同。
- OpenAI/vLLM 复用客户端池。vLLM 通过 vision_capacity.py 在本机共享端点轮换和槽位，缺省每端点 16、等待 180 秒、临时故障冷却 30 秒。所有调用方共用 VLLM_VISION_SLOT_DIR；槽数变更须排空并统一新目录，不能删除在用锁。等价 URL 去重，不同 DNS 别名指向同一服务需配置方确认。连接/超时/408/429/5xx、空/截断及普通图片清洗后仅剩包装内容的响应可冷却切换，400 等请求错误直接失败；同一次端点切换只编码图片一次。若最终只有无可用内容这一类失败，只在该图片 text 写入 `[图片内容无法识别]` 并继续处理；备选耗尽后仍有连接、超时、截断、请求或资产故障则任务失败。不按尺寸直接忽略小图。不要把视觉故障切换能力误写成 MinerU 解析端点的能力；MinerU 多 URL 池只有进程内轮换；三卡或四卡部署的单 URL 由容器内 vLLM 做请求负载均衡。
- 独立 PM2 `vision-health-monitor` 属于 app 组，也可通过 `deploy/manage.sh ... vision-health` 单独管理；同目录文件锁确保只有一个探测进程。缺省每 10 秒并发检查健康接口与模型列表，每端点两次 GET 共用 2 秒总期限、同轮最多 8 个端点；404/405 的健康接口回退模型列表，认证/服务错误不能当作健康。请求使用相同鉴权和路径前缀，不跟随重定向。探测状态保留端点/模型摘要，30 秒过期后回退被动熔断与单请求恢复；健康成功不能解除推理熔断，全部端点被新鲜健康/模型状态排除时明确失败。无配置则探测进程空闲，探测只覆盖独立 vLLM 图片端点，不改变 API /ready。
- 视觉请求默认 `enable_thinking=false`，采样参数由 `VLLM_VISION_*` 覆盖。同步图片采用单线程池滚动补位，由 `VISION_BATCH_SIZE` 控制每请求在途上限（代码/模板 3），不是所有 API 进程共享限额，也不控制 Celery vision threads/32；上下文在请求前固定，不将生成描述回灌为后续上下文。无可用内容使用显式图片标记，不用 base_text 冒充识别结果；其他视觉异常使请求/任务失败。OpenAI-compatible 空响应或非 stop 结束在端点层必须判失败并尝试可用备选；截断内容不能作为成功结果。Qwen3.8 Flash Next 部署采样模板为 temperature/top_p/top_k/presence_penalty=0.2/0.8/20/0，通用代码默认仍为 1/1/40/2。
- 默认 OpenAI-compatible 提示词放在 system，文档上下文作为 user 数据；自定义 prompt 保持优先。图表只提取印出的值，不根据柱高/坐标估算；流程图保留中间步骤。增强时以独立视觉结果替换 SDK 生成的图示正文，仍保留印刷标题/脚注；纯解析和被筛除图片保持 SDK 内容。
- vLLM 视觉客户端默认连接/TLS 预算 5 秒（VLLM_VISION_CONNECT_TIMEOUT_SECONDS），单次读写阶段预算 180 秒（VLLM_VISION_TIMEOUT_SECONDS），SDK 重试 0 次（VLLM_VISION_MAX_RETRIES）；若读写预算更短，连接也采用该较短值。连接失败、超时或临时服务错误切换其他端点，故障端点共享冷却后只放行一个半开推理请求，完整非空响应成功后才恢复并发；失败继续冷却，进程退出释放探测租约，旧在途成功不能覆盖新故障；这些不是整份任务的墙钟截止时间，不用缩短推理预算代替连接故障切换。
- 默认图片提示词保留图中数字、单位、标签和关系，合并同类数据，避免重复 caption、无关引言和推断数值；不压缩图片或按字数硬截断。清理仅处理开头完整 thinking 段和确定的中英文套话，保留正文及不确定性。普通图片在端点租约内先校验清理后的内容，再允许半开端点恢复；原生 DOCX 严格 OCR 跳过该预检及套话、Page/ChunkType、Image Description 标记清理，避免误删原图文字。自定义 prompt 继续优先。
- two-stage 保留相对面积、分辨率、体积和长宽比筛选，不设每页数量截断；印刷图题独立于 SDK 生成正文，有图题的稀疏图不能仅因压缩字节少而丢弃。所有图片增强入口仅在单文档内复用相同图片字节及相同语义上下文的请求，重复位置仍逐一回填。默认 key 只忽略生成的页位置标记，自定义 prompt/严格 OCR 保留位置；不同标题/上下文不得合并。缺资产或缺视觉结果必须失败；无可用内容的显式标记是非空视觉结果并在持久任务中作为单图检查点保存。合并保持原位；清理视觉输出中的 Page/ChunkType 标记和固定说明前缀。

- 六个解析上传入口统一通过 `src/utils/upload_io.py` 在线程池内按 1 MiB 分块持久化；Office 和 broker 提交不直接阻塞事件循环。同步解析用 shield/wrap_future 等待，HTTP 超时后源文件延迟到实际任务结束再清理。Pydantic 响应直接序列化 JSON，保留 null/pretty 合同。

## 队列与进程

- 持久任务存储通过 `MINERU_JOB_STORE_DIR` 指定，缺省仓库 `output/jobs`；所有 API/worker 必须共享同一可靠本地文件系统。任务身份绑定原始文件摘要、文件名、模式及参数；同幂等键不能替换内容。原子文件提交结果，元数据落盘失败不能抹掉已提交结果；清理按 publication→lifetime 顺序取得独占锁并保留过期墓碑，不能删除仍在发布/执行的任务或锁文件。该存储不是跨主机分布式协调。

- 三个异步 POST 支持 Idempotency-Key，保存原始输入后只发送 job_id/generation 引用，固定返回已知 ID/PENDING，不读取发布后的 Redis 状态；不明确发布返回含 ID 的 503 并保留输入。重复键与不同参数/内容冲突 409，过期墓碑 410。Office 转换在异步 parse 隔离进程内执行。
- durable_pipeline 保存整本 parse manifest、逐图输入及结果；阶段排它锁与生命周期共享锁防重复/清理竞态。默认每波 MINERU_VISION_WAVE_SIZE=32，整波完成才发下一波，慢图会阻塞后续波次；不是逐图滚动补位。图片完成返回稳定小引用，全文不得再次放入 chord callback 或 Redis 结果。普通任务也复用整本与逐图结果；只有完成标记提交后才成功，工作区不在 merge 中删除。
- GET /tasks/{id}/status 不返回全文；/result 校验摘要后流式返回业务 JSON，持锁覆盖下载/断连；POST /resume 在无活跃阶段时提升 generation，旧代消息禁止写入。旧三类 GET 先查持久存储再回退 Redis，并保留各自 null/失败码合同。旧任务不自动迁移。
- 检查点冻结执行配置摘要（含 MinerU/DocVortex 版本、`small_backend`、`onnx_device`、解析和实际视觉选择、prompt/采样、端点摘要），配置不一致拒绝复用；同模型别名替换权重时提升 MINERU_EXECUTION_PROFILE_REVISION，改变阶段输出语义时更新执行 profile 协议版本。SDK 升级即使仍使用 CPU，也不能将旧检查点补字段或重算摘要后强行复用，4.1.4 应用检查点不能直接在 4.2.3 环境 resume；需要续算时恢复原代码、锁文件和配置，或明确创建新任务。视觉输出版本 2 将无内容响应写入单图标记；在其他设置完全一致时允许版本 1 的已完成解析/视觉检查点继续复用，未完成图片按新策略处理，纯解析版本仍为 1。失败发生在整本解析完成前仍需重做解析；模型响应后落盘前退出也可能重算该图，不承诺 exactly-once 或按页续算。
- 后续交接按代次记录 handoff 为 pending/uncertain/published，与首次 publication 分开；发布端最多重试两次。耗尽后保留非终态 `STARTED` 与 `handoff=uncertain`，让调用方继续查询同一 ID。实际解析或后续处理失败仍为 `FAILURE`。接收方可确认交接。
- app/app4 启动 `parse-handoff-recovery`，按首次发布前写入任务根目录 `.handoffs` 的任务及代次索引轮转检查。只有首次发布已确认、当前代已被公共 worker 领取进入 `STARTED` 且检查点有效时才补后续交接。新代处于 `PENDING` 时仍按优先级等待领取，即使保留了旧代的检查点。该进程不重做解析或重发未确认的首次发布；必要时用 manage_jobs recover 原代恢复。缺少检查点或已发布后续丢失时，用 resume 提升代次并复用有效完成阶段。
- gc --retention-days 7 缺省预览，--apply 才清理已结束且无活跃租约的任务。未配置自动定时清理；按磁盘余量和后续积压设告警，必要时暂停新增提交。
- 三个异步入口在同节点共用 `queue_parse_shared`，由 `src.services.shared_parse_app:celery_app` 的 worker 消费，Redis 消息优先级 urgent=0、normal=9。空闲 worker 优先领取已在队列的 urgent；已领取任务不抢占。普通入口保留不区分大小写的 urgent 及其他值回落 normal，two-stage 仍是严格枚举。同步入口直接竞争本机解析槽，严格调度验收隔离同步和旧解析流量。各节点用不同 Redis 实例或 DB，保持本地任务目录的归属。
- 普通 app `src.services.celery_app` 消费 `queue_urgent,queue_normal`，新任务只运行 `mineru.finish_durable` 后处理，旧普通解析任务名仍兼容。two-stage 的后续使用 vision/dispatch/merge 各自的命名队列，`queue_parse_gpu/queue_parse_urgent` 只服务旧解析消息。新下游要求有效解析检查点，失败或恢复时统一经公共队列，不能自行重新解析。公共解析 app 根据 `CELERY_SHARED_PARSE_QUEUE` 订阅唯一队列，API 与公共 worker 同步该值。其他队列设置仍与后续 worker 的 `-Q` 一致。
- 三个 Celery app 共用 `celery_runtime.py`：Redis 的 broker/backend/app visibility_timeout 一致读取 `CELERY_VISIBILITY_TIMEOUT`（代码 3600 秒、模板 21600 秒），`CELERY_RESULT_EXPIRES` 缺省 86400 秒。确认期限须覆盖领取至后续交接的最大耗时，并在共享 broker 的各应用同步；延长会推迟崩溃后重投。后续阶段按命名队列路由，`-Q` 顺序不能提供稳定的优先领取保证。dispatch 使用 `self.replace` 启动 chord，禁止在任务内等待 `result.get()`。
- API 与 worker 共享 broker/backend/任务目录；跨容器时目录绝对路径一致。`PENDING` 也可能是未知或过期的旧 ID。`queue_status` 分开报告公共解析的 urgent/normal ready 数，队列统计与最终结果分开核对。
- scheduler 每个历史 GPU_IDS 池缺省有 3 个派发进程（MINERU_SCHEDULER_WORKERS），避免 HTTP 连接亲和造成单池串行；实际解析总数仍由共享槽位限制。scheduler 在独立子进程中解析，Linux 使用 parent-death signal 和任务进程组；仅在 hard timeout、父进程退出或结果返回后清理该任务组。不能按名称/运行时长全局误杀解析进程。
- 隔离任务发送成功/失败结果后，在解释器退出前先关闭本任务已加载的 MinerU VLM runtime，再独立关闭已加载的 DocVortex 渲染池。MinerU 4.1.3 的空闲 runtime 退出修复不替代此主动生命周期。不要为未使用 VLM 的任务额外导入或初始化 SDK，也不要关闭父进程/worker 的共享运行时；SDK 清理失败仍须执行渲染池清理。保留原 hard timeout、正常退出窗口与进程组收尾作为兜底，不通过缩短等待、提前返回或忽略 atexit 错误来跳过清理。
- `run_isolated_call` 使用 Pipe 接收线程配合子进程存活检查，子进程无结果退出时报告退出码，不等到整段 hard timeout；超时包含执行及结果传输，进程组清理可额外消耗退出窗口。大结果传输也必须持续监督，不退回先 join 再读取的死锁模式。
- 普通后续模板 threads/16；公共解析采用三个独立 solo/1 worker，app4 增加第四个，prefetch=1、late ack。PM2 名 celery-two-stage-parse、-2、-3、-4 保留。每个解析 worker 的 VLM 并发预算为 8，PM2 停止窗口 1900 秒；并非全局并发上限。避免 daemonic prefork；保持临时文件 finally 清理和正常 shutdown 等待。
- API 和 parse PM2 模板均显式设置 processing window=64，减少长文档渲染内存；这是内部窗口大小，保留整本解析和跨页后处理，不是页数上限。不要为了多卡吞吐先把 PDF 拆成独立单页任务。
- CPU ONNX 模板每个模型会话的 intra/inter 线程数为 16/1，防止高核数机器上自动线程池过度竞争；这是本机混合 PDF 测量后的配置，不是整个进程的线程上限。VLM 并发保持 8；4 线程及 VLM 16 均有对照证据，不凭单个短文档结果扩大并发。

- `parse_capacity.py` 通过 Linux flock 在同一主机的 API 子进程、公共解析和旧解析消费者间共享解析槽，缺省 `MINERU_PARSE_SLOTS=3`、等待上限 1800 秒；目录由 `MINERU_PARSE_SLOT_DIR` 指定，缺省系统临时目录下 `tiangong_mineru_parse_slots`，在模块加载时固定，不能跟随每任务 Office 转换临时目录改变。所有参与进程必须使用相同目录/槽数；不是跨主机分布式锁。不删除正在使用的锁文件；fork 的渲染子进程关闭继承租约，进程退出自动释放。scheduler hard timeout 包括等待槽位时间。

## 配置与运维

- GPUStack 原生托管使用 `deploy/gpustack/mineru-backend.example.json`；worker 负责模型生命周期，内置网关负责动态实例路由与负载均衡，应用仍由本项目 PM2 管理。迁移、鉴权、共卡端口预算及回退见 [GPUStack 运维](docs/gpustack-workers.md)。同一模型不得同时由原 PM2/Compose 与 GPUStack 启动。
- GPUStack 的逐卡 PDF 验收使用单 deployment 的通用代理路由；`MINERU_TEST_VLM_API_KEY` 从私有文件在进程内加载，同时用于指标与解析请求。多目标路由的指标可能来自不同副本，不能用于单实例 DP 计数差分。
- 共享 GPUStack 主路由时，parse worker 数不与本机 GPU 一一绑定；先核对两台应用合计的解析槽和每文档 VLM 并发，再测客户端在途窗口。独立图片模型须在所有应用核对实际采样参数，不能只切换 URL/model；Qwen3.8 使用已验证的 0.2/0.8/20/0 模板。视觉槽位属于主机范围，变更时排空并统一新目录；具体预算与验证边界见调优指南。

- 进程环境优先于 `.env`，再回退到 `.secrets/secrets.toml`。PM2 `env` 属于进程环境，不会被 `load_dotenv()` 覆盖；Python 加载 `.env` 不会替调用方 shell 导出变量。
- MinerU 4.1.3 的可选 Doclib 遥测默认开启，应用与模型部署模板显式禁用 `MINERU_TELEMETRY_DISABLED=1`。当前无状态 parser 不使用 Doclib；不据此引入其 Tasks API、动态 Router 或资源管理协议。直接运行上游工具时另核对启动环境。
- 配置模块仍要求 TOML 的 FASTAPI/OPENAI/GOOGLE/VLLM 段存在；复制 `deploy/secrets.example.toml` 初始化。公开模板不得包含实际凭证；部分字段空串会回退到 TOML，不代表清除原配置。
- 三卡部署入口为 `deploy/pm2/ecosystem.vllm.parallele.config.json` → `deploy/mineru-vllm/serve.sh parallel`，合并基础 Compose 与 `deploy/mineru-vllm/compose.mineru.parallel.yaml`。单容器绑定 GPU 0/1/2，vLLM DP=3、TP=1，通过单地址内部负载均衡；不设置 external/hybrid LB。PM2 前台托管 Compose，停止超时 70 秒覆盖容器 60 秒退出窗口。启动器仅解析 Compose 配置的镜像名；本地已有该最终镜像时使用 `up --no-build --pull never`，缺失时按原流程 `up --build`，PM2 恢复亦如此。更新 Dockerfile 后须更新镜像标签并显式验收，不能用旧标签暗示代码已重建。单卡基础 Compose 与其他独立容器模板是可选拓扑，不同时管理同一 project。应用 `GPU_IDS` 不控制 Docker GPU。复用已有缓存卷时通过 `MINERU_DOCKER_*_VOLUME` 指定并启用 `MINERU_DOCKER_VOLUMES_EXTERNAL=true`，不删除原卷。
- 四卡可选入口为 `deploy/manage.sh start model4` 与 `deploy/manage.sh start app4`，对应 `serve.sh parallel4`、四 GPU Compose 覆盖和第四个 parse worker。三卡入口及默认参数继续独立可用；同一主机只启动一种模型拓扑。统一管理脚本在启动或重启 model/model4 前拒绝另一种拓扑仍在线的情况；不要直接无 `--only` 启动整份 PM2 cjs。
- MinerU2.5 Pro 2605-1.2B 权重没有独立的 lm_head.weight；上游 2026-10-08 才在顶层配置声明 tie_word_embeddings=true，旧本地缓存可能缺少此字段。基础和多卡 Compose 均向 vLLM 传递顶层 hf-overrides tie_word_embeddings=true，可通过 MINERU_DOCKER_TIE_WORD_EMBEDDINGS 按模型配置覆盖。vLLM 0.28.0 若未显式绑定输出层，会出现整页输出 !、被截断、解析结果为空；/health 与 /ready 仍可能成功，必须用真实文本 PDF 检查非空内容。此次模型仓库只更新配置，权重未变，不以刷新权重代替覆盖参数或验收。
- Docker 默认基线为 vLLM 0.21.0 配套 Torch/CUDA；可用 `MINERU_DOCKER_BASE_IMAGE` 和 `MINERU_DOCKER_VLLM_VERSION` 为目标环境选择上游允许的版本。vLLM 0.28.0 对 FastAPI 要求 `>=0.133,<0.137`，镜像内的 FastAPI/Starlette 用独立构建参数选择并经 `pip check` 验证，不跟随应用锁文件。模型上下文 8192；应用使用独立 `uv.lock`。升级镜像时重新检查依赖与 PDF，不在应用中补装 vLLM。
- MinerU 4.1.4 要求 DocVortex `>=0.6.11,<0.7`、mineru-vl-utils `>=2.0.8,<3`；应用锁文件和新镜像固定为 0.6.11 / 2.0.8。Linux 基础包带有 WebGPU provider 不等于本服务启用 GPU 小模型，CPU 策略仍须显式验证。两环境升级后检查原生 PDF 词间空格、公式/勾选项、图片资产与渲染子进程清理；当前应用锁文件不含 OpenCV。ONNX 未显式设置线程时读取环境变量，最终回退为 4/1，部署模板仍为 16/1；资产遵循 SDK 保存后的路径，不依赖旧哈希命名。兼容升级保留上游 OpenAI、Redis、Pydantic 等约束，具体来源见依赖指南。vLLM 0.21.0 是模板缺省，不因 `torch` extra 未限制 vLLM 就绕过 MinerU `full` extra 的引擎范围；GPUStack 模板保留旧 4.1.3 及更早后端定义用于回退，不自动切换运行中的 deployment。
- 当前解析权重为稠密 Qwen2-VL 1.2B（14 attention heads、2 KV heads）；三卡 DP=3/TP=1，四卡 DP=4/TP=1，不适用 TP4、EP 或原生 MTP。模型显存参数由私有 `.env` 控制，PM2 模板不覆盖；启动器清除旧 PM2 环境中残留的端口/显存键。单卡/三卡比例缺省 0.10，四卡专属比例缺省 0.45，四卡不会继承通用 0.10；这些只是拓扑缺省，须按目标显卡和共驻留服务独立验收。三卡和四卡默认固定每卡 3 GiB KV 缓存，单卡默认不固定；`MINERU_DOCKER_KV_CACHE_MEMORY_BYTES`（四卡为 `_MODEL4`）可覆盖正整数字节数，显式空值恢复比例定容。固定 KV 时比例仍用于启动空闲显存检查，但不计算 KV 容量。保留每副本 16 序列/8192 上下文；调优需区分独立图片模型，保留 MinerU logits processor、BF16 和共享 GPU 显存预算；架构约束与测量方法见调优指南第 6 节。
- 手动启动压测容器时覆盖镜像继承的 `com.docker.compose.project/service` 标签为独立测试项目，并核对实际容器标签；仅修改名字和端口不足以隔离生产 Compose 的退出联动。共享 GPU 上错开模型启动，最终配置在测试容器退出后验收；显存须在真实推理预热后再次测量，不把刚就绪时的占用当峰值。
- Docker Snap 的开机 CDI 扫描可能早于 UVM 设备创建；基础 Compose 显式映射 `nvidia-uvm` 和 `nvidia-uvm-tools` 设备节点，启动器最多等待约 120 秒。`nvidia-smi` 正常不代表 CUDA 可用，应验证容器内实际张量计算；不要为修复本服务重启共享 Docker 或卸载 GPU 驱动。
- Compose 配置测试的临时 `--env-file` 须位于 Git 忽略的仓库 `output` 下并自动清理；Snap Docker 不可见宿主 pytest 默认 `/tmp`，不能据此误判模板配置失败。
- PM2 API 为 `unstructured-gunicorn`，Gunicorn timeout/graceful-timeout 1900 秒。科研入口另有自己的 HTTP 等待窗口；具体超时以模板/运行环境为准。
- 远程 AI 使用实际部署 `/openapi.json` 与 `/guides/ai-integration.md`，`/llms.txt` 仅为文档索引，不是 MCP。两个文档路由继承业务鉴权；FastAPI 自动 `/openapi.json`、`/docs`、`/redoc` 不自动继承业务 Depends 保护，需私有时由网关额外限制。索引链接保留 root_path 前缀，不链接调优文档。
- `/health` 仅检查 API 存活；`/ready` 并行检查 MinerU VLM 端点的 `/health` 及本机 `MINERU_MODEL_BASE_DIR/MinerU-4_models_onnx` 必需 ONNX/配置小模型文件存在且非空，任一不可用返回 503（不暴露本地路径或凭证），不检查 Redis/独立视觉模型，也不执行实际推理。通过 `/two_stage/queue_status` 及 Celery inspect 检查队列，按 task_id 查询任务状态，启用鉴权时带 Bearer。日志默认 INFO，httpx/httpcore 降到 WARNING，视觉提示词仅在显式 VISION_LOG_PROMPTS=true 时写 DEBUG，默认不输出上下文；Loguru 日志使用 `{}` 占位符，vLLM 重试日志记录尝试序号和异常类型，不附带上游响应正文；不输出密钥或完整 PM2 环境。
- 维护先定位当前服务树和 active/reserved 任务，按具体任务清理。不要在日常说明中使用全局 PM2 删除、Redis flushdb 或无差别清空共享任务目录。

- 统一批量 CLI 将进度日志写入 stderr、汇总 JSON 写入 stdout；需要文件日志时由调用方重定向。只有兼容 two-stage 脚本默认写入 output/logs，接受 TWO_STAGE_LOG_FILE。不要将兼容脚本的日志位置、6 个在途或 800 秒等待写成统一客户端默认值。

## 开发与验证

修改后运行：

```bash
uv run --group dev black .
uv run --group dev ruff check src
uv run --group dev pytest
```

- Black 必须排除任意层级 `.venv` 及根目录 output/input/pdfs/pickle，防止修改依赖备份。Ruff 当前显式使用 E4/E7/E9/F；保持异常处理粒度合理，不扩大吞异常范围。
- `test_guides_router.py` 验证只读 AI 指南与带 root_path 的索引，确保调优资料不被服务提供。视觉代码默认值测试必须隔离本机 `VLLM_VISION_*` 环境覆盖。
- `test_legacy_api_compatibility.py` 冻结六入口上传、鉴权、query/form 冲突取值、旧 Redis 任务及 JSON/null/失败码合同；`test_content_projection.py` 在真实投影路径验证模式差异、源页与阅读顺序。
- 公共解析排序的 Redis 回归通过 `MINERU_RUN_SHARED_PARSE_REDIS=1 uv run --no-sync --group dev pytest tests/test_shared_parse_redis.py -q` 显式运行，测试自动启独立 Redis 和四个 solo worker，以阻塞探针验证三个入口的 urgent 顺序。实际 PDF、模型质量和生产竞争另做验证。
- 常规测试使用外部依赖/调度替身；`test_mineru_tier_routes.py` 验证六入口参数，`test_mineru4_adapter.py` 验证 SDK/资产与诊断参数兼容，`test_mineru_cpu_runtime.py` 在新进程核对四档 CPU 缺省、显式非 CPU 覆盖及提前缓存配置的拒绝，其他测试覆盖阅读顺序、DOCX、视觉和进程生命周期。配置合同测试不加载模型，不能代替真实 CPU provider 与 PDF 验收。
- `src/scripts/benchmark_vision.py` 对私有图片/上下文/正则检查清单进行真实多端点重复测量，保存图像摘要、原始响应、质量检查和 token/耗时；正则通过不等于完整语义正确，仍需人工对图核验。
- Qwen3.8 默认模型切换已完成真实 API/任务和论文图验证，但低清气象图仍有重复/虚构数列，不能宣称全面质量通过；证据与规则误报分析集中见 docs/performance-tuning.md。
- 图片验收须包含低清密集图表；已有真实气象图暴露双端点超时及 stop 结束后的虚构数列，不得以技术 SUCCESS、仅缩短输出或删去错误数字宣称质量通过。失败证据、单图检查点及候选对照保持私有；通用数列拒收规则须有合法表格负例和图像依据，不能盲目上线。
- 持久流水线已完成真实构造 400 页 advanced 纯解析、全部页码/表格/摘要及 CLI 原 ID 续取验收，并与九页含图论文并行完成；这不能替代带图 400 页的质量验收，实测条件与失败边界统一见调优指南。
- `src/scripts/build_pdf_case.py` 构造私有扩页 PDF，保存逐页来源与摘要，禁止覆盖；合成重复页与原生长文档分别记录，不把缓存命中收益外推到新内容。
- 真实模型回归：`MINERU_RUN_INPUT_PDFS=1 uv run --group dev pytest tests/test_mineru_input_pdfs.py -v`。按测试中的固定 PDF_NAMES 清单读取 input，新增文件不自动进入回归；p2 缺省及四档整本，论文和 fese 整本，其余抽样首页/第 11 页/末页。图片资产须实际解码成功且尺寸非零，不能只检查文件存在。没有样本应明确失败，不用替身冒充实测。
- 视觉真实回归：`MINERU_RUN_VISION_PDFS=1 uv run --group dev pytest tests/test_vision_input_pdf.py -v` 从 input 论文第五页真实解析图像，先探测已配置多模态端点，再用独立测试状态验证单请求半开推理及关键数值/单位；需同时具备 MinerU 与图片模型服务，不用替身。
- 多卡部署测试验证 Compose 的 GPU/DP 参数与 PM2 前台生命周期；`MINERU_RUN_DP_PDFS=1 uv run --group dev pytest tests/test_mineru_data_parallel.py -v` 使用 input 的 p2 和九页论文，三卡缺省检查三个 engine，四卡设置 `MINERU_TEST_DP_SIZE=4` 检查四个 engine 的成功推理计数均增加。新启动实例的计数器可能尚未出现，测试以执行后的 rank 集合和增量为准。验收须说明模型拓扑、样本范围和证据位置。
- `src/scripts/benchmark_mineru.py` 通过 `--tier` 显式选择四档，省略仍为 advanced；环境默认档位不覆盖 CLI。workers/concurrency/window 与 ONNX 线程保持可调，记录输入 SHA256、页数、有效运行时配置、每进程预热及图片解码。它对真实 PDF 做已预热 SDK 进程压测，区分 SDK 解析、含校验的服务耗时和排队耗时；不含 Celery/独立视觉阶段。升级对照固定样本、并发和线程，分别记录应用与模型镜像版本，单轮差异不作提速结论。输出目录必须新建，校验整本页号、图片及 p2 关键表格/checkbox；样本与结果保持私有。脚本退出前先关闭各进程已加载的 MinerU runtime，再独立关闭 DocVortex 渲染池；压测使用独立槽目录并记录槽位数，避免嵌套 multiprocessing 等待退出或争用生产容量。
- `src/scripts/two_stage_enqueue.py` 的生产调用须显式 `TWO_STAGE_BASE=http://127.0.0.1:7770`，脚本缺省仍是开发端口 8770，且不传 tier（使用 advanced）。优先级演示 `enqueue_input.py` 会重复提交；不要作为生产批处理入口。
- 400–1000 页批量必须引用 AI 指南第 5.3 节与调优指南第 12 节：整本单文件验收后从 1→2→3 个在途试起，统一 CLI 默认在途 2、等待 21600 秒，兼容脚本为 6/800 秒；两者均不作千页容量承诺。已完成合成 400/1000 页及原生 1016 页的整本 SDK 实测，另完成 400 页普通解析、90 页 two-stage 和 111 页普通图片任务的 HTTP/Celery 验收，包含客户端超时续查；不同业务样本仍需容量验收；新持久 two-stage parse 使用独立子进程与 MINERU_TWO_STAGE_HARD_TIMEOUT_SECONDS（默认回退任务预算 1800 秒），普通及 two-stage late ack 仍须核对实际 visibility timeout 与所有共享 broker 的消费者，不能以延长客户端等待宣称长任务已经可用。调优配置细节只保存在仓库指南，不通过文档服务提供。
- 兼容 two-stage 脚本采用滚动在途窗口（`TWO_STAGE_MAX_IN_FLIGHT`，默认 6），输出目录 `.tasks` 原子保存任务 ID/文件摘要/请求参数，重启续查已有任务。查询故障或本地等待超时不重投；只有服务端确认 FAILURE/REVOKED 才有界重试。提交响应丢失时保留 SUBMITTING 并明确停止，不能假定服务器未接收。单输出目录由文件锁限制一个 CLI 写入进程。脚本认证优先环境/.env，再回退本地 TOML 的 FASTAPI.BEARER_TOKEN，不记录令牌。
- 新批次优先 `uv run python -m src.scripts.batch_parse`，`--mode parse/images/two-stage` 覆盖全部三个异步 API；缺省 advanced、在途 2、等待 21600 秒、尝试 1 次、chunk_type=true、return_txt=false。上传/查询/连接超时独立可配置，HTTPX 流式 multipart；网络阶段超时不是服务端任务期限。普通模式 query 与 two-stage form 自动区分，普通任务 HTTP 500 的 FAILURE/REVOKED 作为终态处理。详见 [统一批量说明](docs/batch-processing.md)。
- 新 CLI 上传/查询线程上限分别为 `--upload-concurrency=2` / `--query-concurrency=4`，在途窗口包含上传中的文件；仅主线程写 journal。上传从经原摘要校验的匿名快照读取，故障收尾仍保存其他已发请求返回的 ID；identity version 1 保持，改变并发预算允许续跑。幂等键由批次、输入相对身份和尝试次数导出，不含凭证；兼容 requests 脚本保留串行网络行为。
- 新 CLI 收到 503 且有合法 task_id/publication=uncertain 时保存该 ID 后停止新增提交；续跑查询原 ID，发布恢复仍由运维显式执行。已有 FAILED 记录续跑时也先查询原 ID，以收取服务端显式 resume 的结果；不将 CLI 续查写成自动执行服务端 resume。
- 新 CLI 优先查询 `/tasks/{id}/status`，仅 SUCCESS 后下载 `/tasks/{id}/result`；仅 status 404 回退旧模式 GET，认证、网络或其他 HTTP 错误不触发兼容回退，EXPIRED 明确停止。下载在客户端按原模式保持普通结果省略 null、two-stage 保留 null，批次 identity version 1 不变。
- 新批量输出 `results/<相对路径及扩展名>.json`，`.batch.json` 记录批次身份，`.tasks` 记录输入/请求/结果摘要和任务 ID；完成后仍校验输入，输入或请求改变、已记录文件被筛除时拒绝混用。结果缺失/损坏只重取原 ID；SUBMITTING 不重投；改变等待预算允许续跑，改变工作流或档位需新目录。旧脚本保留 pickle/旧记录合同，不与新脚本混用输出目录。
- 新 CLI `--resume-only` 只收取已有任务，禁止补交及失败重试，未提交文件计入 deferred；要求已有批次目录。计划停机先停止原客户端再按原命令加此选项收尾，恢复后去掉选项继续提交；它不取消服务端任务，也不绕过 SUBMITTING 核查或输入一致性检查。
- `MINERU_RUN_BATCH_PDFS=1` 启用 `tests/test_batch_input_pdfs.py`，使用 input/p2 和九页论文整本验证三模式、续跑；常规边界由 `test_batch_parse.py` 覆盖。本客户端更新不改变千页长任务服务端验收边界。

- `MINERU_RUN_API_PDFS=1` 启用 `test_live_api_pdfs.py`，真实访问部署 API、普通 Celery、two-stage 和基于 p2 的 Office 转换。它不会替换为路由替身；维护窗口执行并保存 task_id，HTTP 查询超时不重投。

## 功能边界

业务结果通过 HTTP 返回，批量客户端保存本地 JSON；不提供远端对象存储接口或资产上传选项。对象存储合同移除的回归见 test_removed_api_contracts.py，不恢复已删除实现。不提供 GPU 调度状态 HTTP 接口；解析池的待处理计数仅用于内部任务分配。工作区中的共享服务、输入和结果不属于接口清理范围。

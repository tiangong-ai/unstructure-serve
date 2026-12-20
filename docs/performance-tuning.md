---
lastReviewedAt: 2026-12-20
lastReviewedCommit: 11813f93cee9f3e1fd2b1b25d9d576e74293a621
docType: runbook
scope: repo
status: current
authoritative: true
owner: unstructure-serve
language: zh-CN
whenToUse: "When measuring or tuning parser and vision performance or capacity."
whenToUpdate: "When performance controls, measurements or acceptance limits change."
checkPaths:
  - src/services/**
  - src/scripts/benchmark_*.py
  - deploy/**
  - .env.example
---

# MinerU 服务调优指南（仓库开发文档）

[cluster 实验](cluster.md) 分别记录网关窗口、节点 slots 与 normal、Celery 实际在途、每进程模型请求上限及 ONNX 线程。对照同一文件集和同一模型容量，区分网关等候、转发、节点执行和结果取回。共享生产资源时的让行等待须单列，不能将实验额外吞吐与全生产吞吐直接相除。

本文件作为开发运维文档提交 Git，但不通过 FastAPI、llms.txt 或服务文档路由暴露。运行凭证、原始文档和实测输出仍保持私有；不得通过通用静态目录挂载仓库。

应用基线：MinerU 4.2.3、DocVortex 0.6.24、mineru-vl-utils 2.0.9、Python 3.13.15、CPU ONNX 小模型、FastAPI 与 Celery。模型模板仍为 MinerU 4.1.4。模型镜像与部署方式单独记录；原生模板和 GPUStack 托管不共享生命周期。本指南给出资源变化后的测量与选择方法；历史表中的本机值是当时已测起点，不是新机器的通用最优值。

当前小模型策略固定为 onnx/cpu，模板线程为 16/1，不引入按文档或按模型的 CPU/GPU 混合调度。SDK 4.1 即使安装了 WebGPU provider，也须通过显式 CPU 配置与真实会话确认执行位置。先沿用 CPU 预算、VLM 请求窗口和既有文档完整性约束，再测线程及在途文件数；版本升级本身不构成提速结论。HTTP 默认仍为 advanced，档位是调用方的解析选项，不因速度测量而自动切换。

安装与故障恢复见[部署与恢复](mineru_4_upgrade_usage.md)，接口调用见 [AI 接入指南](ai-integration.md)。先按部署文档获得能正确解析的系统，再调性能。

## 1. 先确定要优化的目标

分别记录以下目标，避免把吞吐提升误认为单文件延迟下降：

- **交互延迟**：单文件从提交到完整结果的 P50/P95，以及冷启动与已预热差异。
- **批处理吞吐**：固定混合文件集的总完成时间、成功页/秒、成功文档/分钟、失败率和积压量。
- **质量与成本约束**：关键数字/表格/公式/checkbox/阅读顺序的正确性；每页 CPU 时间、GPU 时间、视觉输入/输出 token、内存峰值和临时磁盘峰值。

先写下可接受的 P95、错误率和质量门槛。例如“在关键字段全部通过的前提下优化整批耗时”，不要事后用更低档位或删掉图片来解释加速。不能直接比较纯解析与额外图片增强的耗时。

## 2. 理解实际流水线

```mermaid
flowchart LR
    A[上传与持久化] --> B[排队]
    B --> C[可选 Office 转换 / CPU 渲染与 MinerU 编排]
    C --> D[Docker MinerU VLM]
    D --> E[整本后处理与图片资产]
    E --> F{是否额外识别图片}
    F -->|否| H[业务块与 TXT]
    F -->|是| G[独立多模态图片服务]
    G --> H
```

一份文件的端到端时间包含上传、Office 转换、排队、解析、图片增强、拼接、存储与轮询观察延迟。阶段内部可并行，不能把多线程 cProfile 的累计时间直接相加当成墙钟时间。

本服务有两套大模型服务：

| 服务 | 配置入口 | 工作内容 | 当前分配方式 |
| --- | --- | --- | --- |
| MinerU VLM | `MINERU_MODEL_VLM_SERVER_URL` | 版面区域解析等 MinerU 推理 | GPUStack 主路由分配到 deployment，各自内部 DP；原生三卡模板则为单容器 DP3 |
| 独立图片描述 | `VLLM_BASE_URLS` / `VLLM_BASE_URL` | 对提取图片补充事实描述 | 数量取决于 VLLM_BASE_URLS；本机共享轮换和每端点并发槽位，临时故障冷却后切换；使用共同模型名 |

图片模型的轮询不是按 GPU 利用率或队列深度加权；MinerU 多 URL 池也没有图片服务同样的故障切换语义。相同 URL 的多个别名不等于新增推理容量。

当两个应用节点共用同一个 GPUStack 主路由时，需合计两台的请求预算。`MINERU_PARSE_SLOTS` 与 `VLLM_VISION_ENDPOINT_SLOTS` 都只是主机范围的锁，不是整个集群的配额。一个 MinerU deployment 的 DP3/DP4 表示三/四个独立模型副本；API worker、Celery worker 和 GPU 副本是三层不同的并发。

DP 主要增加可同时处理的请求数。一个长文档如果产生很多独立区域请求，也可能因多个副本同时工作而提速，但单次自回归生成不会自动被三卡分成三段。不要先把 PDF 拆成单页任务以追求均分：整本后处理、跨页连续性和源页号是必须保留的合同。

## 3. 建立资源账本

每次变更记录 Git commit、`uv.lock`、容器镜像及实际 digest、模型/量化版本、有效配置、CPU/GPU 拓扑和测试文件摘要。不要把 `.env`、密钥、真实模型服务地址、文档内容或完整 PM2 环境写入公共报告。

本机只读盘点命令：

```bash
lscpu
free -h
nvidia-smi --query-gpu=index,name,memory.total,memory.used,utilization.gpu --format=csv
df -h .
pm2 status
docker compose --env-file .env -p mineru-vlm-parallel -f deploy/mineru-vllm/compose.mineru.yaml -f deploy/mineru-vllm/compose.mineru.parallel.yaml ps
```

还需检查任务临时目录所在文件系统的容量，并记录容器或 cgroup 的 CPU/内存配额、NUMA、GPU 间互联、共享 GPU 上其他服务的峰值、Redis/磁盘/网络延迟。宿主机总核数和总内存不一定是本服务可用资源。

以下仅用于规划实验，不是硬性计算公式：

- CPU 压力约随“活跃解析进程 × 每个模型会话的 intra 线程”增长；每进程还可能有多个会话、PDF 渲染池和网络线程。
- RAM 峰值约为常驻模型/服务，加上各活跃文档的渲染、布局、图片、上传及输出缓存；不能只按 PDF 文件体积估算解码图片内存。
- 每 GPU 显存需求包括权重、KV cache、视觉 encoder、中间激活及运行时保留。`gpu-memory-utilization` 是预算，不是 OS 级隔离，也不保证别的进程随后申请显存时仍有余量。
- 稳态平均在途数可用 Little 定律 `L ≈ λ × W` 帮助理解；不要用平均值替代 P95 或忽略突发、失败重试和文件长尾。

本机基线：3 个 parse solo worker、ONNX intra/inter=16/1、每 parser VLM 并发 8、处理窗口 64 页；Docker DP/TP=3/1、每 GPU 显存比例 0.10、max-model-len=8192、max-num-seqs=16；two-stage vision threads=32；同步图片每请求窗口 3；统一批量客户端在途 2；API、普通与 two-stage 共享实际解析上限 3。基础 Compose 的单卡替代与三卡模板不能同时管理同一 project。

## 4. 用同一套样本建立基准

### 4.1 样本与正确性门槛

测试中的固定样本清单包含：p2 短表格/checkbox、九页论文的公式与图、46 页 fese、长文档首页、第 11 页和末页、扫描件；目录新增文件需显式加入回归，见[验证指南](validation.md)。Office 业务另加 DOCX/PPT/XLS 转换样本。性能主集合按实际业务的页数、分辨率和图片比例加权，不要仅测 p2。

检查页数与源页号、非空内容、图片文件存在、表格/公式/数字/正负号/单位、checkbox、阅读顺序、图片与文字不重复错位。改变视觉模型或提示词时，用固定原图和固定上下文检查输出；保留原图，不以更小图片的结果冒充同条件对比。

在仓库根目录执行：

```bash
uv run --group dev pytest
MINERU_RUN_INPUT_PDFS=1 uv run --group dev pytest tests/test_mineru_input_pdfs.py -v
MINERU_RUN_DP_PDFS=1 uv run --group dev pytest tests/test_mineru_data_parallel.py -v
MINERU_RUN_VISION_PDFS=1 uv run --group dev pytest tests/test_vision_input_pdf.py -v
```

后两项分别要求三卡 MinerU 服务、可用的独立图片模型。三卡测试断言恰好三个 engine；拓扑变成一/二/四卡时，先按预期副本数维护测试，不能把原测试跳过解释为新拓扑已验证。完整 PDF 回归耗时较长；只运行筛选子集时须记录覆盖范围。

### 4.2 SDK 解析基准

输出目录必须未存在。以下示例对三种文件循环提交六份，每个进程先预热，测量完整解析与资产保存；不含 HTTP、Celery、独立图片描述。

```bash
MINERU_INTRA_OP_NUM_THREADS=16 MINERU_INTER_OP_NUM_THREADS=1 \
uv run python -m src.scripts.benchmark_mineru \
  --tier advanced --workers 3 --concurrency 8 --window 64 --jobs 6 \
  --files input/p2.pdf \
    input/wu-et-al-2025-carbon-footprint-of-battery-grade-lithium-chemicals-in-china.pdf \
    input/fese.pdf \
  --output output/tuning/baseline-run-01
```

`--tier` 接受四档，省略时仍为 advanced；比较档位必须显式传值，`MINERU_DEFAULT_TIER` 不覆盖该参数。workers、concurrency、window 和 ONNX 线程均可单独调整，每轮只改变待检验项。

读取 `report.json` 中的批次耗时、pages_per_second、service P50/P95 和 completion P95。每个 job 保存源文件 SHA256/字节数/页数、实际 tier、运行时包版本、CPU ONNX 与 VLM 有效配置，并完整解码引用图片；`warmup_jobs` 单独保存各进程预热记录。`parse_seconds` 为 SDK 适配层完整解析与保存耗时；`service_seconds` 还包含完整性/图片/输入摘要校验，不含 worker 队列等待；`completion_seconds` 含等待。初始化预热不计入批次耗时，但服务端缓存可能被相同输入预热。进程退出前先关闭已加载 SDK runtime，再关闭 DocVortex 渲染池。

基准不记录凭证或模型端点；另在私有实验记录中保存所用镜像 ID、实际模型修订、GPU 拓扑和负载。单靠客户端包版本不能证明模型服务版本。解析槽位仍生效，隔离压测必须配置独立 `MINERU_PARSE_SLOT_DIR`，并显式核对 `MINERU_PARSE_SLOTS`，避免压测与生产争用容量。

### 4.3 端到端与容量基准

再通过真实 API 测试纯解析、图片增强；批量可使用统一客户端的三种模式，见 AI 指南。脚本的提交窗口不是压测报告器，需要另记提交、开始/阶段完成、最终成功时间及错误数量。

对每组配置先预热，重复至少三轮，交错基线与候选顺序，分别报告中位数和范围；正式 P95 需要足够任务样本，六份文件的 P95 不能代表生产尾延迟。排队期间保持输入速率可控，观察队列能否回落。每轮保存输出到新的私有目录，确认无重试任务混入计时。

## 5. CPU 和内存变化时

| 现象 | 优先测量 | 调整顺序 |
| --- | --- | --- |
| CPU 满、GPU 等待 | ONNX/渲染时间、线程数、上下文切换 | 先扫 intra，再扫解析进程数；避免二者同时翻倍 |
| 核数增多但更慢 | 多会话线程竞争、NUMA、内存带宽 | intra 试 4/8/16，inter 先 1；必要时测绑定 CPU/NUMA |
| RAM 紧张或开始 swap | 单长文件峰值、同时活跃文件数、渲染窗口 | 降解析进程数或 window 64→32→16，再降客户端在途 |
| RAM 充足、GPU 不饱和 | CPU/网络是否真正有余量 | 小步增加 parser 或请求并发，测吞吐与 P95 |
| 上传后还没入队就慢 | 上传缓存、文件摘要、磁盘与 broker | 异步 Office 转换在 worker 内；先定位实际提交耗时，再调网络和磁盘预算 |

`MINERU_INTRA_OP_NUM_THREADS` / `MINERU_INTER_OP_NUM_THREADS` 由 ONNX 会话使用，不是全进程线程限额。默认自动线程池在高核机器上未必最优。本机已经测过低线程和高并发方案，16/1 仅是当前混合样本的选择。

`MINERU_PROCESSING_WINDOW_SIZE` 控制内部处理窗口，不是页数上限，也不把结果拆成多个独立文档。缩小窗口可能减少峰值内存但增加调度成本；调后检查整本末页和跨页顺序。

普通/sync scheduler 的 `GPU_IDS` 是应用进程内的历史调度槽位，并会设置子进程可见设备；它不改变 Docker 绑定的卡或 DP。多个 Gunicorn 进程各有 scheduler，增加 API worker 或池会增加派发进程与基础内存；实际解析仍受共享 MINERU_PARSE_SLOTS 限制，不会增加 Docker 模型副本。

## 6. GPU 数量、显存和模型变化时

### 6.1 先选拓扑，再调容量

- 模型能单卡容纳，目标是并发吞吐：优先比较独立副本/DP；96 GiB 三卡部署为 DP=3、TP=1；32 GiB 四卡模板为 DP=4、TP=1。
- 模型单卡放不下：评估 TP 或兼容的量化，同时考虑通信开销、互联和质量。TP 可以改变单请求延迟，但不保证加速。
- 卡数足够且模型需多卡：可评估 DP×TP 组合，每副本使用 TP 张卡；不要把这个规划公式当成本项目所有模型都已验证支持。
- GPU 型号/显存不一致：优先隔离服务并单独测容量，不直接套用相同显存比例或同步 TP。当前客户端没有按异构端点容量加权的调度。

DP/TP 原理参考 [vLLM 官方部署说明](https://docs.vllm.ai/en/v0.21.0/serving/data_parallel_deployment/)；升级时需核对目标版本支持的参数。

### 6.2 本仓库具体修改位置

三卡模板 `deploy/mineru-vllm/compose.mineru.parallel.yaml` 与四卡模板 `deploy/mineru-vllm/compose.mineru.parallel4.yaml` 的 `device_ids`、`--data-parallel-size` 和 `--tensor-parallel-size` 是显式值。卡数变化须一起修改，并核对每机显存预算、parse worker 数、`MINERU_PARSE_SLOTS`、测试与文档；2 卡或 5 卡需新增对应覆盖模板，不存在只改 `GPU_IDS` 就自动扩卡的能力。基础 `deploy/mineru-vllm/compose.mineru.yaml` 的 `MINERU_DOCKER_GPU_ID` 只用于单卡拓扑。

显存配置在本机私有 `.env` 中设置；PM2 模板不设内存键，模型启动器清除旧 PM2 环境残留后以 `.env` 为准。单卡/三卡的 `MINERU_DOCKER_GPU_MEMORY` 缺省 0.10 是已有 96 GiB 共享 GPU 实测起点；四卡独立的 `MINERU_DOCKER_GPU_MEMORY_MODEL4` 缺省 0.45，不继承通用 0.10。这些均非跨机器建议。三卡和四卡模板默认以每卡 3 GiB 固定 KV，单卡不固定；可用 `MINERU_DOCKER_KV_CACHE_MEMORY_BYTES` 或四卡 `_MODEL4` 键覆盖正整数字节数，显式空值恢复比例定容。固定 KV 时比例不用于 KV 定容，但 vLLM 仍按该比例检查启动时的空闲显存，所以共卡时须分别核对两者。KV 大小以外的权重、激活和运行时仍占显存。max-model-len=8192、max-num-seqs=16 在 Compose command 中固定；修改镜像、模型、长度或序列数要重新测峰值和启动所需显存。扩大最大上下文不是免费提速，并发序列数也不是每秒吞吐。

MinerU VLM 依赖匹配的解析模型和输出协议，不能把它直接替换成任意聊天模型。独立图片描述模型才通过 `VISION_MODEL` 等选择通用多模态模型。模型镜像升级仍在 Docker 内完成，不给应用 `.venv` 安装 vLLM。

扩卡验收必须做实际推理、检查文本 PDF 的非空解析结果和页码，并验证每个预期 engine 的成功请求计数增长；只看 GPU 显存占用或 `/health` 不够。重启后检查 UVM 映射和容器内 CUDA 运算，避免 `nvidia-smi` 正常但推理失败。

### 6.3 当前 MinerU 模型的适用边界

本机核验为三张 RTX PRO 6000 Blackwell Max-Q（每张约 96 GiB）、96 核/192 线程 CPU 和约 1 TiB RAM。GPU 互联为 NODE/PHB，未发现 NVLink；另一个独立服务每卡占约 57 GiB，调参必须按实际剩余显存规划，不能按整卡显存预算。

MinerU 解析模型为 `MinerU2.5-Pro-2605-1.2B`，本地权重配置是稠密 `Qwen2VLForConditionalGeneration`，24 层、14 个 attention heads、2 个 KV heads、BF16。它与独立图片描述端点的 Qwen3.8 模型不是同一个服务。

| 方案 | 对当前解析模型的判断 |
| --- | --- |
| DP=3 / TP=1 | 保留三个完整副本；多个页面/图块请求可并发，单个自回归请求不因此缩短到三分之一 |
| TP=4 | 本机只有三卡，且 14 个 attention heads 不能被 4 整除；增加第四卡也不能直接使用此配置 |
| TP=3 / TP=2 | TP=3 同样不满足整除；TP=2 满足头数条件，但需实测通信成本与单请求延迟，也减少可用独立副本数 |
| EP | 稠密模型没有专家；vLLM 会拒绝启用 EP，不是把 GPU 数写成 4 即可 |
| 原生 MTP | 权重没有 MTP 层，vLLM 的 Qwen2-VL 实现也不是 MTP 模型；不能用一个开关补出预测头 |
| n-gram / draft 推测解码 | 与原生 MTP 不同；还须验证 MinerU 的重复抑制 logits processor 在推测路径中正确生效，不能只看 token/s |
| FP8/NVFP4 | 本模型 BF16 权重约 2.16 GiB，当前不受权重容量限制；没有匹配校准/质量对照时不改精度 |

当前引擎启动日志已确认 prefix caching、chunked prefill、异步调度及 decoder CUDA graph 启用；重复添加这些开关不构成新的优化。视觉 encoder 的 compile/CUDA graph 需单独检查模型实现，不能把 decoder 的支持等同于 encoder 支持。`max-num-seqs`、批次 token 预算和显存预算只有在排队、KV cache 或 GPU 利用率证明确有瓶颈时再扫描；不要同时改变模型、并行方式和预算后归因。

独立压测容器还须隔离 Compose 项目标签。经 Compose 构建的镜像可能带有 `com.docker.compose.project/service` 标签；`docker run --name` 和换端口不会清除这些标签。使用该镜像手动启动测试时显式覆盖 `--label com.docker.compose.project=mineru-benchmark --label com.docker.compose.service=benchmark`，启动后核对标签。否则测试容器退出可能触发生产 `--abort-on-container-exit`；不要为绕开此问题移除生产的前台生命周期管理。共享 GPU 上也应错开不同模型的启动/显存探测，最终验收在测试容器退出后进行。

上述并行/预测边界依据本地模型配置、实际 vLLM 0.21.0 实现及 [EP 文档](https://docs.vllm.ai/en/v0.21.0/serving/expert_parallel_deployment/)和[推测解码文档](https://docs.vllm.ai/en/v0.21.0/features/speculative_decoding/)。硬件、模型或引擎变化后重新核验，不外推到独立图片模型。

推测解码存在已复现的正确性限制：使用镜像中真实 `MinerULogitsProcessor` 构造重复 token 的最小输入，普通 `apply()` 将该 token 设为负无穷，`RejectionSampler.apply_logits_processors()` 的 draft 验证路径却未执行此自定义处理器。该路径只为 `MinTokensLogitsProcessor` 做了特殊处理；bonus token 路径执行自定义处理器并不能补足 draft 验证。因此当前不启用 n-gram/draft 推测解码，也不移除 MinerU 的重复抑制来换取速度。上游改变后须重跑这一契约与真实 PDF，再测吞吐。

### 6.4 TP 对照与升级性能边界

私有 `output/mineru403-audit` 保存升级前后锁文件、硬件与模型配置、真实 PDF 结果、原始模型请求及响应。`replay-manifest.json` 固定从实际 PDF SDK 调用中选取的 12 个请求，覆盖页面布局、长表格和短 OCR；`replay_backend.py` 先逐一预热，再按轮换顺序测三轮。测试使用 MinerU 4.0.3 / vLLM 0.21.0 / BF16、8192 上下文、16 并发序列、每卡显存比例 0.10；TP1 使用 GPU 1，TP2 使用通过 PHB 互联的 GPU 1/2。

| 单副本配置 | 12 请求串行完成中位数（范围） | 同组请求并发 8 完成中位数（范围） |
| --- | --- | --- |
| TP1 | 8.700 秒（8.692–8.705） | 2.039 秒（2.038–2.053） |
| TP2 | 8.623 秒（8.606–8.894） | 2.044 秒（2.027–2.146） |
| TP1 返回复测 | 8.708 秒（8.707–8.864） | 2.042 秒（2.038–2.136） |

TP2 使用两卡，串行改善不到 1%，并发样本没有改善，未形成值得减少独立副本数的证据，生产保留 DP3/TP1。并发 8 的收益是多个请求重叠执行，不代表单页或单请求快四倍。以上请求已预热并可能命中 prefix/多模态缓存，不代表全新文档吞吐；部分布局/文本响应在配置间存在差异，`stop` 结束及耗时结果不能作为语义等价证明。短测试没有测生产 P95。

应用与模型镜像的 MinerU 4.0.3 / 4.0.5 对照均使用三卡 DP3/TP1、vLLM 0.21.0、每卡显存比例 0.10，以及 `benchmark_mineru` 的三进程、VLM 并发 8、窗口 64、ONNX 16/1。预热后解析 p2、九页论文、46 页报告各两份（114 页），完成时间分别为 71.40 / 71.88 秒，整本页码、资产和 p2 关键表格校验通过。单轮差异约 0.7%，只能作为未见明显性能退化的检查，不能作为提速或长期吞吐承诺，也不包含 Celery 和独立图片识别。完整条件与结果保存在私有 `output/mineru405-upgrade/benchmark-before` 和 `benchmark-after`。

### 6.5 共享显存预算

历史三卡比例定容配置将 `MINERU_DOCKER_GPU_MEMORY` 从 0.15 调整到 0.10，仍使用 BF16、DP3/TP1、16 序列、8192 上下文，不改变解析质量档位或图片分辨率。该测量早于三卡模板默认固定 3 GiB KV，不表示新模板仍按比例分配缓存。

同一 4.0.3/0.21.0 镜像的三卡候选，每副本启动日志报告约 505,000 token 的 KV cache 容量，高于 `16 × 8192 = 131072` 的完整序列预算。NVML 对各容器 GPU 进程的快照总占用约为 41.48 GiB（0.15）与 28.08 GiB（0.10 候选刚就绪）；最终 0.10 生产配置完成真实 API/图片验收后为 29.90 GiB，见私有 `memory-final.json`。这些是相应阶段的实占，不是峰值或容器硬性内存上限。不同并发、图捕获、缓存和同卡进程启动顺序会改变该值，必须在实际推理预热后再次测量。

0.10 候选按上一节相同的 114 页混合输入重复三轮，批次耗时 72.61、72.39、71.05 秒，整本页码、资产和关键表格均通过。与约 71–72 秒的原预算测量接近，本轮采用较小预算以节省显存，不宣称增加吞吐；该短样本也不能替代千页含图文档的质量与容量验收。原始证据为私有 `dp3-memory10-*/report.json`、`memory-candidate-ready.json` 及容器日志。

另一台四张 RTX 5000 Ada（每卡 32760 MiB）的试运行使用 `tiangong/mineru-vlm:4.0.7-vllm0.28.0`、DP4/TP1、每卡固定 KV `3221225472` 字节（3 GiB）、8192 上下文和 16 序列。重启后空载 `nvidia-smi` 约为每卡 6503–6522 MiB；一个私有 8 页 PDF 的 advanced 解析返回 85 个内容项，四个 rank 的成功请求计数都增加，耗时约 20.21 秒。该次未与 Embed 同卡运行，也未测请求期间每卡显存峰值；3 GiB 是此机器的试运行值，不能作为其他显卡容量或共驻留配置的默认值。

随后在同一四卡机器上与 vLLM 0.25.0 的四副本 Nemotron-3-Embed-8B-BF16（BF16、4096 token 上限、启动空闲检查比例 0.62）共同运行。8 页 advanced PDF 再次完成，返回 85 项、耗时 19.69 秒，四个 MinerU rank 均有成功计数增长；同期 32 次向量请求全部完成，四个 Embed rank 均有成功计数增长。每 0.25 秒采样的单卡最高已用显存为 22713 MiB、最低空闲 9510 MiB，未见 OOM。之后把 8 次约 3401 token 的向量请求与另一轮 8 页 PDF 同时运行：PDF 返回 85 项、耗时 19.28 秒，MinerU 与 Embed 各四个 rank 均处理请求；每 0.2 秒的 80 次显存采样中单卡最高已用 23129 MiB、最低空闲 9094 MiB，全部请求成功。两组模型共存时，再把固定 KV 模式下的启动空闲检查比例显式设为本机私有值 0.24，MinerU 重启成功并在日志中确认每卡 3 GiB KV、每个 rank 有 262144 token KV 容量；重启后 8 页 PDF 返回 85 项、四个 rank 均成功，Embed 的向量验收亦通过。当前 `max-num-seqs=16` 与 `max-model-len=8192` 的乘积为 131072 token，不能据此简单推断多模态请求的实际峰值，却说明当前固定 KV 容量并非只有 8192 token。证据保存在私有 `output/validation/`。这些是样本期间的观测值，不代表持续高并发峰值或其他机器的容量。

重新调节时先读取每个 engine 的实际 KV token 容量，再观察等待队列、抢占、显存峰值和输出质量。换成更多 KV heads、更长上下文、更多序列或不同精度后重新核算；0.10 对较小显存 GPU 可能根本无法启动，不能当作通用参数。显存比例不是吞吐旋钮，也不是进程实际显存的严格上限。

## 7. 队列和文件并发

先固定模型配置，再扫解析 worker 数，例如 1→2→3；每个都使用独立节点名、solo/1、prefetch=1，保留 urgent/normal 队列顺序。随后扫每 parser 的 `MINERU_MODEL_VLM_MAX_CONCURRENCY`，例如 4→8→16。三进程×8 表示多个独立客户端可能同时产生请求，不等于服务器固定只有 24 个序列，也不包含别的 API 或客户端流量。

当前两个 Celery app 的消费队列不同：普通 worker 消费 `queue_urgent,queue_normal`；two-stage 使用各自 parse/vision/dispatch/merge 队列。API 和 worker 的队列环境必须一致。不要把“有 Celery worker 在线”当成某个入口一定有人消费；也不要让普通 worker 无意抢占 two-stage 的共享 default 队列任务。

长任务的预取会影响公平性，相关行为参考 [Celery 优化文档](https://docs.celeryq.dev/en/stable/userguide/optimizing.html)。parse 使用 solo 是为了允许 SDK 再创建渲染子进程，不随意换成 daemonic prefork。

统一客户端的 --max-in-flight 默认 2，先从 1、2、3 个在途文件逐步测量；图多、文件大或视觉阶段慢时减少积压。兼容 two-stage 脚本的 TWO_STAGE_MAX_IN_FLIGHT 默认 6，不用于推定统一客户端或服务器容量。客户端窗口不是全局准入控制，一次上传更多文件可能只增加磁盘与等待。

## 8. 独立多模态图片服务调优

### 8.1 数量与并发

`VISION_BATCH_SIZE` 只控制同步/普通图片任务每文档的滚动窗口，当前代码/模板 3；two-stage 用 vision worker 的 `-P threads -c 32`。这些并发会与其他请求/worker 叠加。增加端点数前先确认是不同推理容量，而非同一后端的两个地址。

用固定六图或更大的业务图集，测试并发 1/3/6/12 等，每组记录成功率、每图及整批延迟、排队、429/超时、输出 token、图片模型 GPU 利用率和质量。不同端点单独测，再测组合；当前 vLLM 调度在本机共享端点轮换和并发槽位，`VLLM_VISION_ENDPOINT_SLOTS` 缺省每端点 16；所有调用方共用 `VLLM_VISION_SLOT_DIR`，缺省系统临时目录内 tiangong_vision_slots。临时连接/超时/408/429/5xx 及空/截断响应冷却 30 秒后进入单请求半开恢复，完整非空响应成功才恢复并发，400 等请求错误直接失败。等待槽位上限 180 秒；这些控制不跨主机，不按动态性能加权，也不保证文档级公平。改变槽数须排空调用方后统一切换共享目录，不能删除在用锁。

### 8.2 主动健康探测与恢复

`vision-health-monitor` 由 PM2 托管，app 组自动包含，也可单独管理 vision-health 组。它与 API/worker 使用相同私有配置及 `VLLM_VISION_SLOT_DIR`，同目录只有一个文件锁持有者执行探测；误启动的其他实例等待接管，进程退出自动释放。正常退出会取消在途探测。模型地址或凭证变更须共同重载探测进程与调用方。

| 参数 | 缺省 | 含义 |
| --- | ---: | --- |
| `VLLM_VISION_HEALTH_INTERVAL_SECONDS` | 10 秒 | 每轮起点间隔；一轮超时较长时不重叠启动 |
| `VLLM_VISION_HEALTH_TIMEOUT_SECONDS` | 2 秒 | 每端点健康与模型列表两次 GET 的总期限 |
| `VLLM_VISION_HEALTH_TTL_SECONDS` | 30 秒 | 状态有效期，须大于探测间隔；API/worker/探测进程保持一致 |
| `VLLM_VISION_COOLDOWN_SECONDS` | 30 秒 | 故障后等待一次半开推理的冷却时间 |

每轮最多并发探测 8 个端点，不执行图片生成。以配置的 `/v1` 为例，检查同前缀 `/health` 和 `/v1/models`，使用相同 Bearer 鉴权，不跟随重定向；仅健康接口 404/405 时回退模型列表。认证错误、5xx、超时或无有效模型列表均视为不可用。请求只选择模型列表包含目标模型的可用端点；全部端点被新鲜状态排除时直接失败，保留任务检查点。多个端点仍使用共同模型名，不做模型名称翻译或质量分级。

健康失败开启熔断，健康成功只允许冷却结束后试探；只有完整非空的真实推理响应成功才恢复并发。模型列表变化也需半开验证。恢复期间其他请求继续选择健康端点，无替代端点则等待共享准入预算；失败重新冷却。较旧请求成功不能清除新故障，进程死亡释放半开锁。探测进程停机后记录会过期，随后依赖业务请求作单请求恢复，不会因旧离线记录永久屏蔽端点；这段时间仍可能先遭遇一次连接/推理超时。

本地查看 `uv run python -m src.services.vision_health --status`，输出端点摘要、记录时间、fresh/healthy 和 circuit；recovery 表示需半开验证，不承诺已有请求在执行。`--once` 执行一轮探测并输出状态，仅在没有同目录常驻探测进程时使用。状态不经服务接口公开，不输出端点地址、凭证或模型名。健康成功不能保证实际推理或内容准确，真实图片回归仍必需。

### 8.3 质量与成本

默认请求 `enable_thinking=false`。当前 Qwen3.8 Flash Next 模板沿用此前图表/流程图对照的采样值： temperature/top_p/top_k/presence_penalty=0.2/0.8/20/0；通用代码默认仍为 1/1/40/2，`min_p=0`、`repetition_penalty=1`。这是特定模型配置，不应盲目复制给其他模型；更换模型时核对是否接受 `chat_template_kwargs`、top_k 等扩展参数。

独立模型选择涉及 `VISION_MODEL`、`VISION_MODELS_VLLM`、`VISION_DEFAULT_MODEL_VLLM` 及 endpoint 的实际 served model name。同步/普通任务对未知值可能兜底，而 two-stage 在路由层校验枚举；更新后同时重载 API 与相关 worker，并重新读取 OpenAPI，不以 200 状态推断一定用了指定模型。

保持原图质量，先减少重复输出，再讨论图像分辨率或量化。默认 OpenAI-compatible 请求把提取规则放在 system，把文档上下文作为 user 数据；自定义 prompt 继续优先。图表仅提取印出的数字和标签，不根据柱高或坐标估值，流程图保留全部中间节点。增强时以独立模型输出替换 SDK 生成的图示正文，保留原图标题和脚注；未做增强的内容维持原解析结果。清理正则只处理固定前缀，不能修复模型幻觉。普通图片即使收到 HTTP 200，只剩 thinking/位置标记等包装内容仍视为无可用事实，并在同一次 vLLM 调用中有限切换端点；最终仅无内容时在该图 text 写入 `[图片内容无法识别]`，不按小图尺寸直接跳过或用原文充作视觉结果。空响应在端点层判失败，备选耗尽后的截断及连接等故障仍使任务失败；不能设置一个很小的输出上限然后默默丢掉后半张图。严格 OCR 场景保留逐字内容，不能套用普通图片清理预检或“省略重复内容”策略。

大模型/小模型、量化、thinking、上下文窗口和 prompt 应分开实验。若要按图片复杂度选择不同模型、自动复核或使用不同 endpoint 各自的 model name，当前统一模型轮询池不能直接表达，需要新增明确路由及质量评估。

## 9. Python、存储和网络

用 cProfile/采样剖析区分序列化、拼接、图片 base64、磁盘与模型等待。当前文本拼接使用列表 join、共享 surrogate 清理，不重复 UTF-8 编解码；保持阅读顺序和标题换行合同。不要未经剖析把所有后处理移到更多线程，Python 线程不保证 CPU 字符串处理更快。

隔离解析任务在发布完整结果后，先显式关闭已加载的 MinerU VLM runtime，再关闭 DocVortex 渲染池；同步、普通任务与持久 parse 共用这一收尾边界。MinerU 4.1.2 的异步客户端若只依赖普通 atexit，可能在 Python 线程池关闭后报 `cannot schedule new futures after shutdown`；4.1.3 改善了上游空闲 runtime 的退出清理，本服务仍保留主动收尾与 watchdog 兜底。业务 SUCCESS 本身不能证明退出清理正常，也不能据升级版本推断端到端更快。不要通过更短的 watchdog、提前返回或降低日志门槛隐藏退出问题。临时目录、图片和跨 worker 共享路径必须继续正确收尾。

持久异步任务的全文、图片清单和最终结果落在 `MINERU_JOB_STORE_DIR`，Redis 只传阶段引用。结果文件通过原子完成标记提交，Redis 结果过期后仍可查询已保留的任务。旧任务仍依赖 Redis 结果；两类都应及时下载并长期归档。两个 app 共同使用 `CELERY_RESULT_EXPIRES`，代码及模板缺省 86400 秒；修改后共同重载 API/worker，检查各自有效值。远端视觉上传的图片体积和网络往返也会限制吞吐。

## 10. 变更与回滚步骤

1. 保存上一版有效配置、镜像和测量报告到私有目录，记录部署 commit。配置优先级是进程环境 > `.env` > TOML；PM2 env 不会被 `.env` 自动覆盖。
2. 查 active/reserved 与各队列，等待相关任务完成。只操作本项目指定进程或 Compose project，保留缓存卷，不重启共享 Docker/驱动。
3. 每次只改一类参数，先低并发质量回归，再混合压测，再端到端验证；长尾与内存失败也计入结果。
4. 按变更重载对应 API/worker 或重建模型容器。模型拓扑变化使用该 project 唯一的 PM2/Compose 管理入口，不能再启动另一套重叠容器。
5. 检查 `/health`、`/ready`、队列、实际任务和所有 engine。`/ready` 仅探测 MinerU 端点健康，不覆盖 Redis、独立视觉模型或真实 CUDA 推理。
6. 质量不达标、OOM、错误率或尾延迟恶化时回滚候选配置，复测；稳定后 `pm2 save` 并更新部署说明和 AGENTS.md。

只读队列检查：

```bash
uv run celery -A src.services.two_stage_pipeline inspect active --timeout=5
uv run celery -A src.services.two_stage_pipeline inspect reserved --timeout=5
uv run celery -A src.services.two_stage_pipeline inspect active_queues --timeout=5
```

这些输出可能含任务路径/参数，仅作私有诊断。不要发布完整 PM2 环境、Redis 内容或业务任务日志。

## 11. 测量记录与决策

优先定位固定开销和真正瓶颈，分别记录解析、图片模型和输出处理的耗时。毫秒级拼接收益不能代替整份文档收益；图片输出 token 减少也不意味着端到端耗时同比减少。每轮使用以下记录表：

| 项目 | 每轮必填 |
| --- | --- |
| 版本与资源 | commit、镜像 digest、模型、CPU/内存配额、GPU/显存及共享负载 |
| 有效参数 | parse 数、ONNX 线程、VLM 并发、window、DP/TP、视觉端点/并发/采样 |
| 工作负载 | 文件摘要、页数/图片数、tier、接口、冷/热、到达模式 |
| 性能 | 成功吞吐、端到端 P50/P95、各阶段时间、错误/重试、资源峰值 |
| 质量与结论 | 检查项、失败样本、重复轮数、是否采用、回滚配置 |

找到在质量和尾延迟约束下的稳定拐点后停止加并发；资源有空闲本身不是必须提高占用率的理由。

## 12. 400–1000 页整本批量的专项准入

接口选择与投递步骤见 [AI 指南第 5.3 节](ai-integration.md#53-多份-4001000-页-pdf-的投递流程)。已有整本 SDK 测量见第 14 节；它与短文件吞吐测试均不能替代实际入口的端到端容量验收。先单份代表性整本，再 2/3 份，覆盖扫描/图表密集样本，检查末页有效内容、各阶段耗时、RAM、磁盘、结果体积和错误/重投。

当前代码的长任务约束：

| 层次 | 当前行为 | 千页验收要求 |
| --- | --- | --- |
| 提交 HTTP | 新 CLI 流式 multipart，upload-timeout 缺省 600 秒可调；旧脚本 POST 仍 120 秒；六个路由按 1 MiB 分块落盘 | 依据文件体积/带宽设置客户端和网关预算，并测同时上传 RAM 峰值 |
| 客户端轮询 | 新 CLI 等待预算 21600 秒、GET 60 秒均可调；旧脚本仍 800/30 秒 | 覆盖排队+完整流水线；超时续查原 ID，不能重投 |
| 普通异步解析 | 持久 parse 阶段在独立子进程执行，缺省 1800 秒；普通/图片环境可覆盖 | 该期限覆盖转换、等待解析槽、解析及 IPC，不是所有图片请求的整任务期限 |
| two-stage parse | 通过独立子进程执行；MINERU_TWO_STAGE_HARD_TIMEOUT_SECONDS 缺省回退任务预算 1800 秒 | 进程提前退出或超时明确失败，仍需保证单份整本可在实际预算内完成 |
| Redis 未确认消息 | 公共解析及下游使用 late ack，持久任务用阶段锁/代次与检查点防重复执行；确认期限代码 3600 秒、模板 21600 秒 | 确认期限覆盖最长单条任务的领取、转换、槽位等待、解析、检查点提交与交接；恢复优先复用已完成阶段 |
| 中间/最终结果 | Redis chord 引用保留一天；全文和完成标记在持久目录，按运维保留策略清理 | Redis TTL 覆盖单波最慢图片及回调；磁盘容量覆盖所有保留资产，成功后及时收取 |
| 停机 | parse PM2 等待窗口 1900 秒 | 长任务超此时间时不要在活跃中重启；扩大预算须与恢复机制一起评估 |

Redis visibility timeout 到期可使未确认任务被重新投递；扩大它也会延迟故障后的恢复。Celery 要求相关 broker/backend/app 设置一致，共享 broker 的应用存在较短设置时还会影响效果，见 [Celery Redis 官方说明](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html#visibility-timeout)。本项目通过共享配置模块把 `CELERY_VISIBILITY_TIMEOUT` 同时接到这三处，三个 app 均适用。修改后共同重载所有消费者；同 broker 的外部应用也须核对。它不等于任务执行期限或 exactly-once；公共解析及下游均使用 late ack；持久任务支持显式恢复和阶段复用，仍需验证消息丢失、重复和存储故障。

容量验收中应同时检查同一 task_id 的执行事件/日志，避免两个 worker 重复处理同一工作区；客户端没有重复 POST 不代表 broker 不会重投。two-stage 默认每波最多 32 张缺失图片，完成后再派发下一波；全文不再附在每张图片的 chord 回调中。API 仍没有按调用者、页数或总字节的全局准入预算，客户端在途 2 是起始实验，不是内存安全保证。持久资产会积累，必须配合保留策略和磁盘监控。

波次控制限制了队列消息数量，但不是逐图滚动补位：一张慢图会延迟下一波。评估时分别记录模型耗时、端点槽等待和波次等待，不把增加波次大小等同于单图加速。

不得直接把 PDF 切成 50/100 页后声称行为等价。若单份整本在预算内不能完成，应先调整资源/窗口、档位选择及执行机制；必须分段时另行设计源页偏移、跨段表格/段落/脚注衔接、图像去重与完整性验收。当前公共 API 不提供此类透明分段恢复能力。

## 13. API 与解析容量分离

六个上传入口按 1 MiB 在线程池落盘，不再整文件读取；Office/broker 操作移出事件循环。解析 Future 直接异步等待，不再每个长请求占用一个等待线程。HTTP 超时后的源文件等实际任务结束才清理。

`MINERU_PARSE_SLOTS` 缺省 3，在同一主机为 API、普通任务和 two-stage 共享解析上限；全部进程必须配置相同 `MINERU_PARSE_SLOT_DIR`（缺省使用系统临时目录下的 tiangong_mineru_parse_slots）。槽位涵盖 MinerU 推理、资产保存和结果归一化；不限制后续独立图片模型并发。等待超时缺省 1800 秒，并计入 scheduler hard timeout。跨主机需独立容量规划，不能把本机文件锁当作分布式调度。增加 API worker 不会增加这个上限；锁文件不能在运行中删除。

相关验证覆盖上传分块、写入失败、超时清理、跨进程共享槽位、异常释放，以及父进程被杀后的租约回收。测试入口见[验证指南](validation.md)。

默认槽目录在模块加载时固定，不随单任务的 Office 转换临时目录改变。真实 p2 的四任务同时启动验证中，解析峰值为 3，四份均保留两页和关键表格值；前三份约 4.55–4.58 秒，第四份含等待约 8.26 秒。另在实际 SDK 执行中精确终止测试解析子进程，约 0.051 秒记录失败，保留输入后同 ID 新代恢复约 4.16 秒完成，所有测试进程组收尾。这是单次故障与容量验证，不是稳态吞吐结论。

### HTTP 派发对照（6 个真实 p2 请求）

以下测量使用独立 loopback Gunicorn 端口，Python 3.13/MinerU 4.0.2、同一个模型服务、共享解析上限 3，先预热一次，再同时上传 6 份 input/p2.pdf；每份检查两页与 1600 关键值，同时轮询 /health。不是千页文档或长时间稳定性测试。

| API worker | 每池派发 1：整批秒 | 每池派发 3：整批秒 |
| --- | ---: | ---: |
| 2 | 16.68 | 9.13 |
| 4 | 16.62 | 8.99 |
| 8 | 8.94 | 8.51 |

连接分配不均会使每 API 进程原先的单通道队列串行等待。`MINERU_SCHEDULER_WORKERS=3` 增加的是隔离派发进程，实际 MinerU 执行仍受共享 3 槽限制；这会增加进程与基础内存，不能无界加大。部署模板使用 API 4 worker，避免仅凭短样本将 8 worker 的小幅差异当作普遍收益。优化后 /health 采样 P95 约 2.3–2.4 ms；只是该负载下的观测，不是最大 HTTP 容量证明。

Gunicorn 使用 uvloop/httptools 的 UvicornWorker；配置集中 `deploy/gunicorn.conf.py`，`API_WORKERS` 缺省 4。`API_MAX_REQUESTS` 缺省 5000，jitter 为 500，减少频繁轮询造成的周期回收；这是回收频率折中，仍需长期监测 RSS，不能据短测认定不存在内存增长。PM2 API kill_timeout 1900 秒与 Gunicorn 退出窗口对齐。`preload_app=false` 避免复制已初始化的调度器/客户端。

复现：`uv run python -m src.scripts.benchmark_api --output output/http-benchmark-new --workers 2 4 8`。输出目录必须不存在；端口默认 17771，仅绑定 loopback。脚本会访问真实模型，需在维护/测试窗口执行，不能在满负荷生产期间直接加压。

统一批量客户端见 [批量操作](batch-processing.md)：三种异步模式共用在途窗口，缺省 2，按文件及请求校验续跑。客户端窗口/超时不替代第 12 节的服务端长任务保障；默认 2 也不是内存安全保证。

## 14. 长文档与图片回归测量

以下为 MinerU 4.0.2、Python 3.13.15、三卡 vLLM DP=3/TP=1、advanced、窗口 64、每解析进程 VLM 并发 8、ONNX 16/1 的真实测量。扩页样本循环拼接 input 的两页表格、九页论文和 46 页报告，另使用原生长 PDF；构造方法见[验证指南](validation.md)。原始 PDF、逐页来源、响应、资源记录与检查结果保存在私有 `output/long-document-tdd`。

| 样本 | 页数 | SDK 服务耗时 |
| --- | ---: | ---: |
| 重复论文，单进程 | 90 | 221.6 秒 |
| 原生申报书，单进程 | 111 | 59.7 秒 |
| 混合扩页，两进程批次 | 400 | 481.8 秒 |
| 混合扩页，同一批次 | 1000 | 1196.3 秒 |
| 原生长报告，同一批次 | 1016 | 669.9 秒 |

最后三份共 2416 页，两进程滚动完成用时 1196.3 秒，约 2.02 页/秒；原生长报告另有约 481.8 秒排队。检查 MiddleJson 全文标志、连续源页、所有引用资产与末页有效内容；合成文档中的 26 次表格首页均保留关键金额和勾选状态。这是已预热 SDK 测量，不含 HTTP、Celery 或独立图片模型，也不是与旧版本的解析提速对照。样本内容差异明显，不能用单一“每页耗时”承诺 20 万页处理时间。

图片复用只在**单文档内**针对相同字节和相同语义上下文；默认忽略生成的页位置标记，自定义提示词/严格 OCR 保留位置。同步和普通图片任务复用推理后回填每个位置；two-stage 修复了去重后后续位置丢描述的问题。不同标题/上下文分别识别，没有跨用户缓存。two-stage 保留面积、分辨率和长宽比筛选；不再按同页第几张静默丢图。SDK 生成正文不算印刷图题，有印刷图题的稀疏图片不会仅因压缩体积很小而被丢弃。

90 页重复论文的 60 个合格图片位置，固定同一测试版 prompt/采样、滚动窗口 3，实际调用图片模型：禁用请求复用为 60 次、161.7 秒；启用后为 6 次、15.6 秒，60 个位置均获得描述。该复用对照独立于后续最终 prompt 选择，约 10.4 倍只属于该重复样本的图片阶段；two-stage 原先已只发 6 次请求，修复收益是结果完整性，不是额外减少到更少请求。

使用两个已配置 Qwen3.5-397B-A17B-GPTQ-Int4 端点，以相同关键数字/单位、流程节点与禁止估值检查对照。八张英文论文图的旧输出 16 次中 9 次通过；新提示词及 temperature=0.2、presence_penalty=0 的扩展回归包含八张英文图和六张中文流程图，每图固定分配到一个端点、重复三轮共 42 次通过（并发 3，86.5 秒），该对照未覆盖每图在两个端点的表现。同一八张英文图的平均输出从约 311 token/次降到约 191 token/次（约减少 39%）；不同轮数按每请求归一化，不与中文密集图混算。正则只能覆盖已定义问题，不能证明所有数字归属或图中关系正确，更换模型/版本后须重新逐图检查。没有采用更激进的输出截断或全句删除；清理仍限于明确的 thinking/内部标记/固定套话。

vLLM 视觉客户端默认 `VLLM_VISION_CONNECT_TIMEOUT_SECONDS=5`、`VLLM_VISION_TIMEOUT_SECONDS=180`、`VLLM_VISION_MAX_RETRIES=0`。连接/TLS 使用独立的短预算，读写和连接池等待仍使用后者；若后者小于 5 秒，连接预算也随之缩短。连接失败、超时及临时服务错误后尝试其他端点，故障端点共享冷却 30 秒后仅放行一个半开推理请求，完整非空响应成功后恢复轮换；无需重启应用或删除该地址。全部端点失败仍使任务失败，400 等请求错误直接报告。这些是网络阶段预算，不是整份任务的墙钟上限；不能为加快连接故障切换而压缩正常推理时间。`VISION_LOG_PROMPTS=false` 默认不构造或记录完整上下文，排查私有数据问题时才显式打开。

在同一份 1000 页实际解析结果（18452 个块）上，带 cProfile 的业务合并及 TXT 拼接耗时约 0.26 秒，生成约 253 万字符；构造图片任务约 0.31 秒。当前这部分远小于模型推理耗时，因此保持顺序遍历和列表 join，没有为了微小 CPU 收益引入额外进程或改变阅读顺序。该测量不包含磁盘读取、网络传输或视觉请求。

端到端补充验收使用统一批量 CLI 的三个模式：`parse` 完成 400 页整本（提交至结果落盘约 465 秒，含轮询等待），`two-stage` 完成 90 页重复论文并回填全部 60 处图片，`images` 完成原生 111 页申报书及六张中文流程图（约 85 秒）。普通与 two-stage 长任务存在并行时段；这些时长不是隔离后的严格 A/B。检查 400 页连续业务页号及八处表格关键内容，111 页图文中不再重复 Mermaid 正文，图中的五项课题与反馈关系保留。

对 90 页任务故意将客户端等待设为 1 秒，保留已提交记录后用 `--resume-only` 续查成功，task_id 和提交次数均未改变；完成后重跑跳过已有结果。另以本地关闭端口作为首个图片候选，真实请求在连接拒绝后切到可用端点成功。两类 Celery app 的七个 worker 均确认 21600 秒消息确认期限和 86400 秒结果保留；最终 active/reserved/scheduled 为空。这些检查覆盖客户端等待超时、结果续取和连接拒绝，不代表已完成 worker/Redis 崩溃、网络黑洞或长期满载测试。

### 持久流水线与交叉端点评估

以下是 MinerU 4.0 时期的诊断导出优化测量，不是 4.1 的性能对照：真实 advanced 解析的 p2 与 46 页 fese，用同一个 SDK 返回对象分别做默认与 debug 导出，保留文件的 SHA256 全部相同，包含 MiddleJson、V1 和图片。fese 从 28,495,433 B 降到 12,694,480 B（减少 55.45%），保存阶段约 0.186→0.136 秒；p2 从 2,628,805 B 降到 1,141,276 B。默认省去 model_output.json 主要减少磁盘与序列化冗余，不能外推为整本模型解析提速 55%。MinerU 4.1 已从公开 ParseResult 移除该原始诊断；当前兼容 dump 参数只给出警告，继续保存 MiddleJson、内容列表和资产，不会恢复上述旧版 debug 文件。

真实长文档资产的筛选对照：1000 页混合样本可增强位置 1380→1483，独立图片请求 117→125；400 页为 556→598、102→111；原生 1016 页为 234→236。90 页重复论文仍为 60 处、6 次。新增覆盖来自移除每页数量截断，同时不再把 SDK 生成内容算作印刷图题；这项调整优先保证内容覆盖，不宣传为减少所有样本的图片请求。

用同一份 1000 页结果构造 Celery/Kombu JSON 消息：旧版 117 张图片因各自携带全文汇总回调，合计约 870.9 MiB；新版覆盖 125 个图片请求，合计 55,892 B（约 54.6 KiB）。原生 1016 页从约 1113.3 MiB 降到 105,620 B。新版单张图片消息体最多 448 B，32 张一波约 14 KiB。这是离线消息体编码测量，不含 broker 信封、base64 或未确认副本。完整业务数据在持久文件中；需继续观察 Redis、磁盘及网络的整体占用，不能只看单条消息。

同样的 14 张真实论文/中文流程图，完整遍历两个 Qwen3.5 端点和三个 seed，共 84 次直接模型请求：83 次质量检查通过，1 次在某端点的 paper-8 上发生 180.10 秒超时，总时长 422.45 秒；成功请求两端点平均约 7.73/4.28 秒。本机共享槽位等待最大约 1.36 ms。随后该图经正式应用调度路径三次均通过（1.78/3.75/1.42 秒），没有触发切换，不能否定原超时。benchmark 故意固定端点以观察每个模型实例，应用路径才使用冷却与切换。原报告、补充报告和输入摘要保存在私有 `output/durable-pipeline-tdd`。

持久 API/Celery 的短样本覆盖 p2、九页论文的三个模式、构造 Office、长短文档并行及单图故障恢复。完成结果在 Redis 中仅保留 241–294 B 引用，私有测试消息含信封的采样最大 2009 B；全文下载仍完整校验。CLI 的一秒本地等待超时后沿原 ID 续取，提交次数保持一次。

同一构造混合 PDF 的持久普通任务以 advanced 完成 400 页纯解析，观测约 453.40 秒、6325 个业务块，全部页号、末页表格及源文件/结果摘要通过；2,675,759 B 结果独立下载，状态仅 179 B。并行的九页论文 two-stage 约 44.92 秒完成六张图片，此时长任务仍在解析。两个独立 CLI 均在短等待退出后按原 ID 续取，每文件一次提交、一次结果下载；再次运行跳过已有结果。本轮采用私有 API 1 / parse 2 / vision threads 32，wave=32，私有应用进程采样 PSS 峰值约 11.0 GiB，不含共享模型服务；同机还有其他验收负载，不能作为严格生产吞吐或提速对照。所有自建进程和队列已收尾；纯解析仍调用 MinerU 解析模型，不执行独立图片增强。

同一份 400 页混合样本的图片增强验收中，整本解析完成，108 个去重图片请求对应 598 个增强位置；但图片阶段发生两个端点各 180 秒超时，另一个技术成功的输出编造了 251 行递减气压值。因此这份带图任务没有通过质量验收。原 PDF 的相关图只有约 350×250 像素，缺少高清/矢量文字来源；不能用更长等待、返回 SUCCESS 或删除异常数值来证明识别正确。原始失败结果和已完成检查点均保留，提示词与采样候选须单独验证后采用。

针对这些气象图，另做两种提示词、两组采样及普通双线性 2× 放大，共 24 次有界请求，每请求超时 90 秒、SDK 重试 0 次。temperature=0.7 / presence_penalty=1.5 组合的响应为 1.64–4.13 秒，但仍误读日期、区间或数值；repetition penalty=1.05 的两条输出虽命中关键词，人工核对仍有错误日期，另有一条 54.30 秒的虚构数列。2× 放大改善年份和标题，输入 token 从 589 增至 853，仍有数值遗漏和区间误读。均未达到采用门槛，现有默认 prompt、采样和原图处理保持。清单本身也须对源图复核；关键词命中不代替数值归属与日期检查。少数组间请求有短暂重叠，这些耗时不是严格独占 A/B；原始响应及修订后的复核报告保存在私有测试目录。

轻量下载的真实 API 验证复用六个已完成 p2/论文任务：状态仅 179–180 B，最终 JSON 为 12,553–142,168 B，业务内容与旧 GET 完全一致；客户端原记录副本续取两份结果并逐字节匹配，重复运行不再下载。此项没有新建任务或调用模型，验证的是传输与续跑合同。


### Qwen3.8 Flash Next 默认模型切换验证

默认视觉模型切换为 `nv-community/Qwen3.8-Flash-Next-NVFP4`，同时更新代码兜底、PM2 API 模板、模型枚举和私有端点配置；执行配置 revision 提升为 2，避免复用旧模型的检查点。MinerU 解析模型未改变。维持非 thinking、temperature/top_p/top_k/presence_penalty/repetition_penalty=0.2/0.8/20/0/1，不在此次切换中调整提示词或掩盖输出问题。

使用原有 14 张论文/中文流程图，加 3 张低清气象图，完整遍历两个模型端点，每图每端点一次、seed=42、并发 2，共 34 次请求，耗时约 42.7 秒。全部请求正常返回并以 stop 结束，但原有内容规则仅 28 次通过、6 次未通过。该结果不能与此前不同 seed/轮数的 Qwen3.5 测量直接比较，也不能据 HTTP 成功宣称图像质量全部通过。

人工复核发现：weather-seq58/59 在两个端点的输出均存在漏识/误读、重复气压值或按等差序列外推图中不存在的数列；paper-3 在一个端点估算了未印出的标记坐标。paper-4 的一条输出用 `Y ≈` 表述图中已印出的 Avg 13.9/15.3，触发宽泛的坐标规则，不能把这一项等同于捏造数值。保留原规则结果与原响应，不为通过回归修改判定或删除异常数字。低清密集图仍未通过质量验收，需要独立的质量改进工作。

真实论文第五页经 MinerU 提取图像后的数字/单位回归通过；真实 HTTP 的同步解析、普通解析任务、九页论文 two-stage，以及第五页的同步/普通任务图片增强均完成，核对图像块和可见数字通过。OpenAPI 已显示新模型枚举，持久图片任务的 profile 记录新模型、revision=2 和两个端点标识。私有证据位于 `output/vision-qwen38-switch-20260918`，其中 `vision-results` 保留完整的双端点原始响应与失败项。

## 15. 多应用共享 GPUStack 主路由的并发起点

两个应用共同调用 MinerU DP3+DP4、独立图片模型为两个 Qwen TP4 副本时，按以下预算起步，再用实际文件复测：

| 控制项 | 每个应用节点的起点 | 约束范围 |
| --- | --- | --- |
| API_WORKERS | 4 | HTTP 进程，不等于 GPU 实例 |
| 公共 parse | 4 个 solo/1，prefetch=1；使用 app4/workers4 组 | 三个异步入口共享，每进程一份文档，合计两节点 8 份 |
| MINERU_PARSE_SLOTS / MINERU_SCHEDULER_WORKERS | 4 / 4 | 同步与异步共用本机解析槽，各节点独立调度 |
| 每 parser VLM 并发 / processing window | 8 / 64 页 | 每文档区域请求与内部渲染窗口 |
| ONNX intra/inter | 16 / 1 | 每模型会话，不是整机线程上限 |
| ordinary / vision worker | threads/16、threads/32 | 独立任务队列；实际模型并发另受共享槽约束 |
| dispatch / merge worker | threads/4、threads/4 | 调度与汇总 |
| VISION_BATCH_SIZE | 3 | 同步/普通图片每文档窗口，不控制 two-stage |
| VLLM_VISION_ENDPOINT_SLOTS | 8 | 本机所有调用方共享；两节点共 16，不是每文档 8 |

上述并发数基于历史短文档测量，可作为公共队列部署的起点，不是由七个 GPU 推导的最优公式。保持 vLLM 非 thinking 与已验证采样 temperature/top_p/top_k/presence_penalty=0.2/0.8/20/0；如果另一应用仍用通用默认值 1/1/40/2，先修正采样，避免把长尾输出当成 parse worker 不够。

同一份九页论文、两节点各四份的实际 HTTP/two-stage 对照中，将应用解析预算由 3+4 提升为 4+4 后，原三进程节点整批由约 61 秒降至 43 秒，两节点全批由约 61 秒降至 47 秒；页码与指定图表数字/单位通过。只修正采样时，另一节点四份任务由约 77 秒降至 46 秒。两类对照不混为一个优化因素。指标来自私有 `output/gpustack-capacity-20261009`，重复同一已预热文件可能受缓存影响，不能外推千页或不同内容的满载吞吐。

提高客户端在途数不等于增加实际 parse 进程。此前 3+4 解析预算下提交 14 份产生两批排队，不能据此断言 14 个真实 worker 的性能。四进程配置批量建议从每节点 2 份在途开始，短文档经测量可到 4；长文档仍按既有 1→2→3 流程验收。不要仅为排队增加 API worker 或把每台 parse 数直接设为集群 GPU 数。分别记录公共解析两档 ready 和最老等待时长、领取至取得解析槽的时间、各后续队列积压及任务目录可用空间。后处理持续跟不上时，按可用空间和等待预算告警并暂停或压低新增任务量，再收取已有结果。

改共享槽数必须排空所有入口并同时重载 API、ordinary、全部 parse/vision/dispatch/merge，使用一致的新槽目录，不删除在用锁。四 parse 进程即使运行在三 GPU 主机上也使用 app4；该组不启动模型，不可误用 model4 接管 GPUStack 的模型生命周期。

本轮同步/普通图片模式对论文增强 12 个图片块，two-stage 按既有尺寸/版面筛选增强 6 个，主要图表保留；不要把两者速度差当成同一工作量的加速。三张低清气象图两轮共六次请求仍仅两次通过字段检查。正常 HTTP、stop 或 SUCCESS 不能替代图表内容质量验收。

### 大文件批次的额外验收门槛

使用原生长文件，记录每份源文件摘要、页数、字节数、task_id、首次结果与恢复结果。重复整份文件的第二轮明确标为预热重复轮；不能把同内容复制若干次称为若干独立样本。客户端窗口由 2 增至 3 的滚动过程只用于观察持续负载，不等同于固定样本的严格 A/B。

确认所有消费者的 provider 允许列表与 manifest 的 `vision.fallbacks` 一致。只看主路由或首选模型不足以归因：其他已配置 provider 可能在超时后完成图片。此类输出必须标为混用，不能计入纯 GPUStack 成功；专用部署只允许 vllm，改变策略后使用新任务身份进行验收。

持续记录逐卡利用率、功率、温度与软件/硬件温度降频标志，同时核对 DP engine 成功计数增量。整段平均、繁忙样本比例与阶段窗口分别报告；GPU 利用率 100% 时仍可能因温度而降频。主机可用内存和 CPU 有余量并不代表还应增加解析进程：若模型繁忙或已出现温度降频，先处理实际瓶颈。不同主机的日志时间须先测时钟偏差，端到端时长优先使用同一主机的时间差。

全文验收检查 MiddleJson 的 `is_full_document`、连续源页、manifest 摘要与全部图片可解码，再检查业务块页码和有文本的缺页。此结构检查不证明每个数字、公式或图片描述正确，内容质量另用人工或固定字段回归。

2026-10-09 的原生 1016 页 two-stage 任务在图片阶段出现一次 180 秒上游超时。按原 ID 显式恢复后，235 个图片检查点完整，其中 223 个原文件修改时间保持，补做 12 个，全文结构检查通过。首次任务仍计失败，恢复耗时单列；不能通过提高 HTTP 超时、重传整本或更换 key 掩盖这类推理长尾。任务错误区分上游异常类型与未配置 provider，具体恢复见 [two-stage 指南](two_stage_task_usage.md)。

## 16. MinerU 4.1.4 的档位与参数选择

以下是 2026-11-03 的真实 PDF 对照，原始文件、逐轮 JSON、日志与资源采样位于私有 `output/mineru414-upgrade-20261103`。这些记录用于性能对照，不是逐页人工标注的准确率评测，也不证明 standard 与 advanced 质量等价。本项目以质量优先，默认及推荐调用保持 advanced；standard 仅在代表性业务样本质量验收通过后作为可选档位。

### 16.1 固定条件下比较档位

测试使用 Python 3.13.15、CPU ONNX Runtime 1.30.0、mineru-vl-utils 2.0.8；模型端固定 MinerU 4.1.4 / DocVortex 0.6.11 / vLLM 0.28.0 / Torch 2.13.0+cu130、同一 MinerU2.5-Pro-2605-1.2B 权重、BF16、TP1/DP1、8192 上下文、16 序列和 3 GiB KV。独立测试容器绑定一张 96 GiB RTX PRO 6000 Blackwell，共享主机上保留其他驻留服务；应用可用 192 个逻辑 CPU。应用和模型均未改变独立图片增强流程。

基准固定 3 个 parser、每 parser VLM 并发 8、ONNX 16/1、窗口 64；使用独立解析槽目录且槽数等于 parser 数。每轮将 p2 两页表格、九页论文、46 页 fese 各解析两次，共 114 页；每个 parser 先用 p2 预热，随后计时。三轮交错配置顺序，用同一版基准工具记录 SDK 适配层耗时、含校验的批次完成时间和结果。图片均实际解码，结果页集合完整。

| 应用 SDK / DocVortex | 档位 | 114 页批次中位数（范围） | 对应吞吐 |
| --- | --- | --- | --- |
| 4.1.3 / 0.6.8 | advanced | 72.68 秒（71.38–73.06） | 1.57 页/秒 |
| 4.1.4 / 0.6.11 | advanced | 58.58 秒（58.24–61.01） | 1.95 页/秒 |
| 4.1.4 / 0.6.11 | standard | 43.56 秒（43.34–43.75） | 2.62 页/秒 |

这里旧 SDK 也连接同一个 **4.1.4 模型服务**，用于隔离应用 SDK/DocVortex 的变化；不是旧、新完整部署栈的速度比较。4.1.4 的 standard 在该混合批次较 advanced 少用约 25.6% 完成时间；不能外推所有文件、API/Celery 或独立图片阶段。相同 PDF 重复解析可能命中服务端 prefix/多模态缓存，不代表全新输入的持续吞吐。六份混合长短文件不足以估计生产 P95。

按源文件汇总 4.1.4 的 SDK 适配层耗时（每档三轮、每文件六次）更能看出差异：

| 文件 | standard 中位数 | advanced 中位数 |
| --- | --- | --- |
| p2 两页表格 | 3.04 秒 | 2.77 秒 |
| 九页论文 | 9.68 秒 | 11.60 秒 |
| fese 46 页 | 33.61 秒 | 45.92 秒 |

短表格没有 standard 更快的证据；SDK 适配层计时还包含容量等待、资产保存、投影和 checkbox 修正，不是纯模型推理时间。各轮已显式隔离槽位，批次耗时还包含完整性与图片解码校验。ONNX 线程不是自动按核数配置：实际 p2 会话观测为 CPUExecutionProvider、16/1；实验记录同时保存硬件、进程树 RSS 和 GPU 采样。进程树 RSS 相加会重复计算共享页，GPU 采样是整卡占用，均不能当作某个模型独占显存/物理内存峰值。

另外使用同一隔离模型，通过独立 loopback Uvicorn API 对九页论文交错执行三轮同步 HTTP 请求，每个请求走实际 scheduler 隔离子进程。standard 中位数为 9.88 秒（9.86–11.07），advanced 为 11.93 秒（11.87–13.21）；源页 1–9 与非空正文检查通过，鉴权有效，测试服务正常退出，新日志没有 SDK/渲染进程清理错误。它证明显式 tier 的真实 HTTP 调用和该样本延迟，不代表生产 Gunicorn 并发、Celery 排队或独立图片阶段。

### 16.2 质量优先与 standard 的采用条件

四档 p2 的关键金额、勾选项和资产检查通过；论文主要正文、展示公式、化学式与图像资产，以及 fese 整本页号检查通过。原页抽查同时发现以下边界：

- 论文行内公式较旧 MFR 输出减少了部分错误修饰符，但两档仍出现单位分隔符/括号遗漏，以及引用上标混入化学式上标的问题。结构检查通过不等于科学字段无损，必须对照原页核验单位、正负号、指数和引用归属。
- fese 的复杂多栏流程页面中，standard 倾向生成较多离散文字块，advanced 会改变表格/图片分组与阅读顺序。需要图文分组时应对问题页作 advanced 对照，不能仅比较块数量或把图片保留误判为正文丢失。
- advanced 没有自动消除上述论文单位/上标问题，不能作为无条件质量回退；独立图片模型仍有原有验收边界。

因此，新批次常规论文、报告和知识库入库默认及推荐使用 `advanced`。只有对代表性业务样本（含复杂版面和易错页）完成原文及 advanced 对照，确认正文、顺序、表格、公式/单位和相关图片满足业务要求后，才可对已验收的文档类型显式选择 `standard`；不能把耗时改善、页数/资产校验或少量关键字段通过当作质量等价证据。未验证、验收失败或文档类型/SDK/模型改变时，保持 advanced 并重新验收。basic/flash 仍可按明确的 CPU 或预览需求选择。HTTP/统一 CLI 的 advanced 缺省、四档可选和续跑身份不变。可复制调用集中在 [AI 接入指南](ai-integration.md#31-推荐档位与调用方式)和[批量客户端](batch-processing.md)。

### 16.3 资源参数的推荐起点

同一 114 页混合批次先做单轮筛选：ONNX intra 改为 8/4 时分别为 49.06/64.07 秒，均慢于 16；VLM 并发改为 4/16 时为 44.18/42.13 秒，相对 8 的差异小，不足以据单轮提高共享模型的请求预算。两个 parser 为 51.84 秒；四个 parser 的候选随后做三次测量，并插入三 parser 控制轮（43.43 秒）。

| 4.1.4 配置 | 三次批次中位数（范围） | 采样最大进程树 RSS 合计 |
| --- | --- | --- |
| standard、4 parser、每 parser 并发 8、ONNX 16/1 | 36.87 秒（36.82–37.07） | 12.96 GiB |
| advanced、相同资源配置 | 54.92 秒（54.78–57.23） | 13.23 GiB |

四 parser 对该混合长短文件的 standard 批次改善明显，代价是更多进程内存；不能解释为每份文件都更快，也不能把它当作任意单卡的最优并发。现有 GPUStack 应用骨架已经是每节点 4 个解析槽，继续保留；独立三卡模板/代码缺省仍为 3，不随此次建议自动扩容。

| 参数 | 建议起点 | 调整条件 |
| --- | --- | --- |
| 请求 `tier` / CLI `--tier` | 默认及推荐 advanced | standard 仅在代表性业务样本质量验收通过后可选；保留四档 |
| ONNX intra/inter | 当前已测主机 16/1 | 核数/CPU 配额不同再测 4/8/16；不是全进程线程上限 |
| `MINERU_MODEL_VLM_MAX_CONCURRENCY` | 8 | 多应用合计请求预算后再增；16 未形成足够采用证据 |
| `MINERU_PARSE_SLOTS` / parse worker | GPUStack 骨架 4；独立模板 3 | 先按全机 RAM、模型容量和排队情况验证，不按 GPU 数直接推断 |
| `MINERU_PROCESSING_WINDOW_SIZE` | 64 | 长文档内存紧张时对照 32，再考虑 16 |
| 批量 `--max-in-flight` | 常规新批次 2；首次长文档 1 | 整本验收后试 2、3；客户端窗口与服务端解析槽分开 |

参数都继续可调。PM2 中显式的线程/并发/窗口优先于 `.env`，生产调整需要排空后重载相关进程并核对实际环境；客户端环境变量不会替服务器改参数。跨主机的槽位锁不共享，两个 4 槽应用需要合计对同一模型路由的请求预算。

原生 164 页报告另做整本窗口检查，固定单 parser、VLM 并发 8、ONNX 16/1，每配置一次：

| 档位 / 窗口 | 含校验完成时间 | 采样最大进程树 RSS 合计 | 可解码图片资产 |
| --- | --- | --- | --- |
| standard / 64 | 66.41 秒 | 3.51 GiB | 422 |
| standard / 32 | 68.59 秒 | 2.70 GiB | 422 |
| advanced / 64 | 115.47 秒 | 3.75 GiB | 351 |

三种配置均保留 164 页、顺序非递减的源页号和末页条目；阶段日志确认 64/32 窗口分别分为 3/6 个正文处理窗口（另有一次预热）。窗口 32 的内存观测较低，但这是单文件单轮，不能承诺固定节省比例。两种 standard 窗口的 3352 个内容项中仍有 5 项文字/表格输出差异，包含低清证书内容的不可靠识别，不能声称改变窗口后结果逐字一致或完整语义验收通过。高级档也对低清证书产生重复/不可靠描述；原图质量、文字分组和人工核验比单纯提高档位更重要。

### 16.4 文本层乱码与 OCR 模式

`MINERU_DEFAULT_METHOD=auto` 继续作为服务起点；`txt/ocr` 是已有可调解析策略，与 tier 独立。164 页报告的问题页具有可见正常文字、文本层却错码的图内标签：standard/auto 保留了部分乱码；standard/ocr 的问题页复测恢复了主要图内标签。论文问题页的 OCR 复测恢复了所检查单位的斜杠和括号，但引用上标混入化学式的问题仍存在。因此只对遇到乱码/单位丢失的问题文档或页面做 OCR 对照，不全局强制 OCR，也不把这两页诊断扩展成整本 OCR 质量承诺。

以下保留 standard 档位以复现上述 OCR 诊断，**仅为隔离实验示例，不是生产默认调用建议**。两页诊断不能替代 standard 的业务样本质量验收；质量优先的生产调用仍使用 advanced。开发维护应在独立测试环境、确认模型空闲后，使用新输出目录和槽目录：

```bash
MINERU_DEFAULT_METHOD=ocr MINERU_PARSE_SLOTS=1 \
MINERU_PARSE_SLOT_DIR=output/tuning/ocr-probe-run-01-slots \
MINERU_INTRA_OP_NUM_THREADS=16 MINERU_INTER_OP_NUM_THREADS=1 \
uv run python -m src.scripts.benchmark_mineru \
  --tier standard --workers 1 --concurrency 8 --window 32 --jobs 1 \
  --files input/problem.pdf --warmup input/p2.pdf \
  --output output/tuning/ocr-probe-run-01
```

上述环境只影响该本机 SDK 进程。同一隔离复现实验若只看问题页，受控脚本可使用 `parse_doc(..., tier="standard", method="ocr", start_page_id=22, end_page_id=22)`；页范围为零基，脚本须有 main guard，并用 `run_isolated_call(..., hard_timeout=1800)` 保留进程监督与退出清理。

本项目 HTTP 表单和统一批量 CLI 没有 `ocr_mode`/`--ocr-mode` 参数；给客户端设置 `MINERU_DEFAULT_METHOD` 不会传给服务器。若运维配置专用 OCR 实例，应先排空、设置服务环境并重载全部相关 API/worker，核对执行 profile；旧模式检查点不能混用。业务调用方继续按部署 OpenAPI 传参，发现乱码时请求运维复测，不将上游 CLI 选项当成本项目 API 字段。

---
docType: runbook
scope: repo
status: current
authoritative: true
owner: unstructure-serve
language: zh-CN
whenToUse: "When installing, upgrading or checking application and model dependencies."
whenToUpdate: "When Python, package constraints, lockfile or model image dependencies change."
checkPaths:
  - pyproject.toml
  - uv.lock
  - .python-version
  - deploy/mineru-vllm/Dockerfile
lastReviewedAt: 2026-12-23
lastReviewedCommit: 28c2c8587ffebf17ff9a934cef1d55eb463f0b81
---

# 依赖与 Python 维护

共享网关的静态工作台使用浏览器原生模块、Fetch、AbortSignal 和 Web Crypto，需要现代浏览器和 HTTPS，不加载第三方脚本或字体。可选的 Playwright 和 Chromium 仅用于 [开发验收](validation.md#文档工作台浏览器检查)，不加入应用依赖。

## SCI 普通 PDF 的独立解析环境

在应用根目录执行以下步骤，保留原有 `.venv` 和模型目录。只在承接新版任务的 CPU 解析节点安装。

```bash
uv venv --python .venv/bin/python .venv-sci446
uv pip install --python .venv-sci446/bin/python -r deploy/sci446-requirements.txt
uv pip check --python .venv-sci446/bin/python
nice -n 18 ionice -c3 .venv-sci446/bin/python -I -B -m compileall -q -j 1 \
  -x '/olefile/olefile2[.]py$' --invalidation-mode timestamp \
  .venv-sci446/lib/python3.13/site-packages
```

**已部署双版本解析时，仅补缓存执行最后一条命令即可。** 每份新版 PDF 在独立解释器内处理。`-B` 允许读取已有缓存。专用环境重建或依赖改变后重新编译，保留默认应用环境、解释器启动参数和模型目录。排除 olefile 包内仅 Python 2 可用的旧文件。不要对整个应用目录、默认虚拟环境或共享 Python 安装运行此命令。

使用专用解释器运行 `-B -v -c 'from mineru.backend.analysis.pdf import pipeline'`，在本机确认依赖从匹配的 pyc 加载。抽查新任务的版本、页码和合并结果。比较相同时长的原 PDF 页数、提交至完成时间、云端暂存和失败状态。仅更新缓存无需重启 API、Celery、模型或提交回收进程。回退时只删除本次新建且摘要仍匹配的缓存，保留其他缓存和源文件。

首次部署或更新应用代码时，逐个停止领取任务并等在途任务结束后再重载相关合并和解析进程。PM2 的等待超时不能保护正在执行的隔离子进程。先验证两页 PDF、表格、原页码与结果重读，再允许 SCI 提交端启用新任务。仅 normal、parse、advanced、chunk_type 和 return_txt 均开启、文件名为 `sci-v2-<实际文件 SHA256>.pdf` 时选择独立解释器。该约定用于版本选择，鉴权和配额仍由网关处理。urgent 和普通旧文件名继续走默认环境。

独立进程校验 MinerU 4.4.6、DocVortex 0.8.13 和 mineru-vl-utils 2.0.9，关闭长页分页，复用现有 GPUStack 和解析槽位。通过原始结果下载接口读取 `sci_profile=mineru-4.4.6/sci-v2`、页码、类型和来源序号。旧轮询序列化会丢弃扩展字段。版本或正文校验失败时保留错误，不自动降级。回退先停发新标记，所有已标记任务及其重试结束前保留双版本读取和执行能力。

[隔离集群](cluster.md) 复用应用已有的 Redis、Celery 和 HTTPX 依赖。执行 `uv sync --locked --group dev`，实验回归需要 PATH 中的 redis-server。运行时分别配置网关 Redis 命名空间和各节点的独立 Celery 队列。

本文件供开发维护使用，不通过服务文档路由提供。应用版本以 `.python-version`、`pyproject.toml` 和 `uv.lock` 为准；模型环境以 `deploy/mineru-vllm/Dockerfile` 及实际镜像为准。

图框可能同时覆盖相邻的数字表。对未旋转、原点和范围可校验的页面，在图框内连续至少四行各有多个数字且图注少了至少八个数值时，单独保留对应 PDF 文本行，标记 `origin=pdf_image_text`。该标记只说明文本来源，不保证还原原表列关系。扫描图没有可复用的文字层时仍依赖模型结果。

## 环境边界

| 环境 | 当前约定 | 验证方式 |
| --- | --- | --- |
| 应用 | Python 3.13.15、MinerU 4.2.3 基础包、DocVortex 0.6.24、mineru-vl-utils 2.0.9、CPU ONNX；Linux 应用不安装 Torch/vLLM | `uv sync --locked --group dev --check`、`uv pip check` |
| Docker 模型 | 模板缺省 vLLM 0.21.0 配套的 Torch/CUDA，新镜像安装 MinerU 4.1.4、DocVortex 0.6.11 与 mineru-vl-utils 2.0.8；GPUStack 示例使用 vLLM 0.28.0 | 构建中的 `pip check`、容器 CUDA 计算及真实 PDF |
| 系统工具 | LibreOffice、Fontconfig、Noto CJK、Poppler、Pandoc 等 | [字体配置](mineru_4_upgrade_usage.md#office-字体)与 Office 回归，pdftotext 用于中文嵌入字体校验 |

四档质量是解析选项，不是安装 extras。CPU ONNX 加 Docker VLM 的应用使用基础 `mineru`；不要为了 `flash/basic/standard/advanced` 安装包含本地模型引擎的 extra。`uv.lock` 可能含其他操作系统的条件依赖，不能只搜索锁文件中的包名来判断本机是否安装。

本服务明确使用 `MINERU_MODEL_SMALL_BACKEND=onnx`、`MINERU_MODEL_ONNX_DEVICE=cpu`。SDK 4.1 的默认设备为 auto，Linux 基础安装也可能带有 WebGPU provider；已安装 provider 不代表启用了 GPU。适配层在 `.env` 之后补齐 CPU 缺省、再惰性读取 `get_config()`，并拒绝实际配置中的 gpu/auto/torch；进程环境仍优先于 `.env`，不会被静默覆盖。四档、就绪检查和持久任务使用同一策略，大模型继续由独立 vLLM 服务在 GPU 推理。

## 兼容升级流程

1. 在独立 Git 分支或 worktree 中保存修改，记录原部署提交、锁文件、Python 版本、模型镜像及私有配置。
2. 先读目标版本发行说明和依赖约束，再运行解析器求解；兼容最新版不等于忽略上游版本上限。不要以单独 `pip install -U` 替换已锁定环境。
3. 在隔离环境生成候选锁文件，检查升级与移除项，再运行常规测试及[真实 PDF 回归](validation.md)。应用与 Docker 分别检查，不混用依赖。
4. 确认在途任务收敛后，按[升级与回滚](mineru_4_upgrade_usage.md#升级与回滚)切换；保存中间提交，逐次审查暂存改动。

执行 profile 包含 SDK/DocVortex 版本和 ONNX 设备。4.1.4 环境生成的检查点不能在 4.2.3 环境 resume，即使两边都使用 CPU。升级前让旧任务在原环境完成，需要续算旧任务时保留并恢复原代码、锁文件及私有配置，不手工补写 manifest 字段或摘要。

以下命令只在隔离的开发环境执行，不直接修改运行服务使用的环境：

```bash
uv lock --upgrade-package mineru --upgrade-package docvortex --upgrade-package mineru-vl-utils
uv sync --locked --group dev
uv pip check
uv run --group dev pytest
```

本次升级先调整 `pyproject.toml` 的约束，再运行上述定向锁更新；仅更新必要包及新引入的传递依赖，审查实际锁文件差异，不使用 `uv lock --upgrade` 扩大到无关依赖。锁文件已经过审查、只需初始化时使用 `uv sync --locked`，不要附加升级选项。根据改动范围重新检查四档、Office、视觉、任务失败传播、进程退出和文档字段。

### 兼容上限

不能用 `pip list --outdated` 的最新版列表直接覆盖锁文件。当前阻止升级的上游约束如下；更新上游时重新核对包元数据：

| 包 | 约束来源 | 当前选择 |
| --- | --- | --- |
| OpenAI SDK | MinerU 4.2.3 要求 `openai>=1.70,<3` | 2.54.0，不能直接换成 3.x |
| Redis Python 客户端 | Kombu 的 Redis extra 要求 `<6.5` | 6.4.0；与 Redis 服务端版本是两回事 |
| pydantic-core | Pydantic 2.14.0 精确依赖 `==2.50.0` | 随 Pydantic 一起升级 |
| tomlkit | Gradio 要求 `<0.15` | 0.14.0 |
| websockets | google-genai 要求 `<17` | 16.1.1 |

MinerU 4.1.4 的 `full` extra 声明 `vllm>=0.19.1,<0.31.0`。模型镜像模板缺省使用 vLLM 0.21.0；0.28.0 可通过私有环境配置覆盖基础镜像和版本校验参数。每种 MinerU/vLLM 镜像组合都须分别验收；更换 vLLM 同时更换 Torch/CUDA 与推理实现，需检查 CUDA、MinerU logits processor、全部 DP 副本和真实 PDF。vLLM 0.28.0 对缺少顶层 `tie_word_embeddings=true` 的旧 MinerU2.5 Pro 2605-1.2B 缓存必须显式设置该值，否则真实生成会退化为重复符号并产生空解析；上游模型仓库已在 2026-10-08 的 config.json 补齐该字段，但 Compose 仍通过 `--hf-overrides` 保证旧缓存正确。vLLM 0.28.0 要求镜像内 FastAPI `>=0.133,<0.137`；可用 `MINERU_DOCKER_FASTAPI_VERSION=0.136.3`、`MINERU_DOCKER_STARLETTE_VERSION=1.6.0` 选择与该基底兼容的版本，构建时运行 `pip check`。不要把模型环境版本写入应用锁文件。版本依据为 [MinerU 4.1.4 包元数据](https://pypi.org/pypi/mineru/4.1.4/json)、[模型配置提交](https://huggingface.co/opendatalab/MinerU2.5-Pro-2605-1.2B/commit/08aaea840498d49ce16247b6263196cf02814885)和 [vLLM 0.28.0 发行说明](https://github.com/vllm-project/vllm/releases/tag/v0.28.0)。

vLLM 0.21.0 和 0.28.0 都支持 `--kv-cache-memory-bytes`。容器入口按私有 `.env` 选择固定 KV 字节数或显存比例，无需为切换预算修改镜像依赖；具体键及验证见[部署说明](mineru_4_upgrade_usage.md#docker-与多卡)。

应用 MinerU 4.2.3 要求 DocVortex `>=0.6.24,<0.7`、mineru-vl-utils `>=2.0.9,<3`、mineru-llama-cpp `>=0.2.1,<1`、pypdfium2 `>=5.13,<6` 和兼容平台的 ONNX Runtime。定向锁定上述三个 SDK 包及所需的 mineru-llama-cpp 0.2.1，其余兼容版本继续沿用。模型镜像的 vLLM/Torch/CUDA 与 FastAPI/Starlette 单独求解，继续按本表的模型基线验收。约束依据见 [MinerU 4.2.3](https://pypi.org/pypi/mineru/4.2.3/json)及 [DocVortex 0.6.24](https://pypi.org/pypi/docvortex/0.6.24/json) 包元数据。

4.2 系列带来正文、布局和跨页表格修复。4.2.1 修复原生 PDF 中接近 360° 的水平文本被错误过滤。4.2.3 的托管服务超时及恢复来自上游 WebUI、Router 和 API Server，本服务仍通过无状态 Python SDK 和独立任务进程实施自身的超时及恢复。应用升级需在既有 VLM 端点上验收原生 PDF、表格、公式及旧 API 输出。若后续升级模型镜像，4.2.3 在启动 vLLM 前会拒绝 `vllm<0.29.0` 与 `transformers>=5.23.0` 的组合。见 [4.2.0](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.2.0-released)、[4.2.1](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.2.1-released)及 [4.2.3](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.2.3-released) 发行说明。

本服务通过无状态 `mineru.parser.parse` 保存 `ParseResult`/MiddleJson，再生成既有 HTTP 结果；同步和异步入口的等待、持久任务、恢复及产物保留继续由本服务管理。4.1 上游 Tasks、file-parse 和 Router 的 HTTP 迁移不改变本服务的六个 POST 入口、默认 advanced 档位或持久任务协议，本服务不接入其资源回收策略。接口差异见 [4.1 迁移说明](https://github.com/opendatalab/MinerU/blob/mineru-4.1.3-released/docs/zh/reference/migration_4_1.md)。

4.1.4 在 standard/advanced 的 PDF 文本模式（含 auto 判为文本的文档）中，用 VLM 识别表格外的行内公式切片；保留混合文字与公式，单片失败时局部回退 MFR。取消、引擎死亡等错误继续向上传播，不能将回退理解为无条件成功。DocVortex 0.6.11 同时带入少线表格跨行结构、异常字体映射的科学符号及 Office 图片预算修复。升级要检查正文、货币符号、公式定界符、表格和最终业务输出；新增 VLM 请求可能改变公式密集文档的耗时。依据见 [4.1.4 发行说明](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.1.4-released)及 [DocVortex 发行记录](https://github.com/myhloli/DocVortex/releases)。

4.1.3 改善空闲模型运行时的退出清理；本服务仍在隔离子进程发布完整结果后，主动关闭已加载的 MinerU runtime，再独立关闭 DocVortex 渲染池，并保留超时与进程组兜底。该修复不能代替本项目的主动生命周期，也不构成端到端提速承诺。上游新增的动态 Router 节点管理和平滑退出不属于本服务现有功能。变更依据见 [4.1.3 发行说明](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.1.3-released)。

4.1.3 的可选 Doclib 功能默认开启遥测，部署模板显式设置 `MINERU_TELEMETRY_DISABLED=1`。当前无状态 parser 路径不使用 Doclib；此设置不代表本服务启用了文档库、Tasks API 或 Router。直接运行上游 Doclib/CLI 时，也应在启动前显式传入禁用开关，不能假设应用 `.env` 已导出到 shell。依据见 [遥测 CLI](https://github.com/opendatalab/MinerU/blob/mineru-4.1.3-released/mineru/cli/telemetry.py)及 [Doclib 遥测配置](https://github.com/opendatalab/MinerU/blob/mineru-4.1.3-released/mineru/doclib/telemetry/service.py)。

4.1 使用惰性的 `get_config()`，不再提供模块级 `mineru.config.config`；解析、`/ready` 和持久执行配置读取须共同适配。公开 `ParseResult` 也不再导出 `model_output.json`。本服务保留旧诊断参数的调用签名，dump 请求会警告该原始诊断不可用，仍保存 MiddleJson、内容列表和图片；不能从 MiddleJson 伪造同名原始模型文件。依据见 [配置源码](https://github.com/opendatalab/MinerU/blob/mineru-4.1.3-released/mineru/config.py)及 [ParseResult](https://github.com/opendatalab/MinerU/blob/mineru-4.1.3-released/mineru/parser/base.py)。

4.0.12 修复原生 PDF 的中日韩标点与空格处理、版面分类阈值及 Torch/ONNX 过滤一致性，并通过 DocVortex 保存 DOCX/PPTX 表格中的富文本链接；mineru-vl-utils 2.0.7 在内容裁剪和识别前抑制同类型、同角度的重复布局块。解析内容与块数量可能变化，升级须按同一源文件检查正文、表格、页码和图片。版本依据见 [MinerU 4.0.12](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.0.12-released)及 [mineru-vl-utils 2.0.7](https://github.com/opendatalab/mineru-vl-utils/releases/tag/mineru_vl_utils-2.0.7-released)。

相对 4.0.7，DocVortex 0.5 系列改进原生 PDF 处理；MinerU 修复英文词间空格、改善并发渲染，并移除 OpenCV 直接依赖。上游 DocVortex 性能数据不代表本项目含模型推理的端到端提升，需按相同文件、档位和并发做实测。ONNX 会话在没有显式线程设置时读取 `MINERU_INTRA_OP_NUM_THREADS` / `MINERU_INTER_OP_NUM_THREADS`，上游最终回退为 4/1；本项目部署模板显式使用 16/1。资产文件名由 SDK 保存后的引用决定，不能依赖旧哈希命名；升级须验证真实图片可解码、分辨率和下游视觉筛选。变更依据见 [MinerU 4.0.8](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.0.8-released)、[4.0.9](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.0.9-released)、[4.0.11 发行说明](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.0.11-released)及 [DocVortex 性能说明](https://github.com/myhloli/DocVortex#pdf-performance)。

## Python 版本选择

更换 Python 可能改善部分 CPU 工作，但模型推理、网络或磁盘占主要耗时时，端到端收益可能很小。用相同 PDF、档位、模型、并发和预热条件分别测量；不能把调度优化收益归因于 Python 升级。

迁移前确认所有依赖有兼容的 wheel，并专项验证 multiprocessing 的启动方式、嵌套渲染池、文件锁和退出清理。不要替换系统 Python；不要移动正在运行的虚拟环境。Python 版本范围和 `.python-version` 应与锁文件及验证结果同步更新。

性能测量方法见[调优指南](performance-tuning.md)；升级前的依赖快照与已完成评估由 Git 历史追溯，不作为安装依据。

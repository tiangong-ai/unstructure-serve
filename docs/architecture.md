---
lastReviewedAt: 2026-12-23
lastReviewedCommit: 28c2c8587ffebf17ff9a934cef1d55eb463f0b81
docType: architecture
scope: repo
status: current
authoritative: true
owner: unstructure-serve
language: zh-CN
whenToUse: "When changing service responsibilities, process boundaries or coordination."
whenToUpdate: "When parsing, scheduling, persistence or vision routing boundaries change."
checkPaths:
  - src/services/**
  - src/utils/**
  - src/main.py
---

# 架构与目录约定

独立实验入口见 [cluster](cluster.md)。`src/cluster/api.py` 用请求级 ContextVar 绑定调用方，`queue.py` 通过 Redis 管理窗口、归属、代次和回执，`dispatch.py` 将原件转发给就绪节点。节点继续使用原 Celery、本地检查点和结果目录。网关流式代理原节点结果。默认服务不启动网关或调度器。

本文件供开发维护使用，不经文档 API 提供。系统按 HTTP 接入、任务编排、解析适配、模型推理和资产存储分层；同一份文档保持完整解析，不按单页拆成独立任务。

## 请求与资源边界

```mermaid
flowchart LR
  Client --> API[Gunicorn / Uvicorn / FastAPI]
  API --> Upload[分块落盘]
  Upload --> Sync[同步 scheduler 子进程]
  Upload --> Queue[本节点 Redis 公共解析队列]
  Queue --> Worker[公共解析 worker]
  Sync --> Slots[主机共享解析槽]
  Worker --> Slots
  Slots --> Parser[MinerU CPU ONNX + Docker VLM]
  Parser --> Assets[内容 / 页码 / 图片资产]
  Assets --> SyncResult[同步组装返回]
  Assets --> Handoff[异步检查点及交接]
  Handoff --> Followup[普通后续或 two-stage 分发识别汇总]
  Followup --> Result[持久结果 JSON / TXT]
```

- Router 负责字段、鉴权后的请求编排与 HTTP 合同。阻塞 I/O 经线程池执行；不是给每个同步函数加 async 就能非阻塞。
- `upload_io.py` 以 1 MiB 缓冲复制 Starlette 已接收的 UploadFile，避免第二份整文件内存副本。它不是在 multipart 接收前限流，也不构成文件体积上限。
- `gpu_scheduler.py` 为同步/普通任务提供独立解析子进程、hard timeout 和进程组收尾，持久 parse 也复用其隔离调用。子进程先发送完整成功/失败结果，再关闭本任务已加载的 MinerU VLM runtime 和 DocVortex 渲染池；两项清理独立执行，避免 SDK 的异步客户端延迟到解释器线程池关闭后才释放。MinerU 4.1.3 的空闲 runtime 退出修复不替代该主动清理顺序。清理失败或阻塞仍由原退出窗口与任务进程组回收处理，不改写已发送结果。Future 用异步包装等待；HTTP 超时后先保留源文件，任务结束再删除。
- `parse_capacity.py` 在所有本机解析入口共享 Linux 文件锁容量。API worker 数量只改变 HTTP 容量；缺省解析上限仍为 3。不同机器/不共享锁目录的容器不受同一上限约束。
- `content_projection.py` 统一 V1 内容到旧业务块的投影与文本组合；同步图片和 two-stage 通过各自的图片解析回调保留增强/筛选差异，调度器保持普通与科研入口的当前行为。它不负责 HTTP null 策略或任务状态。
- `mineru_service_full.py` 是上游 SDK 适配层，保存资产后归一化业务字段、页码、阅读顺序与 checkbox；若解析为零块，仅在所选 PDF 页文本层明显非空时拒绝该结果，防止失败检查点被当成成功。新 MinerU 输出变化优先在此吸收。
- 适配层统一 CPU ONNX 策略：先以 `.env` 补充已有进程环境，再为缺失值设置 onnx/cpu；`get_mineru_config()` 惰性读取并校验 SDK 配置。所有档位在解析器执行前经过此检查，`/ready` 和持久 profile 使用同一入口；`/ready` 同时核对 `MinerU-4_models_onnx` 必需本地小模型文件存在且非空，缺失返回 503 且不泄露目录路径。显式 gpu/auto/torch 或提前缓存的非 CPU SDK 配置会被拒绝；不改写上游配置对象，不执行设备自动探测或小模型混合调度。大模型仍通过独立 vLLM 服务使用 GPU。
- 公开 `ParseResult.save()` 保存 MiddleJson、渲染结果与图片资产，已经没有原始 `model_output.json`。旧 dump 参数仍可调用并给出不可用警告，log 参数控制结构化产物的 debug 日志；不能通过伪造原始诊断或跳过资产保存来维持旧行为。
- Office 与图片转换的执行位置不同：同步在解析前转换，三个持久异步入口均在隔离的 parse 阶段转换；图中为逻辑阶段，不能据此推定提交耗时。上传入口在写盘/入队前只读前 4 KiB 校验扩展名与文件头魔数，不匹配或空文件直接返回 400；图片按 EXIF 转正、透明通道铺白并转为 96 DPI（长边不超 1684 pt）PDF 后送入 MinerU。隔离解析进程保留 `InvalidInput` 分类，便于网关区分客户端坏输入与节点故障。
- Office 字体由转换子进程读取。带嵌入字体的 DOCX/DOCM 正文至少含 128 个基本或扩展 A 区汉字时，按汉字逐字计数，取 PDF 与原稿各字出现次数的较小值之和除以原稿汉字总数。低于 85% 在独立目录和 profile 中取消字体引用重试一次，仍低于阈值就拒绝送往 MinerU。检查的单个 XML 部件上限为 32 MiB，重试 ZIP 解压总量上限为 512 MiB。阈值只筛查严重漏字，隐藏文本、重复页眉和文本框会影响判断。
- 三个异步入口把 `job_id/generation` 投入本节点的 `queue_parse_shared`，由 `shared_parse_app` 的 solo worker 执行 `shared_parse.parse_document`。Redis 用两档优先级，`urgent=0`、`normal=9`。每个 worker 并发 1、prefetch 1，解析 late ack。优先级以空闲 worker 领取消息为准，已领取的工作不会被中断。同步解析仍直接竞争文件锁，严格顺序测试应隔离同步流量；不同节点各自使用 broker/DB 和本地持久目录。
- 公共解析生成 manifest 后按 mode 交接，普通后续组装或增强，two-stage 执行 dispatch/vision/merge。新后续任务必须验证并使用已有解析检查点，缺失或无效即失败，恢复重新通过公共队列。队列仅传任务与图片引用。two-stage 默认每波 32 张缺失图片，用 chord 触发下一波，任务内不等待其他 Celery 任务。独立图片模型的并发与解析槽位分开。
- 首次发布与后续交接单独记账。当前代的后续交接用 `pending/uncertain/published`，接收方可以确认交接，解析 worker 不等待后续结果。重复消息依靠代次、阶段锁和完成检查点处理。交接重试耗尽后，任务保持 STARTED，handoff 为 uncertain。初次发布前为任务及代次在本机任务目录的 `.handoffs` 持久化索引。交接恢复进程仅检查此索引，对首次发布已确认、当前代已进入 STARTED、有有效检查点且后续未确认的任务补同代交接。resume 后的新代应先从公共队列领取，仍处于 PENDING 时不依据保留的旧检查点提前交接。它不会扫描历史任务、重新解析或重发首次发布未确认的任务。也可用 `manage_jobs recover` 人工恢复同代，或在确需重新运行阶段时用 `resume` 提升代次。
- `job_store.py` 管理输入身份、文件锁、原子完成标记及过期墓碑；`durable_pipeline.py` 管理整本解析/逐图检查点和执行配置摘要，其中包括 SDK/DocVortex 版本、小模型后端和 ONNX 设备。`job_submission.py` 负责保存后发布，HTTP 发布结果不明也保留已知 ID；`job_router.py` 提供轻量状态、流式结果和显式恢复。新代次拒绝旧消息写入，恢复不删除已完成阶段。升级 SDK 后的 CPU 配置不等于旧 profile 兼容，4.1.4 应用检查点不能直接在 4.2.3 环境 resume，旧任务需要其原版本环境或明确重新提交。
- vLLM 图片调用通过 `vision_capacity.py` 共用本机端点容量、轮换与故障冷却；不同 API/worker 的线程窗口不能绕过相同端点的共享上限。配置及锁目录必须一致；跨主机仍需独立协调设计。
- 图片客户端将连接/TLS 与模型读写预算分开，连接异常、临时服务错误或普通图片清理后无可用事实会尝试其他端点；故障端点冷却后通过跨进程独占的半开推理租约恢复，普通图片只有清理后仍有内容才重新开放并发。原生 DOCX 严格 OCR 保留逐字内容，不用普通图片清理预检；新故障会使旧成功失效，探测进程退出自动释放租约。最终失败仅为无可用图片内容时，业务层在该图位置输出 `[图片内容无法识别]` 并继续处理；备选耗尽后的连接、超时、截断、请求及资产错误仍向任务传播，不以原文伪装视觉结果；400 等请求错误不切换。超时配置见[调优指南](performance-tuning.md)。

主动健康检查由独立 `vision-health-monitor` 进程执行，使用同目录 leader 文件锁，避免每个 API/worker 重复轮询。健康状态与容量状态共享；新鲜离线/缺少目标模型记录阻止分配，过期记录回退业务熔断和半开恢复。健康 GET 成功不能解除推理熔断。状态只经本地维护命令查看，不新增 HTTP 接口；API `/ready` 的 MinerU 检查范围不变。

provider 选择层区分“无可调用配置”和“已配置但推理失败”。后一种向任务传播异常类型链，例如 RuntimeError → APITimeoutError，不附带上游正文或凭据，也不误导为必须更换 key。此诊断不改变重试、失败状态、图片标记和阶段恢复规则。

## 目录

| 路径 | 责任 |
| --- | --- |
| `README.md` / `AGENTS.md` | 人类入口 / 代理修改规则 |
| `docs/` | 当前专题文档；仅 AI 指南被路由显式读取 |
| `deploy/manage.sh` | 本项目组件的启动、停止、重启和状态入口 |
| `deploy/pm2/` | 稳定进程名、队列、退出窗口；cjs 根据配置文件位置解析项目目录 |
| `deploy/gunicorn.conf.py` | HTTP worker、超时、回收；从进程环境/.env 读取 |
| `deploy/mineru-vllm/` | Dockerfile、Compose 拓扑和前台启动器 |
| `src/routers/` | HTTP 合同 |
| `src/services/` | 调度、解析、图片模型、资产及任务编排 |
| `src/utils/` | 文件转换、输入边界、上传、文本与响应辅助 |
| `src/scripts/` | 批量客户端和压测工具 |
| `tests/` | 单元/合同/生命周期及显式启用的真实模型回归 |
| `input/` / `output/` / `.secrets/` | 私有输入、实验与凭证，不提交 |

## 修改与验证

先为可观察的错误写失败测试，再修改实现。常规测试可隔离 GPU/Redis，但必须明确测试边界；解析质量通过 input 真实 PDF 验证，不能用替身代表实测。部署变更同时检查工作目录、队列消费者、信号传递、重启恢复和在途文件生命周期。重要里程碑审查暂存内容并独立提交，不将日志、凭证或原始文档加入提交。

PM2 负责进程恢复，Gunicorn 管理 API 子进程，Docker 内 vLLM 管理模型副本。三者层次不同；增加 HTTP worker 不等于扩容模型。API 不 preload 已初始化的调度器/客户端。模型、Python 和依赖升级分别记录版本与恢复方法。

统一批量 CLI 进度日志写入 stderr，汇总 JSON 写入 stdout，文件日志由调用方重定向。兼容 two-stage 脚本默认日志才位于 output/logs，可用 TWO_STAGE_LOG_FILE 覆盖。批量任务的有界在途和 ID 持久化规则见[批量指南](batch-processing.md)。

## 批量客户端边界

`src/scripts/batch_parse.py` 负责 CLI 配置、文件扫描、HTTPX 流式上传及三个异步接口的字段适配；`batch_runner.py` 负责共享滚动窗口、原子落盘和任务恢复。`two_stage_enqueue.py` 为兼容入口，保持旧请求身份与 pickle 目录格式。统一客户端只通过公开 HTTP API，不直接调用 Celery 或读取服务端任务目录。

新输出目录以批次身份区分工作流，结果/输入摘要防止错误跳过。客户端并发只约束自身，不能替代服务端跨调用者准入、长任务执行隔离、消息幂等或按页断点恢复。详见[统一批量说明](batch-processing.md)。

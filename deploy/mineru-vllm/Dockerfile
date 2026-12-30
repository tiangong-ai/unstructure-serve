# MinerU 4.5's CUDA 13.2 / Blackwell & Ada serving base (vLLM 0.35.0, Model Runner V2).
ARG VLLM_IMAGE=vllm/vllm-openai:v0.35.0
FROM ${VLLM_IMAGE}
ARG VLLM_VERSION=0.35.0
ARG MINERU_VERSION=4.5.7
ARG DOCVORTEX_VERSION=0.11.3
ARG MINERU_VL_UTILS_VERSION=2.1.2

# Reuse the base image's vLLM/Torch/FlashInfer/FastAPI stack; pin only the MinerU serving packages.
RUN uv pip install --system --no-cache --no-upgrade \
    "mineru==${MINERU_VERSION}" \
    "docvortex==${DOCVORTEX_VERSION}" \
    "mineru-vl-utils==${MINERU_VL_UTILS_VERSION}" \
    && python3 -c "from importlib.metadata import version; assert version('mineru') == '${MINERU_VERSION}'; assert version('docvortex') == '${DOCVORTEX_VERSION}'; assert version('mineru-vl-utils') == '${MINERU_VL_UTILS_VERSION}'; assert version('vllm') == '${VLLM_VERSION}'; from mineru_vl_utils import MinerULogitsProcessor; print(MinerULogitsProcessor)"

ENV MINERU_HOME=/opt/mineru \
    MINERU_MODEL_SOURCE=modelscope \
    MINERU_MODEL_SMALL_BACKEND=onnx \
    MINERU_MODEL_ONNX_DEVICE=cpu \
    MINERU_TELEMETRY_DISABLED=1 \
    MINERU_MODEL_VLM_ENGINE=vllm

ENTRYPOINT ["mineru-kit", "vlm-server", "--engine", "vllm"]
CMD ["--host", "0.0.0.0", "--port", "30000", "--served-model-name", "mineru4"]

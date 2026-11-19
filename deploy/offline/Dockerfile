# 선택 사항: Docker 로 배포할 때. 인터넷이 되는 빌드 머신에서 번들 폴더를 컨텍스트로 빌드한 뒤
#   docker build -t joseon-ai:d422ba2 -f scripts/Dockerfile .
#   docker save joseon-ai:d422ba2 | gzip > joseon-ai-d422ba2.tar.gz      (폐쇄망으로 반입)
#   docker load < joseon-ai-d422ba2.tar.gz
#   docker run -d --gpus '"device=0"' -p 8077:8077 --env-file joseon-ai.env \
#       -v /opt/joseon-ai/models:/models:ro -v /opt/joseon-ai/outputs:/app/outputs joseon-ai:d422ba2
# 모델(34GB)은 이미지에 넣지 않고 볼륨으로 붙인다(번들 models/hf → /models). 폐쇄망 호스트에는
# NVIDIA 드라이버(>=525)와 nvidia-container-toolkit 이 있어야 한다. 13번 서버에서는 Docker 권한이 없어 빌드 미검증.
FROM nvidia/cuda:12.1.1-runtime-ubuntu22.04
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PYTHONNOUSERSITE=1 \
    HF_HOME=/models HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
WORKDIR /opt
COPY python/cpython-3.12.*-install_only.tar.gz /tmp/python.tar.gz
RUN tar xzf /tmp/python.tar.gz -C /opt && rm /tmp/python.tar.gz
COPY wheels /tmp/wheels
RUN /opt/python/bin/python3 -m pip install --no-index --find-links /tmp/wheels -r /tmp/wheels/requirements-install.txt && rm -rf /tmp/wheels
COPY app/joseon-ai-*.tar.gz /tmp/app.tar.gz
RUN mkdir -p /app && tar xzf /tmp/app.tar.gz -C /app --strip-components=1 && rm /tmp/app.tar.gz
WORKDIR /app
EXPOSE 8077
CMD ["/opt/python/bin/python3", "-m", "uvicorn", "src.inference.generation_api:api", "--host", "0.0.0.0", "--port", "8077", "--workers", "1"]

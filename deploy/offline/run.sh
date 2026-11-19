#!/bin/bash
# API 서버 실행(폐쇄망). 설치 위치에서 실행. 환경 변수는 같은 폴더의 joseon-ai.env 에서 읽는다.
set -euo pipefail
export PYTHONNOUSERSITE=1   # 계정의 ~/.local 패키지를 섞어 쓰지 않는다(번들 패키지만 사용)
DEST=$(cd "$(dirname "$0")" && pwd)
set -a; . "$DEST/joseon-ai.env"; set +a
# Hugging Face 를 절대 네트워크로 찾지 않게 한다. 모델은 $DEST/models(HF 캐시 구조)에서만 읽는다.
export HF_HOME="$DEST/models" HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1
cd "$DEST/joseon-ai"
mkdir -p outputs
exec "$DEST/python/bin/python3" -m uvicorn src.inference.generation_api:api --host "${JOSEON_HOST:-0.0.0.0}" --port "${JOSEON_PORT:-8077}" --workers 1

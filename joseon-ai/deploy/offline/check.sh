#!/bin/bash
# 설치 점검: /health 가 ok 가 될 때까지 기다린 뒤 샘플 얼굴로 초례 신랑 1장을 생성해 outputs/ 에 저장한다.
#   ./check.sh            (서버가 이미 떠 있을 때)
set -euo pipefail
export PYTHONNOUSERSITE=1   # 계정의 ~/.local 패키지를 섞어 쓰지 않는다(번들 패키지만 사용)
DEST=$(cd "$(dirname "$0")" && pwd)
set -a; . "$DEST/joseon-ai.env"; set +a
PORT=${JOSEON_PORT:-8077}
for i in $(seq 1 90); do
  h=$(curl -s -m 3 "http://127.0.0.1:$PORT/health" || true)
  echo "$(date +%H:%M:%S) $h"
  case "$h" in *'"status":"ok"'*) break;; esac
  sleep 10
done
"$DEST/python/bin/python3" "$DEST/check_generate.py" "http://127.0.0.1:$PORT" "$DEST/sample_face.jpg" "$DEST/joseon-ai/outputs/check_$(date +%Y%m%d_%H%M%S).png" "${JOSEON_API_KEYS%%,*}"

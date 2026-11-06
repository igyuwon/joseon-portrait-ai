#!/bin/bash
# 폐쇄망 설치 스크립트. 번들 폴더(이 파일이 있는 곳의 상위)에서 실행하며 인터넷이 필요 없다.
#   bash scripts/install.sh [설치 위치]        기본 설치 위치: /opt/joseon-ai
#   MODELS=link bash scripts/install.sh ...   모델(34GB)을 복사하지 않고 번들 폴더를 링크로 가리킴
# 결과: <설치 위치>/python (CPython 3.12 + 패키지), /joseon-ai (코드), /models (HF 캐시), joseon-ai.env, run.sh, check.sh
set -euo pipefail
export PYTHONNOUSERSITE=1   # 계정의 ~/.local 패키지를 섞어 쓰지 않는다(번들 패키지만 사용)
ROOT=$(cd "$(dirname "$0")/.." && pwd)
DEST=${1:-/opt/joseon-ai}
echo "[1/5] 파이썬 → $DEST/python"
mkdir -p "$DEST"
tar xzf "$ROOT"/python/cpython-3.12.*-install_only.tar.gz -C "$DEST"
PY="$DEST/python/bin/python3"
"$PY" -V
echo "[2/5] 패키지 설치(오프라인, 번들 wheels/)"
"$PY" -m pip install --no-index --find-links "$ROOT/wheels" -r "$ROOT/wheels/requirements-install.txt" --quiet
"$PY" -c "import torch, diffusers, transformers, cv2; print('torch', torch.__version__, 'cuda', torch.version.cuda, 'diffusers', diffusers.__version__, 'transformers', transformers.__version__, 'cv2', cv2.__version__)"
echo "[3/5] 코드 → $DEST/joseon-ai"
rm -rf "$DEST/joseon-ai"
tar xzf "$ROOT"/app/joseon-ai-*.tar.gz -C "$DEST"
cp "$ROOT/app/COMMIT.txt" "$DEST/joseon-ai/COMMIT.txt"
cp "$ROOT/app/sample_face.jpg" "$DEST/sample_face.jpg"      # check.sh 가 쓰는 점검용 얼굴 사진
echo "[4/5] 모델 → $DEST/models (HF 캐시 구조)"
if [ "${MODELS:-copy}" = "link" ]; then
  rm -rf "$DEST/models"; ln -sfn "$ROOT/models/hf" "$DEST/models"
else
  mkdir -p "$DEST/models"; rsync -a --info=progress2 "$ROOT/models/hf/" "$DEST/models/"
fi
echo "[5/5] 실행 파일·환경 파일"
cp "$ROOT/scripts/run.sh" "$ROOT/scripts/check.sh" "$ROOT/scripts/check_generate.py" "$DEST/"
chmod +x "$DEST/run.sh" "$DEST/check.sh"
if [ ! -f "$DEST/joseon-ai.env" ]; then cp "$ROOT/scripts/joseon-ai.env.example" "$DEST/joseon-ai.env"; echo "  환경 파일 생성: $DEST/joseon-ai.env  ← JOSEON_API_KEYS 를 반드시 바꿀 것"; fi
sed "s|__DEST__|$DEST|g" "$ROOT/scripts/joseon-ai.service" > "$DEST/joseon-ai.service"
mkdir -p "$DEST/joseon-ai/outputs"
echo "설치 완료. 다음: $DEST/joseon-ai.env 편집 → $DEST/run.sh 실행(또는 systemd 등록) → $DEST/check.sh 로 점검"

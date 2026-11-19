#!/bin/bash
# 폐쇄망 반입 번들 만들기(인터넷이 되는 13번 서버에서 실행). 결과: <번들 폴더>/{models,wheels,python,app,scripts}
#   bash deploy/offline/make_bundle.sh /home/kevin/culture/폐쇄망_bundle/joseon-ai-offline-$(date +%F)
# 기본 설정값(시드)은 joseon-ai.env.example 에 있다. 2차(2026-11-10-v2)부터 JOSEON_SEED=1024. Stage 0 는 2026-11-16 코드에서 삭제(JOSEON_STAGE0 설정 없음).
# 전제: 이 저장소의 .venv 에 운영 패키지가 설치돼 있고, ~/.cache/huggingface 에 아래 세 모델이 받아져 있다.
set -euo pipefail
B=${1:?번들 폴더}; REPO=$(cd "$(dirname "$0")/../.." && pwd); V=$REPO/.venv/bin; H=${HF_HOME:-$HOME/.cache/huggingface}/hub
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261026/cpython-3.12.16%2B20261026-x86_64-unknown-linux-gnu-install_only.tar.gz"
DIFFUSERS_COMMIT=d30c748f5f5d0925a5af14dc0e6a6de983025e63   # .venv 의 diffusers 0.41.0.dev0 (PyPI 미배포)
mkdir -p "$B"/{models/hf/hub,wheels,python,app,scripts}

echo "[1/6] 모델(HF 캐시 구조 그대로, 심볼릭 링크는 실제 파일로)"
copy() { r=$1; c=$2; shift 2; mkdir -p "$B/models/hf/hub/$r/refs" "$B/models/hf/hub/$r/snapshots/$c"; printf '%s' "$c" > "$B/models/hf/hub/$r/refs/main"
         rsync -aL --info=progress2 "$@" "$H/$r/snapshots/$c/" "$B/models/hf/hub/$r/snapshots/$c/"; }
copy models--Qwen--Qwen-Image-Edit-2509 "$(cat "$H/models--Qwen--Qwen-Image-Edit-2509/refs/main")"          # text_encoder·vae·tokenizer·processor·scheduler (transformer 는 config 만)
copy models--unsloth--Qwen-Image-Edit-2509-GGUF "$(cat "$H/models--unsloth--Qwen-Image-Edit-2509-GGUF/refs/main")"   # qwen-image-edit-2509-Q6_K.gguf
copy models--lightx2v--Qwen-Image-Lightning "$(cat "$H/models--lightx2v--Qwen-Image-Lightning/refs/main")" --exclude='*8steps*'

echo "[2/6] 파이썬 휠(.venv 와 같은 버전으로 고정)"
cp "$REPO/deploy/offline/requirements-download.txt" "$REPO/deploy/offline/requirements-install.txt" "$B/wheels/"
C="$REPO/deploy/offline/constraints.txt"   # 간접 의존 패키지까지 전부 버전 고정(내려받는 날짜에 따라 번들이 달라지지 않게)
"$V/pip" download -d "$B/wheels" -r "$B/wheels/requirements-download.txt" -c "$C" --prefer-binary --extra-index-url https://download.pytorch.org/whl/cu121
"$V/pip" download -d "$B/wheels" -c "$C" --prefer-binary --extra-index-url https://download.pytorch.org/whl/cu121 "diffusers @ git+https://github.com/huggingface/diffusers.git@$DIFFUSERS_COMMIT"
rm -f "$B"/wheels/diffusers-*.zip
# 고정 목록보다 새 버전이 섞여 들어오면(의존성 해석) 지운다 — 설치 때 고정 버전이 선택되지만 목록을 깔끔히 유지
if ls "$B"/wheels/diffusers-*.whl >/dev/null 2>&1; then :; else "$V/pip" wheel --no-deps -w "$B/wheels" "diffusers @ git+https://github.com/huggingface/diffusers.git@$DIFFUSERS_COMMIT"; fi

echo "[3/6] 독립 실행형 CPython 3.12"
curl -L -sf -o "$B/python/$(basename "${PY_URL//%2B/+}")" "$PY_URL"

echo "[4/6] 코드(git HEAD): API 운영 코드(src/config·inference·utils)와 코드가 참조하는 assets 파일(프리셋 이미지, 얼굴 검출 모델)만 (src/experiments 제외)"
SHA=$(git -C "$REPO" rev-parse --short HEAD)
ASSETS=$(grep -hoE '"[a-z_]+\.(png|jpg)"' "$REPO/src/inference/preset_registry.py" | tr -d '"' | sort -u | sed 's|^|assets/|')
# shellcheck disable=SC2086
git -C "$REPO" archive --format=tar.gz --prefix=joseon-ai/ -o "$B/app/joseon-ai-$SHA.tar.gz" HEAD src/__init__.py src/config src/inference src/utils assets/models $ASSETS
git -C "$REPO" log -1 --format='%H %ci %s' HEAD > "$B/app/COMMIT.txt"
cp "$REPO/assets/faces/kevin.jpg" "$B/app/sample_face.jpg"      # 점검용 얼굴(git 미추적 파일이라 따로 넣는다)

echo "[5/6] 설치 스크립트·안내"
cp "$REPO"/deploy/offline/{install.sh,run.sh,check.sh,check_generate.py,joseon-ai.env.example,joseon-ai.service} "$B/scripts/"
cp "$REPO/deploy/offline/README.md" "$B/README.md"
# 의존성 해석으로 고정 목록과 다른 버전이 같이 내려온 휠은 지운다(설치 목록의 버전만 남김)
"$REPO/deploy/offline/prune_wheels.py" "$B/wheels"
echo "[6/6] 체크섬"
( cd "$B" && find README.md app python wheels scripts models -type f -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
du -sh "$B"/*; echo "완료: $B"

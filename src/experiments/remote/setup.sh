#!/bin/bash
# 외부 GPU 서버에서 한 번 실행: 환경 점검 → 파이썬 3.12 가상환경 → 13번 서버와 같은 버전의 패키지 → 모델 내려받기.
#   bash setup.sh
# 인터넷이 필요하다(PyPI, download.pytorch.org, github.com, huggingface.co). sudo는 쓰지 않는다.
# 모델(약 34GB)은 HF_HOME(기본 ~/.cache/huggingface)에 받는다. 홈 디스크가 작으면 HF_HOME=/큰디스크/hf bash setup.sh
set -euo pipefail
cd "$(dirname "$0")"; KIT=$(pwd)
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261026/cpython-3.12.16%2B20261026-x86_64-unknown-linux-gnu-install_only.tar.gz"
DIFFUSERS_COMMIT=d30c748f5f5d0925a5af14dc0e6a6de983025e63   # 13번 서버 .venv 의 diffusers 0.41.0.dev0 (PyPI 미배포)

echo "[1/4] 환경 점검"
nvidia-smi --query-gpu=index,name,memory.total,memory.used,driver_version --format=csv
echo "  → torch 2.5.1+cu121 은 NVIDIA 드라이버 525.60 이상이 필요하다."
free -g | sed -n 1,2p
echo "  → RAM은 64GB 이상 권장(CPU 오프로드 시 모델 약 46GB가 RAM에 올라간다)."
HF=${HF_HOME:-$HOME/.cache/huggingface}; mkdir -p "$HF"
df -h "$KIT" "$HF" | awk 'NR==1 || !seen[$0]++'
echo "  → 가상환경 약 7GB($KIT), 모델 약 34GB($HF)가 필요하다."

echo "[2/4] 파이썬 3.12 가상환경"
if [ ! -x .venv/bin/python ]; then
  if command -v python3.12 >/dev/null && python3.12 -m venv .venv 2>/dev/null; then :
  else
    # 시스템에 3.12(또는 venv 모듈)가 없으면 독립 실행형 CPython을 이 폴더 안에 받는다.
    rm -rf .venv python; mkdir -p python
    curl -L -sf "$PY_URL" | tar -xz -C python --strip-components=1
    python/bin/python3.12 -m venv .venv
  fi
fi
.venv/bin/python -V

echo "[3/4] 패키지(버전 고정)"
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements-download.txt -c constraints.txt \
  --extra-index-url https://download.pytorch.org/whl/cu121
.venv/bin/pip install -q -c constraints.txt \
  "diffusers @ https://github.com/huggingface/diffusers/archive/$DIFFUSERS_COMMIT.zip"
.venv/bin/python -c "
import torch, diffusers, transformers, cv2
print('torch', torch.__version__, '| diffusers', diffusers.__version__, '| transformers', transformers.__version__, '| cv2', cv2.__version__)
assert torch.cuda.is_available(), 'CUDA를 쓸 수 없습니다(드라이버 확인)'
for i in range(torch.cuda.device_count()):
    p = torch.cuda.get_device_properties(i); print('GPU', i, p.name, round(p.total_memory / 2**30, 1), 'GB')
"

echo "[4/4] 모델 내려받기(약 34GB, 이미 있으면 건너뜀)"
.venv/bin/python - <<'EOF'
from huggingface_hub import hf_hub_download, snapshot_download

# 코드가 쓰는 것만 받는다: 텍스트 인코더·VAE·토크나이저(원본 트랜스포머 40GB는 제외), 트랜스포머 Q6_K, 4스텝 LoRA.
snapshot_download("Qwen/Qwen-Image-Edit-2509",
                  ignore_patterns=["transformer/*.safetensors", "*.md", "*.png", "*.jpg"])
hf_hub_download("unsloth/Qwen-Image-Edit-2509-GGUF", "qwen-image-edit-2509-Q6_K.gguf")
hf_hub_download("lightx2v/Qwen-Image-Lightning",
                "Qwen-Image-Edit-2509/Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors")
print("모델 준비 완료")
EOF
ls assets/faces 2>/dev/null | sed 's/^/  얼굴 사진: /' || true
[ -n "$(ls assets/faces 2>/dev/null)" ] || echo "!! assets/faces 에 얼굴 사진이 없다. joseon_probe_faces.tar.gz 를 풀거나 정면 얼굴 사진(jpg/png)을 넣을 것."
echo "설치 끝. 측정은 둘 중 하나씩 돌린다(같은 GPU를 쓰므로 동시에 돌리지 않는다)."
echo "  GPU 여러 장에 나눠 처리: nohup bash run_multi.sh > run_multi.out 2>&1 &   (진행: tail -f run_multi.out)"
echo "  배치·모델 상주:          nohup bash run.sh > run.out 2>&1 &               (진행: tail -f run.out)"

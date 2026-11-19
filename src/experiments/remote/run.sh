#!/bin/bash
# 배치·모델 상주 측정(외부 GPU 서버에서 실행). SSH가 끊겨도 돌도록 nohup 으로 띄운다.
#   nohup bash run.sh > run.out 2>&1 &      진행 확인: tail -f run.out
# 조건 세 가지를 차례로 돌린다(조건마다 모델을 새로 적재, 조건당 10~15분).
#   offload_on       : 13번 서버와 같은 방식(쓸 때만 GPU로 옮김)
#   offload_off      : 모델을 GPU에 계속 둠(JOSEON_CPU_OFFLOAD=0). VRAM 40GB 이상에서만 적재된다
#   offload_off_same : 위와 같되 모든 요청을 같은 프리셋으로(프롬프트 길이가 같아 마스크 없이 묶이는 경우)
# 바꿀 수 있는 값:  GPU=1 (GPU 번호)  SIZES=1,2,4  COUNT=4  FULL=1 (배치 8까지, 8건 — 조건당 약 30분)
#                  CONDITIONS="offload_off" (한 조건만)
# 배치가 메모리에 안 들어가면 그 크기부터 건너뛴다.
# 끝나면 results_<시각>.tar.gz 가 생긴다. 숫자와 로그만 들어 있고 생성 이미지(얼굴)는 넣지 않는다.
set -uo pipefail
cd "$(dirname "$0")"
GPU=${GPU:-0}; SIZES=${SIZES:-1,2,4}; COUNT=${COUNT:-4}
CONDITIONS=${CONDITIONS:-"offload_on offload_off offload_off_same"}
if [ -n "${FULL:-}" ]; then SIZES=1,2,4,8; COUNT=8; fi
STAMP=$(date +%Y%m%d_%H%M); R=outputs/batch_probe; mkdir -p "$R"
nvidia-smi > "$R/${STAMP}_nvidia-smi.txt" 2>&1

for cond in $CONDITIONS; do
  extra=""
  case $cond in
    offload_on) offload=1 ;;
    offload_off) offload=0 ;;
    offload_off_same) offload=0; extra="--preset CHORYE_MALE" ;;
    *) echo "모르는 조건: $cond"; continue ;;
  esac
  echo "=== $cond (GPU $GPU, 배치 $SIZES, $COUNT건) $(date +%T)"
  # shellcheck disable=SC2086
  CUDA_VISIBLE_DEVICES=$GPU JOSEON_MODE=compose JOSEON_CPU_OFFLOAD=$offload HF_HUB_DISABLE_PROGRESS_BARS=1 \
    .venv/bin/python -m src.experiments.batch_probe --sizes "$SIZES" --count "$COUNT" $extra \
    --tag "${STAMP}_$cond" > "$R/${STAMP}_$cond.log" 2>&1
  echo "종료 코드 $? — 요약:"
  cat "$R/${STAMP}_$cond/summary.md" 2>/dev/null || tail -5 "$R/${STAMP}_$cond.log"
done

# shellcheck disable=SC2046
tar -czf "results_$STAMP.tar.gz" "$R/${STAMP}_nvidia-smi.txt" "$R"/${STAMP}_*.log \
  $(ls "$R"/${STAMP}_*/metrics.jsonl "$R"/${STAMP}_*/summary.md 2>/dev/null)
echo "=== 끝 $(date +%T). 가져갈 파일: $(pwd)/results_$STAMP.tar.gz"

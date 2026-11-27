#!/bin/bash
# [pod 안] 폐쇄망 번들과 같은 모델 파일(models.sha256 31줄)을 허깅페이스에서 받아 <대상>/models/hf/hub/…에 둔다 → sha256 대조.
#   bash fetch-models-hf.sh <대상 폴더>      예: /root/lbundle      (ONLY=<정규식>: 시험용으로 일부 파일만)
# 볼륨을 건드리지 않는다(볼륨의 파일 열기·목록이 수 분씩 멈춘 일이 있어서). 목록은 이 스크립트 옆 models.sha256(번들 SHA256SUMS의 models/ 줄).
# 큰 파일은 Range 16갈래(rangefetch.py), 작은 파일은 curl. refs/main은 리비전 해시(줄바꿈 없음, 번들과 sha256 같음)를 쓴다.
# 11-27 0시 CPU pod 실측: GGUF 17.9GB 110초(16갈래)
set -uo pipefail
DST=${1:?대상 폴더}; HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$DST" && cd "$DST" || exit 1
t0=$(date +%s)
grep -E "${ONLY:-.}" "$HERE/models.sha256" > "$DST/models.sha256"
for r in $(awk '{print $2}' "$DST/models.sha256" | grep '/refs/main$'); do
  rev=$(awk '{print $2}' "$HERE/models.sha256" | grep -F "${r%/refs/main}/snapshots/" | head -1 | sed -E 's|.*/snapshots/([0-9a-f]+)/.*|\1|')
  mkdir -p "$(dirname "$r")"; printf '%s' "$rev" > "$r"
done
one() {
  f=$1; d=${f#models/hf/hub/models--}; repo=${d%%/snapshots/*}; rest=${d#*/snapshots/}; rev=${rest%%/*}; path=${rest#*/}
  url="https://huggingface.co/${repo%%--*}/${repo#*--}/resolve/$rev/$path"
  mkdir -p "$(dirname "$f")"
  if [[ $f == *.gguf || $f == *.safetensors ]]; then python3 "$HERE/$RF" "$url" "$f" 16 > /dev/null || { echo "FAIL $f"; return 1; }
  else curl -sSL --fail --retry 5 -o "$f" "$url" || { echo "FAIL $f"; return 1; }; fi
}
# RANGEFETCH_MODE=queue: 128MiB 조각 대기열 방식(rangefetch_queue.py, GPU pod 규모 미검증). 기본은 11-27 H100 시연에서 성공한 고정 16갈래
RF=rangefetch.py; [ "${RANGEFETCH_MODE:-}" = queue ] && RF=rangefetch_queue.py
export -f one; export HERE RF
awk '{print $2}' "$DST/models.sha256" | grep '/snapshots/' | xargs -P 4 -I{} bash -c 'one "$@"' _ {} || { echo "!! 모델 받기 실패"; exit 1; }
echo "  받기 $(( $(date +%s) - t0 ))초"
awk '{print $2}' "$DST/models.sha256" | xargs -P 8 -I{} sh -c 'grep "  {}$" "$0" | sha256sum -c --quiet' "$DST/models.sha256" || { echo "!! 모델 sha256 불일치"; exit 1; }
echo "  모델 받기+대조 $(( $(date +%s) - t0 ))초, 파일 $(wc -l < "$DST/models.sha256")개 ($(du -sh "$DST/models" | cut -f1))"

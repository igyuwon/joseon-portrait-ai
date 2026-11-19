#!/bin/bash
# GPU 여러 장에 요청을 나눠 처리할 때의 처리량 측정(외부 GPU 서버에서 실행).
#   nohup bash run_multi.sh > run_multi.out 2>&1 &      진행 확인: tail -f run_multi.out
# GPU마다 API 서버를 하나씩 띄운다(127.0.0.1:8101부터 — 이 서버 안에서만 접속되고 밖으로 열지 않는다.
# 모델은 GPU에 계속 올려 둔다). 그다음 서버 1대 → 2대 → 4대 … 순으로 "서버 1대당 JOBS건"을 동시에 넣고
# 전부 끝나는 시간을 잰다. 서버를 늘려도 전체 시간이 그대로면 GPU 수만큼 처리량이 느는 것이다.
# 서버 1대로는 건당 생성 시간과 생성 중 취소 뒤 지연도 잰다(모델을 GPU 한 장에 상주시킨 구성의 수치).
# 바꿀 수 있는 값:
#   GPUS="0 1"   쓸 GPU 번호(기본: 여유 VRAM이 40GB 이상인 GPU 전부)
#   JOBS=4       서버 1대당 넣을 건수
#   OFFLOAD=1    모델을 상주시키지 않는다(VRAM 24~40GB GPU용. 서버마다 RAM을 약 46GB 쓴다)
#   STUB=1       모델 없이 더미 생성기로 스크립트만 시험한다(GPU를 쓰지 않는다. GPUS="0 0" 처럼 줄 것)
# 끝나면 띄운 서버를 모두 내리고 results_multi_<시각>.tar.gz 를 만든다. 숫자와 로그만 들어 있으며
# 생성 이미지는 디스크에 저장하지 않는다.
set -o pipefail
cd "$(dirname "$0")" || exit 1
PY=.venv/bin/python; JOBS=${JOBS:-4}; BASE_PORT=${BASE_PORT:-8101}
offload=0; [ -n "${OFFLOAD:-}" ] && offload=1
stub=0; [ -n "${STUB:-}" ] && stub=1
STAMP=$(date +%Y%m%d_%H%M); R=outputs/api_probe; mkdir -p "$R"
nvidia-smi > "$R/${STAMP}_nvidia-smi.txt" 2>&1

if [ -z "${GPUS:-}" ]; then
  need=40000; [ $offload = 1 ] && need=23000
  GPUS=$(nvidia-smi --query-gpu=index,memory.total,memory.used --format=csv,noheader,nounits |
         awk -F', *' -v need=$need '$2 - $3 >= need {printf "%s ", $1}')
  echo "여유 VRAM ${need}MiB 이상인 GPU: ${GPUS:-없음}"
fi
[ -n "$GPUS" ] || { echo "!! 쓸 GPU가 없다. nvidia-smi 를 확인하고 GPUS=\"번호 …\" 로 직접 지정할 것."; exit 1; }

PIDS=(); PORTS=()
cleanup() {
  [ ${#PIDS[@]} -gt 0 ] || return 0
  for k in "${!PIDS[@]}"; do
    # 이 스크립트가 띄운 서버인지(포트까지) 확인하고 그 PID만 내린다.
    if ps -o args= -p "${PIDS[$k]}" 2>/dev/null | grep -q "generation_api:api .*--port ${PORTS[$k]}"; then
      kill "${PIDS[$k]}"
    fi
  done
  echo "서버 ${#PIDS[@]}대를 내렸다."
}
trap cleanup EXIT

health() {   # health <포트>: /health 본문을 출력하고, 모델 적재가 끝났으면 0
  $PY - "$1" <<'EOF' 2>/dev/null
import json, sys, urllib.request
try:
    body = json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/health", timeout=5))
except Exception as exc:
    try:
        body = json.loads(exc.read())
    except Exception:
        body = {}
print(json.dumps(body, ensure_ascii=False))
sys.exit(0 if body.get("model_loaded") else 1)
EOF
}

i=0
for g in $GPUS; do
  port=$((BASE_PORT + i)); log="$R/${STAMP}_server$i.log"
  echo "=== GPU $g → 서버 $i (127.0.0.1:$port) 띄우는 중 $(date +%T)"
  CUDA_VISIBLE_DEVICES=$g JOSEON_STUB_GENERATOR=$stub JOSEON_MODE=compose JOSEON_BATCH_SIZE=1 \
    JOSEON_CPU_OFFLOAD=$offload JOSEON_QUEUE_TIMEOUT_SEC=3600 JOSEON_API_KEYS= \
    HF_HUB_DISABLE_PROGRESS_BARS=1 \
    nohup $PY -m uvicorn src.inference.generation_api:api --host 127.0.0.1 --port $port --workers 1 \
    > "$log" 2>&1 &
  PIDS+=($!); PORTS+=($port)
  t0=$(date +%s)
  # 모델은 한 대씩 차례로 올린다(동시에 올리면 RAM 사용이 겹친다).
  until out=$(health $port); do
    if ! kill -0 "${PIDS[$i]}" 2>/dev/null; then
      echo "!! 서버가 뜨지 못했다. 로그 끝:"; tail -20 "$log"; exit 1
    fi
    if echo "$out" | grep -q '"status": "error"'; then
      echo "!! 모델 적재 실패: $out"
      [ $offload = 0 ] && echo "   VRAM이 모자라면 OFFLOAD=1 로 다시 실행한다."
      exit 1
    fi
    if [ $(( $(date +%s) - t0 )) -gt 1800 ]; then echo "!! 30분 안에 준비되지 않았다."; exit 1; fi
    sleep 5
  done
  echo "    준비 완료 $(( $(date +%s) - t0 ))초: $out"
  i=$((i + 1))
done
N=${#PIDS[@]}
[ "$N" -eq 1 ] && echo "서버(GPU)가 1대뿐이라 나눠 처리하는 비교는 없고 서버 1대 측정만 한다."

# 서버 수를 1, 2, 4 … 로 늘리고 마지막에 전체.
counts=""; n=1
while [ $n -lt $N ]; do counts="$counts $n"; n=$((n * 2)); done
counts="$counts $N"

for n in $counts; do
  bases=""; for k in $(seq 0 $((n - 1))); do bases="$bases,http://127.0.0.1:$((BASE_PORT + k))"; done
  tests=concurrent; [ $n -eq 1 ] && tests=seq,cancel,concurrent
  echo "=== 서버 ${n}대에 $((n * JOBS))건 동시 접수 (시험: $tests) $(date +%T)"
  $PY -m src.experiments.api_probe --bases "${bases#,}" --tag "${STAMP}_multi_n$n" --tests "$tests" \
    --concurrent $((n * JOBS)) --no-images > "$R/${STAMP}_multi_n$n.log" 2>&1
  code=$?
  echo "종료 코드 $code — 요약:"
  cat "$R/${STAMP}_multi_n$n/summary.md" 2>/dev/null || tail -5 "$R/${STAMP}_multi_n$n.log"
  if [ $code -ne 0 ]; then
    echo "!! 측정이 실패해 여기서 멈춘다."
    [ $offload = 0 ] && echo "   메모리 부족(로그의 CUDA out of memory)이면 OFFLOAD=1 로 다시 실행한다."
    break
  fi
done

# shellcheck disable=SC2086
$PY - "$R" "$STAMP" $counts <<'EOF' | tee "$R/${STAMP}_multi_summary.md"
import json, pathlib, sys

root, stamp, counts = pathlib.Path(sys.argv[1]), sys.argv[2], [int(v) for v in sys.argv[3:]]
print("# GPU 여러 장에 나눠 처리 — 요약\n")
print("| 서버(GPU) 수 | 접수 | 성공 | 전체(초) | 처리량(건/분) | 1대 대비 | 건당 생성 평균(초) |")
print("|---|---|---|---|---|---|---|")
single = None
for n in counts:
    path = root / f"{stamp}_multi_n{n}" / "results.json"
    data = json.loads(path.read_text()).get("concurrent") if path.exists() else None
    if not data:
        print(f"| {n} | 결과 없음 | | | | | |")
        continue
    rate = data["throughput_per_min"]
    if n == 1:
        single = rate
    ratio = f"{rate / single:.2f}배" if single else "-"
    print(f"| {n} | {data['count']} | {data['succeeded']} | {data['total_sec']} | {rate} | {ratio} | "
          f"{data['generation_sec_mean']} |")
print("\n서버 1대의 건당 생성 시간·취소 뒤 지연은", f"{stamp}_multi_n1/summary.md 에 있다.")
EOF

# shellcheck disable=SC2046
tar -czf "results_multi_$STAMP.tar.gz" "$R/${STAMP}_nvidia-smi.txt" "$R"/${STAMP}_*.log \
  "$R/${STAMP}_multi_summary.md" \
  $(ls "$R"/${STAMP}_multi_n*/results.json "$R"/${STAMP}_multi_n*/summary.md 2>/dev/null)
echo "=== 끝 $(date +%T). 가져갈 파일: $(pwd)/results_multi_$STAMP.tar.gz"

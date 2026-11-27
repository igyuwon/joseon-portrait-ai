#!/usr/bin/env bash
# [Mac] 네트워크 볼륨을 붙인 GPU pod를 만들고 이미지생성AI를 띄운다(설치 → 서버 기동 → /health 확인). README.md 참고.
#   ./up.sh                 기본값으로 띄움. 표준출력에 키=값 줄(POD_ID=…가 pod 생성 직후 먼저 나옴), 진행은 표준오류
#   KEEP_ON_FAIL=1 ./up.sh  실패해도 pod를 남김(원인 확인용, 시간 요금 계속)
# 종료 코드: 0 준비 완료 / 1 띄운 뒤 실패(pod 삭제함) / 2 입력·환경 오류(pod 안 만듦) / 3 재고 없음(pod 안 만듦)
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
VOLUME_ID=${VOLUME_ID:-crr2az430s}                              # 볼륨 prl-imagegen-bundle(45GB, US-GA-2). staging-20261126/README.md
DC=${DC:-US-GA-2}                                               # 볼륨과 같은 DC여야 붙는다
GPUS=${GPUS:-NVIDIA H200,NVIDIA H100 80GB HBM3}                 # 앞에서부터 재고 있는 것. 둘 다 VRAM 80GB 이상 → 모델 상주
IMAGE=${IMAGE:-runpod/pytorch:1.0.3-cu1300-torch291-ubuntu2404} # 13번 서버 dev/runpod/joseon-api.json과 같은 이미지
MIN_CUDA=${MIN_CUDA:-13.0}
DISK_GB=${DISK_GB:-30}
NAME=${NAME:-prl-imagegen-$(date +%m%d-%H%M)}
SSH_KEY=${SSH_KEY:-$HOME/.ssh/id_ed25519}                       # 공개키(.pub)를 PUBLIC_KEY로 넣는다
KC_APPKEY=${KC_APPKEY:-vision-ai-museum.runpod.app-key}         # 서버 JOSEON_API_KEYS = 9번 중계가 보내는 X-API-Key
SSH_LIMIT=${SSH_LIMIT:-900}                                     # pod 생성 → SSH 접속까지 상한(초). 이미지 받기 포함(11-27 CPU pod 실측 5분 17초)
BOOT_LIMIT=${BOOT_LIMIT:-1500}                                  # 설치+기동 상한(초)
OUT_FILE=${OUT_FILE:-}                                          # 주면 표준출력과 같은 키=값 줄을 이 파일에도 덧붙임
MODEL_SRC=${MODEL_SRC:-hf}                                      # hf(기본): 허깅페이스에서 컨테이너 디스크로 받음(DISK_GB 60 이상 자동) / volume: 볼륨의 모델을 바로 읽음
export KC_RUNPOD=${KC_RUNPOD:-vision-ai-museum.runpod.apikey}

log() { echo "[$(date '+%H:%M:%S')] $*" >&2; }
emit() { echo "$1"; [[ -n $OUT_FILE ]] && echo "$1" >>"$OUT_FILE"; return 0; }
rest() { "$HERE/rest.sh" "$@"; }                                # 마지막 줄 = HTTP 코드
body() { sed '$d'; }
code() { tail -1; }

[[ $MODEL_SRC == hf ]] && (( DISK_GB < 60 )) && DISK_GB=60      # 모델 34GB + 설치 약 8GB를 컨테이너 디스크에
[[ -n ${REHEARSAL_CPU:-} ]] && DISK_GB=20                     # 리허설 전용: CPU pod 컨테이너 디스크 상한 20GB(API 400). 모델은 REHEARSAL_ONLY로 일부만
security find-generic-password -s "$KC_APPKEY" >/dev/null 2>&1 || { log "키체인 $KC_APPKEY 없음"; exit 2; }
security find-generic-password -s "$KC_RUNPOD" >/dev/null 2>&1 || { log "키체인 $KC_RUNPOD 없음"; exit 2; }
[[ -f $SSH_KEY && -f $SSH_KEY.pub ]] || { log "SSH 키 없음: $SSH_KEY(.pub)"; exit 2; }

# ── 볼륨 확인 ──
r=$(rest GET "/v2/network-volumes/$VOLUME_ID")
[[ $(code <<<"$r") == 200 ]] || { log "볼륨 $VOLUME_ID 조회 실패: $r"; exit 2; }
vdc=$(body <<<"$r" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("dataCenter",""))')
[[ $vdc == "$DC" ]] || { log "볼륨 DC($vdc)와 DC($DC)가 다름"; exit 2; }

# ── pod 만들기: GPU 목록 앞에서부터 ──
POD="" T0=$(date +%s)
# 리허설 전용: REHEARSAL_CPU=<CPU 종류>(예 cpu3c)면 GPU 대신 그 CPU pod(vCPU REHEARSAL_VCPU, 기본 2) 하나만 만든다.
# GPU가 없어 boot.sh [3/4](nvidia-smi)에서 멈춘다. 내일 경로(이 변수 없음)는 그대로
[[ -n ${REHEARSAL_CPU:-} ]] && GPUS="cpu:$REHEARSAL_CPU"
IFS=',' read -r -a glist <<<"$GPUS"
for g in "${glist[@]}"; do
  b=$(python3 - "$g" "$NAME" "$DC" "$IMAGE" "$DISK_GB" "$MIN_CUDA" "$VOLUME_ID" "$SSH_KEY.pub" "${REHEARSAL_VCPU:-2}" <<'EOF'
import json,sys
g,name,dc,image,disk,cuda,vol,pub,vcpu=sys.argv[1:]
compute={"cpu":{"id":g[4:],"vcpuCount":int(vcpu)}} if g.startswith("cpu:") else {"gpu":{"id":g,"count":1,"minCudaVersion":cuda}}
print(json.dumps({"name":name,"cloud":"SECURE",**compute,"dataCenterIds":[dc],
  "image":image,"disk":int(disk),"ports":["8077/http","22/tcp"],"env":{"PUBLIC_KEY":open(pub).read().strip()},
  "mounts":{"network":[{"volumeId":vol,"path":"/workspace"}]}}))
EOF
)
  r=$(rest POST /v2/pods "$b")
  if [[ $(code <<<"$r") == 201 ]]; then
    read -r POD COST < <(body <<<"$r" | python3 -c 'import json,sys; j=json.load(sys.stdin); print(j["id"], j.get("cost"))')
    GPU=$g; break
  fi
  log "$g 생성 안 됨: HTTP $(code <<<"$r") $(body <<<"$r" | head -c 300)"
done
[[ -n $POD ]] || { log "${DC}에 $GPUS 재고 없음: pod를 만들지 않음"; exit 3; }
emit "POD_ID=$POD"
emit "URL=https://$POD-8077.proxy.runpod.net"
emit "GPU=$GPU"
emit "COST_PER_HR=$COST"
log "pod $POD ($GPU, \$$COST/시간) 생성. 이제부터 시간 요금"

fail() {
  log "실패: $*"
  if [[ ${KEEP_ON_FAIL:-0} == 1 ]]; then log "KEEP_ON_FAIL=1: pod $POD 남김. 끝내기: $HERE/down.sh $POD"
  else "$HERE/down.sh" "$POD" >&2 || log "!! pod 삭제 실패: $HERE/down.sh $POD 로 다시"; fi
  emit "RESULT=fail"
  exit 1
}
trap 'fail "중단 신호"' INT TERM

# ── SSH 대기 ──
SH="" SP=""
while (( $(date +%s) - T0 < SSH_LIMIT )); do
  read -r st SH SP < <(rest GET "/v2/pods/$POD" | body | python3 -c '
import json,sys
j=json.load(sys.stdin); d=(j.get("ssh") or {}).get("direct") or {}
print(j.get("status"), d.get("host",""), d.get("port",""))' 2>/dev/null)
  if [[ -n $SH ]] && ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=10 -o LogLevel=ERROR -p "$SP" "root@$SH" true 2>/dev/null; then break; fi
  SH=""; sleep 10
done
[[ -n $SH ]] || fail "SSH가 ${SSH_LIMIT}초 안에 열리지 않음(상태 $st)"
emit "SSH_SEC=$(( $(date +%s) - T0 ))"
log "SSH 열림 $(( $(date +%s) - T0 ))초: root@$SH -p $SP"

# ── 설치·기동(볼륨의 boot.sh, 앱 키는 표준입력으로) ──
SSHC=(ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=15 -o ServerAliveInterval=30 -o LogLevel=ERROR -p "$SP" "root@$SH")
t1=$(date +%s)
[[ $MODEL_SRC == volume || $MODEL_SRC == hf ]] || fail "MODEL_SRC는 volume 또는 hf"
# 설치 스크립트는 볼륨이 아니라 이 폴더에서 보낸다(볼륨의 작은 파일 열기가 멈춘 일이 있어서)
( cd "$HERE" && COPYFILE_DISABLE=1 tar czf - --no-xattrs boot.sh fetch-models-hf.sh rangefetch.py rangefetch_queue.py models.sha256 chunks.sha256 ) \
  | timeout 120 "${SSHC[@]}" 'rm -rf /root/boot && mkdir -p /root/boot && tar xzf - -C /root/boot' || fail "설치 스크립트 보내기 실패"
security find-generic-password -s "$KC_APPKEY" -w | timeout "$BOOT_LIMIT" "${SSHC[@]}" "MODEL_SRC=$MODEL_SRC${RANGEFETCH_MODE:+ RANGEFETCH_MODE=$(printf %q "$RANGEFETCH_MODE")}${REHEARSAL_ONLY:+ ONLY=$(printf %q "$REHEARSAL_ONLY")} bash /root/boot/boot.sh" >&2 || fail "boot.sh 실패(위 출력)"
emit "BOOT_SEC=$(( $(date +%s) - t1 ))"

# ── 공개 주소 확인: /health model_loaded, 키 없는 요청 401 ──
URL=https://$POD-8077.proxy.runpod.net
ok=0
for _ in $(seq 1 36); do
  h=$(curl -s -m 10 -A museum-ops/1.0 "$URL/health" || true)
  [[ $h == *'"model_loaded":true'* ]] && { ok=1; break; }
  sleep 5
done
(( ok )) || fail "공개 주소 /health가 model_loaded true가 아님: ${h:0:200}"
nk=$(curl -s -m 20 -A museum-ops/1.0 -o /dev/null -w '%{http_code}' "$URL/api/v1/generations/job_none" || true)
[[ $nk == 401 ]] || fail "키 없는 요청이 401이 아님: HTTP $nk"
trap - INT TERM
emit "READY_SEC=$(( $(date +%s) - T0 ))"
emit "RESULT=ok"
log "준비 완료: $URL (생성부터 $(( $(date +%s) - T0 ))초). 끝내기: $HERE/down.sh $POD"

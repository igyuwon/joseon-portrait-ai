#!/bin/bash
# [GPU pod 안에서 실행] 네트워크 볼륨(/workspace)에 미리 올린 묶음으로 이미지생성AI를 설치하고 띄운다.
# up.sh가 이 폴더(boot.sh, fetch-models-hf.sh, rangefetch.py, models.sha256, chunks.sha256)를 SSH로 pod의 /root/boot에 보내고 부른다.
# 앱 키는 표준입력 첫 줄로 받는다(인자·파일·화면에 남기지 않음).
#   printf '%s\n' "$KEY" | ssh root@<pod> 'bash /root/boot/boot.sh'
#   BOOT_STEPS=install  설치까지만(GPU 없는 pod에서 점검용, 키 안 받음)
#   MODEL_SRC=hf        (기본) 모델을 허깅페이스에서 컨테이너 디스크로 받음(코드·wheels 푸는 동안 같이) / volume: 볼륨의 모델을 바로 읽음
# 순서는 13번 서버 dev/runpod/up.sh [5/6]과 같다: 코드 풀기 → install.sh --bundle → server.env(0.0.0.0, 오프로드, 키) → start.sh
# 볼륨에서 읽는 것(이름을 고정해 목록 조회 없이 연다):
#   /workspace/code/synthetic_h200_20261127_142579c.tar.gz   코드(13번 dev/pack.sh)
#   /workspace/bundle-chunks/bundle.tar.part-000~022         wheels/ + python/ 를 tar로 묶어 128MB씩 나눈 것
#   /workspace/bundle/models/hf/hub/…                        MODEL_SRC=volume일 때만
# 이 볼륨은 큰 파일 읽기는 500MB/s대인데 파일 열기·목록·du 같은 메타데이터 작업이 수십 초~수 분씩 멈췄다(11-27 0시 CPU pod).
# 그래서 작은 파일을 여러 개 여는 일(wheels 76개, 스크립트, 모델 목록)은 볼륨에서 하지 않는다.
set -euo pipefail
STEPS=${BOOT_STEPS:-all}
MODEL_SRC=${MODEL_SRC:-hf}
VOL=/workspace
HERE=$(cd "$(dirname "$0")" && pwd)
LB=/root/lbundle                                   # 설치에 쓰는 번들 폴더(wheels·python은 컨테이너 디스크, models는 볼륨 링크 또는 받은 것)
say() { echo "[$(date -u '+%H:%M:%S')Z] $*"; }
KEY=""
if [ "$STEPS" = all ]; then
  IFS= read -r KEY || true
  case "$KEY" in *[!A-Za-z0-9._~+/=-]*) echo "!! 키에 허용되지 않은 문자가 있다"; exit 2 ;; esac
  [ ${#KEY} -ge 16 ] || { echo "!! 키가 16자보다 짧다(표준입력 첫 줄로 받는다)"; exit 2; }
fi
t0=$(date +%s)
CODE=${CODE:-$VOL/code/synthetic_h200_20261127_142579c.tar.gz}

rm -rf "$LB" && mkdir -p "$LB"
FPID=""
if [ "$MODEL_SRC" = hf ]; then
  say "  모델: 허깅페이스 → $LB/models (백그라운드)"
  bash "$HERE/fetch-models-hf.sh" "$LB" > /root/fetch.out 2>&1 &
  FPID=$!
else
  ln -s "$VOL/bundle/models" "$LB/models"
fi

say "[1/4] 코드 풀기, wheels·python 풀기(chunk → 컨테이너 디스크)"
cd /root && rm -rf synthetic_h200 && tar xzf "$CODE"
CH=$(awk '{print $2}' "$HERE/chunks.sha256")
( cd "$VOL/bundle-chunks" && echo "$CH" | xargs -P 8 -I{} sh -c 'grep " {}$" "$0" | sha256sum -c --quiet' "$HERE/chunks.sha256" ) \
  || { echo "!! chunk sha256 불일치"; exit 1; }
( cd "$VOL/bundle-chunks" && cat $CH ) | tar xf - -C "$LB"
say "  풀기 끝 $(( $(date +%s) - t0 ))초 (wheels $(ls "$LB/wheels" | wc -l)개)"

if [ -n "$FPID" ]; then
  wait "$FPID" || { tail -5 /root/fetch.out; exit 1; }
  tail -1 /root/fetch.out
fi

say "[2/4] 설치(install.sh --bundle $LB, 모델 $MODEL_SRC)"
cd /root/synthetic_h200
bash scripts/install.sh --bundle "$LB" > /root/install.out 2>&1 || { tail -15 /root/install.out; exit 1; }
grep -E '^\s+(torch|모델 파일|코드)' /root/install.out || true
say "  설치 끝 $(( $(date +%s) - t0 ))초"
[ "$STEPS" = install ] && { say "BOOT_STEPS=install: 여기서 끝"; exit 0; }

say "[3/4] 설정(server.env)"
VRAM=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -1 | tr -d ' \r')
OFFLOAD=0; MODE="모델 상주"
if [ "$VRAM" -lt 45000 ]; then OFFLOAD=1; MODE="오프로드(VRAM ${VRAM}MiB)"; fi
sed -i -e 's|^JOSEON_HOST=.*|JOSEON_HOST=0.0.0.0|' -e "s|^JOSEON_CPU_OFFLOAD=.*|JOSEON_CPU_OFFLOAD=$OFFLOAD|" config/server.env
# 키는 명령 인자로 넘기지 않는다(프로세스 목록에 보이지 않게): 파이썬이 표준입력으로 받아 그 줄만 바꾼다
printf '%s\n' "$KEY" | python3 -c '
import sys,re; k=sys.stdin.readline().strip(); p="config/server.env"; s=open(p).read()
s=re.sub(r"(?m)^JOSEON_API_KEYS=.*$", lambda m: "JOSEON_API_KEYS="+k, s); open(p,"w").write(s)'
chmod 600 config/server.env
say "  VRAM ${VRAM}MiB → $MODE"

say "[4/4] 서버 기동(start.sh, 모델 적재까지 대기)"
bash scripts/start.sh > /root/start.out 2>&1 || { tail -5 /root/start.out; exit 1; }
tail -1 /root/start.out
say "끝: 총 $(( $(date +%s) - t0 ))초 ($MODE)"

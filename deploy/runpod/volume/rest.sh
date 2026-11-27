#!/usr/bin/env bash
# RunPod REST v2 호출: rest.sh <METHOD> <경로(/v2/...)> [JSON 본문]. 키는 키체인에서 읽어 헤더 파일 서술자로만 넘긴다(인자·화면에 안 남음)
set -uo pipefail
KC_RUNPOD=${KC_RUNPOD:-vision-ai-museum.runpod.apikey}
m=$1 p=$2 b=${3:-}
args=(-sS -m 120 -X "$m" -H 'Content-Type: application/json' -H 'User-Agent: museum-ops/1.0' -w '\n%{http_code}')
[[ -n $b ]] && args+=(--data "$b")
security find-generic-password -s "$KC_RUNPOD" -w | sed 's/^/Authorization: Bearer /' | curl "${args[@]}" -H @- "https://api.runpod.io$p"

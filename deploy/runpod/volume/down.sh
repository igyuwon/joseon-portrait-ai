#!/usr/bin/env bash
# [Mac] pod 삭제(terminate). 볼륨은 남는다(pod 데이터 중 /workspace 밖은 지워짐).
#   ./down.sh <POD_ID>     종료 코드 0 = 삭제 확인(조회 404), 1 = 실패
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
POD=${1:?POD_ID}
r=$("$HERE/rest.sh" DELETE "/v2/pods/$POD"); c=$(tail -1 <<<"$r")
[[ $c == 204 || $c == 200 || $c == 404 ]] || { echo "삭제 요청 HTTP $c: $(sed '$d' <<<"$r" | head -c 300)"; exit 1; }
for _ in 1 2 3 4 5 6; do
  c=$("$HERE/rest.sh" GET "/v2/pods/$POD" | tail -1)
  [[ $c == 404 ]] && { echo "pod $POD 삭제 확인"; exit 0; }
  sleep 5
done
echo "pod $POD 조회가 아직 $c: 콘솔(Pods)에서 확인"; exit 1

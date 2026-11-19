#!/bin/bash
# 외부 GPU 서버용 측정 꾸러미 만들기(13번 서버에서 실행).
#   bash src/experiments/remote/make_kit.sh
# 결과(outputs/remote_probe/):
#   joseon_probe_kit.tar.gz    코드(src 전체) + 프리셋 자산 + 얼굴 검출 모델 + 설치·실행 스크립트. 얼굴 사진 없음
#   joseon_probe_faces.tar.gz  assets/faces 의 얼굴 사진만. 반출해도 되는 사진만 골라 넣으려면 FACES="kevin ben" 처럼 지정
# 커밋 여부와 상관없이 지금 작업 폴더의 파일을 그대로 담는다.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/../../.." && pwd); OUT=$REPO/outputs/remote_probe; STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
K=$STAGE/joseon_probe; mkdir -p "$K" "$OUT"

rsync -a --exclude='__pycache__' "$REPO/src" "$K/"
rsync -a --exclude='/assets/faces' --exclude='/assets/archive' --exclude='/assets/src' "$REPO/assets" "$K/"   # 코드가 쓰는 프리셋 이미지와 얼굴 검출 모델만
cp "$REPO/deploy/offline/requirements-download.txt" "$REPO/deploy/offline/constraints.txt" "$K/"
cp "$REPO/src/experiments/remote/setup.sh" "$REPO/src/experiments/remote/run.sh" "$REPO/src/experiments/remote/run_multi.sh" "$K/"
cp "$REPO/src/experiments/remote/README.md" "$K/README.md"
chmod +x "$K/setup.sh" "$K/run.sh" "$K/run_multi.sh"
tar -C "$STAGE" -czf "$OUT/joseon_probe_kit.tar.gz" joseon_probe

# 얼굴 사진은 따로 묶는다(개인정보라 반출 여부를 사람이 정한다). 풀면 joseon_probe/assets/faces/ 로 들어간다.
F=$STAGE/faces/joseon_probe/assets/faces; mkdir -p "$F"
if [ -n "${FACES:-}" ]; then for name in $FACES; do cp "$REPO/assets/faces/$name".* "$F/"; done
else cp "$REPO"/assets/faces/* "$F/"; fi
tar -C "$STAGE/faces" -czf "$OUT/joseon_probe_faces.tar.gz" joseon_probe

ls -la "$OUT"; echo "얼굴 사진 꾸러미에 든 파일:"; tar -tzf "$OUT/joseon_probe_faces.tar.gz" | grep -v '/$'

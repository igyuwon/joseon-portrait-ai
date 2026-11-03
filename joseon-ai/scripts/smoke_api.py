"""실행 중인 API에 접수 → 폴링 → PNG 저장까지 확인하는 연동 예제.

JOSEON_API_KEY 환경변수로 인증키를 전달한다. 이미지 본문·키는 출력하지 않는다.
서버 기본 설정에서는 성공 결과를 한 번만 받을 수 있으므로 즉시 저장한다.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import time
from pathlib import Path

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8077")
    parser.add_argument("--face", required=True, type=Path)
    parser.add_argument("--background", default="PALACE_COURTYARD",
                        help="background_id (명세 v0.4 표 1-8)")
    parser.add_argument("--costume", default="NAVY_ROBE_GAT",
                        help="costume_id (명세 v0.4 표 1-9)")
    parser.add_argument("--style", default="REALISTIC",
                        help="style_id (명세 v0.4 표 1-10: REALISTIC·ORIENTAL_PAINTING·ANIMATION)")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--poll-sec", type=float, default=2.0)
    parser.add_argument("--timeout-sec", type=float, default=600.0)
    args = parser.parse_args()
    if args.poll_sec <= 0 or args.timeout_sec <= 0:
        parser.error("poll-sec와 timeout-sec는 양수여야 합니다")
    mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(
        args.face.suffix.lower())
    if mime is None:
        parser.error("JPEG 또는 PNG 파일을 지정하세요")
    if args.out.exists() or args.out.with_suffix(".json").exists():
        parser.error("출력 파일이 이미 존재합니다. 다른 --out 경로를 지정하세요")
    args.out.parent.mkdir(parents=True, exist_ok=True)

    key = os.environ.get("JOSEON_API_KEY")
    headers = {"X-API-Key": key} if key else {}
    payload = {
        "background_id": args.background,
        "costume_id": args.costume,
        "style_id": args.style,
        "face_image": {"mime_type": mime,
                       "data_base64": base64.b64encode(args.face.read_bytes()).decode("ascii")},
    }
    started = time.monotonic()
    with httpx.Client(base_url=args.base_url.rstrip("/") + "/", headers=headers,
                      timeout=30.0) as client:
        response = client.post("api/v1/generations", json=payload)
        response.raise_for_status()
        accepted = response.json()
        print("접수:", json.dumps(accepted, ensure_ascii=False), flush=True)
        path = f"api/v1/generations/{accepted['job_id']}"
        previous = None
        while True:
            response = client.get(path)
            response.raise_for_status()
            body = response.json()
            status = body["status"]
            if status != previous:
                print("상태:", status, flush=True)
                previous = status
            if status not in {"QUEUED", "RUNNING", "CANCEL_REQUESTED"}:
                break
            if time.monotonic() - started >= args.timeout_sec:
                cancelled = client.delete(path)
                print(f"클라이언트 대기 시간 초과. 취소 요청 HTTP {cancelled.status_code}")
                return 1
            time.sleep(args.poll_sec)

    result = body.pop("result", None)
    body["elapsed_sec"] = round(time.monotonic() - started, 2)
    args.out.with_suffix(".json").write_text(
        json.dumps(body, ensure_ascii=False, indent=2) + "\n")
    if status != "SUCCEEDED" or result is None:
        print(f"이미지 수신 실패: {status}, 사유: {body.get('reason_code')}")
        return 1
    args.out.write_bytes(base64.b64decode(result["data_base64"], validate=True))
    print(f"저장: {args.out} ({body['elapsed_sec']}초)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

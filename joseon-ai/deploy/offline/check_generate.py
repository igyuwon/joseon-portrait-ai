"""설치 점검용 생성 1회: POST /api/v1/generations (초례 신랑, REALISTIC) → 완료까지 폴링 → PNG 저장.
사용: check_generate.py <base_url> <얼굴 사진> <저장 경로> [api_key]"""
import base64, json, sys, time, urllib.request
base, face_path, out, key = sys.argv[1], sys.argv[2], sys.argv[3], (sys.argv[4] if len(sys.argv) > 4 else "")
headers = {"Content-Type": "application/json"}
if key:
    headers["X-API-Key"] = key
def call(method, path, body=None):
    req = urllib.request.Request(base + path, data=body, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())
face = base64.b64encode(open(face_path, "rb").read()).decode()
t0 = time.monotonic()
acc = call("POST", "/api/v1/generations", json.dumps({"face_image": {"mime_type": "image/jpeg", "data_base64": face},
                                                    "background_id": "CHORYE", "costume_id": "CHORYE_MALE", "style_id": "REALISTIC"}).encode())
print("접수:", acc)
if acc.get("status") != "QUEUED":
    sys.exit(1)
while True:
    time.sleep(5)
    st = call("GET", f"/api/v1/generations/{acc['job_id']}")
    if st["status"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
        break
print("결과:", st["status"], st.get("reason_code"), f"{time.monotonic() - t0:.0f}초")
if st["status"] == "SUCCEEDED":
    open(out, "wb").write(base64.b64decode(st["result"]["data_base64"]))
    print("저장:", out)
else:
    sys.exit(1)

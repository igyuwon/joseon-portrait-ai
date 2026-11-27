#!/usr/bin/env python3
"""[pod 안] 큰 파일 하나를 HTTP Range N갈래로 나눠 받아 같은 파일 제자리(pwrite)에 쓴다. 사용: rangefetch.py <URL> <저장 경로> [갈래 수, 기본 16]
근거: curl 한 줄기로 GGUF(약 17GB)가 6~30MB/s로 느렸고, 16갈래로 110초(11-27 0시 CPU pod)."""
import os, sys, threading, time, urllib.request
url, out = sys.argv[1], sys.argv[2]; n = int(sys.argv[3]) if len(sys.argv) > 3 else 16
UA = {"User-Agent": "museum-ops/1.0"}
req = urllib.request.Request(url, method="HEAD", headers=UA)
with urllib.request.urlopen(req, timeout=60) as r:
    size = int(r.headers["Content-Length"]); final = r.geturl()
fd = os.open(out, os.O_RDWR | os.O_CREAT, 0o644); os.ftruncate(fd, size)
step = (size + n - 1) // n; done = [0] * n; errs = []
def worker(i):
    a = i * step; b = min(size, a + step) - 1; pos = a
    for attempt in range(8):
        try:
            rq = urllib.request.Request(final, headers={**UA, "Range": f"bytes={pos}-{b}"})
            with urllib.request.urlopen(rq, timeout=120) as r:
                while pos <= b:
                    buf = r.read(8 << 20)
                    if not buf: break
                    os.pwrite(fd, buf, pos); pos += len(buf); done[i] = pos - a
            if pos > b: return
        except Exception as e:
            time.sleep(3)
    errs.append(i)
t0 = time.time(); ts = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
[t.start() for t in ts]
while any(t.is_alive() for t in ts):
    time.sleep(15); print(f"{time.strftime('%H:%M:%S')} {sum(done)/2**30:.1f}/{size/2**30:.1f}GiB {sum(done)/(time.time()-t0)/2**20:.0f}MB/s", flush=True)
os.fsync(fd); os.close(fd)
print(f"FAIL parts {errs}" if errs else f"ok {size} bytes {time.time()-t0:.0f}s", flush=True)
sys.exit(1 if errs else 0)

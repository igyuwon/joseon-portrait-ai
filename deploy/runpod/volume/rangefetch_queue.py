#!/usr/bin/env python3
"""[pod 안] 큰 파일 하나를 HTTP Range 조각(기본 128MiB)으로 나눠 N개 작업자가 받아 같은 파일 제자리(pwrite)에 쓴다.
사용: rangefetch.py <URL> <저장 경로> [작업자 수, 기본 16]
근거: curl 한 줄기로 GGUF(약 17GB)가 6~30MB/s(11-27 0시 CPU pod). 16갈래 고정 분할은 CPU pod 110초였으나 H100 pod(01:21)에서
갈래 2개가 2MB/s대로 처져 끝이 늦었다 → 작은 조각을 작업 대기열로 나눠, 느린 연결이 맡는 양을 조각 하나로 줄였다.
조각마다 30초 동안 데이터가 안 오면 끊고 다시 받는다(최대 8번)."""
import os, queue, sys, threading, time, urllib.request
url, out = sys.argv[1], sys.argv[2]; n = int(sys.argv[3]) if len(sys.argv) > 3 else 16
PIECE = int(os.environ.get("RANGEFETCH_PIECE_MB", "128")) << 20
UA = {"User-Agent": "museum-ops/1.0"}
with urllib.request.urlopen(urllib.request.Request(url, method="HEAD", headers=UA), timeout=60) as r:
    size = int(r.headers["Content-Length"]); final = r.geturl()
fd = os.open(out, os.O_RDWR | os.O_CREAT, 0o644); os.ftruncate(fd, size)
q = queue.Queue()
for a in range(0, size, PIECE): q.put((a, min(size, a + PIECE) - 1))
done = [0]; lock = threading.Lock(); errs = []
def piece(a, b):
    pos = a
    for _ in range(8):
        try:
            rq = urllib.request.Request(final, headers={**UA, "Range": f"bytes={pos}-{b}"})
            with urllib.request.urlopen(rq, timeout=30) as r:
                while pos <= b:
                    buf = r.read(4 << 20)
                    if not buf: break
                    os.pwrite(fd, buf, pos); pos += len(buf)
                    with lock: done[0] += len(buf)
            if pos > b: return True
        except Exception:
            time.sleep(2)
    return False
def worker():
    while True:
        try: a, b = q.get_nowait()
        except queue.Empty: return
        if not piece(a, b): errs.append((a, b))
t0 = time.time(); ts = [threading.Thread(target=worker) for _ in range(n)]
[t.start() for t in ts]
while any(t.is_alive() for t in ts):
    time.sleep(15); print(f"{time.strftime('%H:%M:%S')} {done[0]/2**30:.1f}/{size/2**30:.1f}GiB {done[0]/(time.time()-t0)/2**20:.0f}MB/s", flush=True)
os.fsync(fd); os.close(fd)
print(f"FAIL pieces {errs}" if errs else f"ok {size} bytes {time.time()-t0:.0f}s", flush=True)
sys.exit(1 if errs else 0)

"""API 종단 측정: 떠 있는 서버에 실제 요청을 넣어 건당 생성 시간, 취소 뒤 지연, 동시 접수 처리를 잰다.

2026-11-18: 실험은 따로 띄운 프로세스가 아니라 운영 구성 그대로인 8077 서버에서 한다. 서버 설정
(오프로드/상주, 배치 크기)을 바꿔 재시작한 뒤 같은 시험을 --tag만 바꿔 다시 돌려 비교한다.

    .venv/bin/python -m src.experiments.api_probe --tag before
    .venv/bin/python -m src.experiments.api_probe --tag resident --compare before

시험 세 가지(--tests 로 고른다):
- seq        : 한 건씩 차례로. 접수 → RUNNING → 완료 시각으로 건당 생성 시간을 잰다.
- cancel     : A를 생성 중에 취소한다. 취소 직전에 B를 대기열에 넣어 두고, DELETE를 보낸 때부터
               B가 RUNNING이 될 때까지를 잰다(= 취소된 생성이 GPU를 놓는 데 걸린 시간).
               --cancel-at 은 A가 RUNNING이 된 뒤 취소하는 시점(초) 목록.
- concurrent : N건을 동시에 접수해 각 건이 끝나는 시각을 잰다.

서버 여러 대(GPU마다 하나씩 띄운 경우)에 나눠 넣는 시험은 --bases 에 주소를 쉼표로 준다. concurrent 는
건마다 서버를 돌아가며 넣고, seq·cancel 은 첫 서버만 쓴다(외부 서버용 묶음 실행은 remote/run_multi.sh).

    .venv/bin/python -m src.experiments.api_probe --tag multi_n2 --tests concurrent --concurrent 8 \
        --bases http://127.0.0.1:8101,http://127.0.0.1:8102 --no-images

GPU 메모리는 서버와 같은 장비에서 돌릴 때 nvidia-smi를 1초마다 읽어 GPU별 최대값을 남긴다.
결과: outputs/api_probe/<tag>/ (results.json, summary.md, 생성 이미지). --compare 를 주면 그 태그의
seq 이미지와 픽셀 차이도 잰다(서버 시드가 고정이라 같은 요청은 같은 그림이 나와야 한다).
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "outputs" / "api_probe"
# (얼굴, 배경, 의상). 의상 6종을 한 번씩.
REQUESTS = [("ben", "CHORYE", "CHORYE_MALE"), ("jini", "CHORYE", "CHORYE_FEMALE"),
            ("won", "DOL", "DOL_MALE"), ("jini", "DOL", "DOL_FEMALE"),
            ("kevin", "HWANGAP", "HWANGAP_MALE"), ("won", "HWANGAP", "HWANGAP_FEMALE")]
TERMINAL = {"SUCCEEDED", "INPUT_REJECTED", "GENERATION_FAILED", "QUEUED_TIMEOUT", "QUEUE_TIMEOUT",
            "GENERATION_TIMEOUT", "OUTPUT_REJECTED", "CANCELLED"}


class Client:
    def __init__(self, base: str, faces_dir: Path) -> None:
        self.base, self.faces_dir = base.rstrip("/"), faces_dir

    def call(self, method: str, path: str, body: bytes | None = None) -> dict:
        request = urllib.request.Request(self.base + path, data=body, method=method,
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.loads(response.read())

    def face_file(self, person: str) -> Path:
        """이름이 같은 사진을 찾는다. 없으면 있는 사진으로 돌려 쓴다(사진을 일부만 반출한 외부 서버)."""
        files = sorted(p for p in self.faces_dir.iterdir()
                       if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
        if not files:
            raise FileNotFoundError(f"얼굴 사진이 없다: {self.faces_dir}")
        for path in files:
            if path.stem == person:
                return path
        names = sorted({request[0] for request in REQUESTS})
        return files[names.index(person) % len(files)]

    def submit(self, request: tuple[str, str, str]) -> str:
        person, background, costume = request
        path = self.face_file(person)
        face = base64.b64encode(path.read_bytes()).decode()
        mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        body = json.dumps({"face_image": {"mime_type": mime, "data_base64": face},
                           "background_id": background, "costume_id": costume,
                           "style_id": "REALISTIC"}).encode()
        return self.call("POST", "/api/v1/generations", body)["job_id"]

    def status(self, job_id: str) -> dict:
        return self.call("GET", f"/api/v1/generations/{job_id}")

    def wait(self, job_id: str, states: set[str], poll: float = 0.1,
             timeout: float = 900.0) -> tuple[dict, float]:
        """상태가 states 중 하나가 될 때까지 기다린다. (마지막 응답, 그 시각)을 돌려준다."""
        deadline = time.monotonic() + timeout
        while True:
            st = self.status(job_id)
            now = time.monotonic()
            if st["status"] in states or st["status"] in TERMINAL or now > deadline:
                return st, now
            time.sleep(poll)


class GpuMonitor:
    """nvidia-smi로 GPU별 사용 메모리 최대값(MiB)을 추적한다."""

    def __init__(self) -> None:
        self.peak: dict[int, int] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=index,memory.used",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=10).stdout
                for line in out.strip().splitlines():
                    index, used = (int(v) for v in line.split(","))
                    self.peak[index] = max(self.peak.get(index, 0), used)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            self._stop.wait(1.0)

    def take(self) -> dict[int, int]:
        peak, self.peak = self.peak, {}
        return peak

    def stop(self) -> None:
        self._stop.set()


def save_image(st: dict, path: Path) -> bool:
    result = st.get("result") or {}
    if st["status"] != "SUCCEEDED" or not result.get("data_base64"):
        return False
    path.write_bytes(base64.b64decode(result["data_base64"]))
    return True


def run_seq(client: Client, out: Path, repeat: int, save_images: bool = True) -> list[dict]:
    rows = []
    for round_index in range(repeat):
        for index, request in enumerate(REQUESTS):
            t0 = time.monotonic()
            job_id = client.submit(request)
            t_submit = time.monotonic()
            _, t_run = client.wait(job_id, {"RUNNING"}, poll=0.05)
            st, t_done = client.wait(job_id, set())
            name = f"seq_{index}_{request[2]}_{request[0]}"
            if round_index == 0 and save_images:
                save_image(st, out / f"{name}.png")
            row = {"index": index, "round": round_index, "face": request[0], "costume": request[2],
                   "status": st["status"], "reason": st.get("reason_code"),
                   "submit_sec": round(t_submit - t0, 2),
                   "generation_sec": round(t_done - t_run, 1), "total_sec": round(t_done - t0, 1)}
            rows.append(row)
            print(row, flush=True)
    return rows


def run_cancel(client: Client, cancel_at: list[float], baseline: dict[str, float]) -> list[dict]:
    """A(REQUESTS[0])를 생성 중 취소하고, 대기 중이던 B(REQUESTS[4])가 언제 시작하는지 잰다."""
    rows = []
    request_a, request_b = REQUESTS[0], REQUESTS[4]
    for seconds in cancel_at:
        job_a = client.submit(request_a)
        _, t_run = client.wait(job_a, {"RUNNING"}, poll=0.05)
        time.sleep(max(0.0, seconds - (time.monotonic() - t_run)))
        job_b = client.submit(request_b)              # 대기열에 넣어 두고
        t_delete = time.monotonic()
        try:
            deleted = client.call("DELETE", f"/api/v1/generations/{job_a}")
        except urllib.error.HTTPError as exc:         # A가 이미 끝나 취소할 수 없는 경우
            deleted = {"status": f"HTTP {exc.code}"}
        t_deleted = time.monotonic()
        after = client.status(job_a)
        st_b, t_b_run = client.wait(job_b, {"RUNNING"}, poll=0.05)
        st_b, t_b_done = client.wait(job_b, set())
        base = baseline.get(request_b[2])
        row = {"cancel_at": seconds,
               "actual_cancel_at": round(t_delete - t_run, 1),
               "delete_response_sec": round(t_deleted - t_delete, 3),
               "delete_status": deleted.get("status"), "status_after": after.get("status"),
               "result_after": after.get("result") is not None,
               # DELETE를 보낸 때부터 대기 중이던 B가 RUNNING이 될 때까지 = GPU가 풀리는 데 걸린 시간
               "next_start_delay_sec": round(t_b_run - t_delete, 1),
               "next_generation_sec": round(t_b_done - t_b_run, 1),
               "next_vs_baseline_sec": round(t_b_done - t_b_run - base, 1) if base else None,
               "next_status": st_b["status"],
               "cancelled_final": client.status(job_a)["status"]}
        rows.append(row)
        print(row, flush=True)
    return rows


def run_concurrent(clients: list[Client], count: int) -> dict:
    """count건을 동시에 접수한다. 서버가 여러 대면 건마다 차례로 돌아가며 나눠 넣는다."""
    t0 = time.monotonic()

    def one(index: int) -> dict:
        server = index % len(clients)
        client = clients[server]
        request = REQUESTS[index % len(REQUESTS)]
        job_id = client.submit(request)
        _, t_run = client.wait(job_id, {"RUNNING"}, poll=0.25)
        st, t_done = client.wait(job_id, set(), poll=0.25)
        return {"index": index, "server": server, "costume": request[2], "status": st["status"],
                "reason": st.get("reason_code"), "start_sec": round(t_run - t0, 1),
                "done_sec": round(t_done - t0, 1)}

    with ThreadPoolExecutor(max_workers=count) as pool:
        rows = list(pool.map(one, range(count)))
    total = time.monotonic() - t0
    for row in rows:
        print(row, flush=True)
    done = sorted(r["done_sec"] for r in rows)
    ok = [r for r in rows if r["status"] == "SUCCEEDED"]
    return {"count": count, "servers": len(clients), "succeeded": len(ok),
            "total_sec": round(total, 1), "per_image_sec": round(total / count, 1),
            "mean_wait_sec": round(sum(done) / len(done), 1),
            # 처리량은 성공한 건만 센다. 생성 평균은 RUNNING → 완료(다른 GPU가 함께 돌 때 느려지는지 본다).
            "throughput_per_min": round(len(ok) / total * 60, 2),
            "generation_sec_mean": (round(sum(r["done_sec"] - r["start_sec"] for r in ok) / len(ok), 1)
                                    if ok else None),
            "jobs": rows}


def compare_images(out: Path, other: Path) -> list[dict]:
    import numpy as np
    from PIL import Image

    rows = []
    for path in sorted(out.glob("seq_*.png")):
        twin = other / path.name
        if not twin.exists():
            continue
        a = np.asarray(Image.open(io.BytesIO(path.read_bytes())).convert("RGB"), dtype=np.int16)
        b = np.asarray(Image.open(io.BytesIO(twin.read_bytes())).convert("RGB"), dtype=np.int16)
        if a.shape != b.shape:
            rows.append({"image": path.name, "note": f"크기 다름 {a.shape} / {b.shape}"})
            continue
        delta = np.abs(a - b)
        rows.append({"image": path.name, "mean": round(float(delta.mean()), 3),
                     "max": int(delta.max())})
    return rows


def write_summary(out: Path, results: dict) -> str:
    lines = [f"# API 측정 — {results['tag']}", "",
             f"서버 {results['base']} · {results['started']} · /health {results['health']}", ""]
    seq = results.get("seq")
    if seq:
        ok = [r for r in seq if r["status"] == "SUCCEEDED"]
        lines += ["## 한 건씩 생성", "",
                  "| 의상 | 얼굴 | 상태 | 생성(초) | 접수~완료(초) |", "|---|---|---|---|---|"]
        lines += [f"| {r['costume']} | {r['face']} | {r['status']} | {r['generation_sec']} | "
                  f"{r['total_sec']} |" for r in seq]
        if ok:
            times = [r["generation_sec"] for r in ok]
            lines += ["", f"성공 {len(ok)}/{len(seq)}건 · 생성 평균 {sum(times) / len(times):.1f}초 "
                          f"(최소 {min(times)} · 최대 {max(times)})"]
        lines.append("")
    cancel = results.get("cancel")
    if cancel:
        lines += ["## 생성 중 취소", "",
                  "| 취소 시점(초) | DELETE 응답(초) | 직후 상태 | 다음 작업 시작까지(초) | "
                  "다음 작업 생성(초) | 평소 대비(초) |", "|---|---|---|---|---|---|"]
        for r in cancel:
            if r["delete_status"] != "CANCELLED":
                # 취소 시점보다 생성이 먼저 끝났다(빠른 GPU). 지연 값은 취소와 무관하므로 적지 않는다.
                lines.append(f"| {r['actual_cancel_at']} | - | 취소 전에 끝남({r['status_after']}) | - | "
                             f"{r['next_generation_sec']} | {r['next_vs_baseline_sec']} |")
                continue
            lines.append(f"| {r['actual_cancel_at']} | {r['delete_response_sec']} | {r['status_after']} | "
                         f"{r['next_start_delay_sec']} | {r['next_generation_sec']} | "
                         f"{r['next_vs_baseline_sec']} |")
        if any(r["delete_status"] != "CANCELLED" for r in cancel):
            lines += ["", "\"취소 전에 끝남\"은 그 시점에 생성이 이미 끝나 취소할 것이 없었다는 뜻이다."]
        lines.append("")
    concurrent = results.get("concurrent")
    if concurrent:
        done = ", ".join(str(j["done_sec"]) for j in sorted(concurrent["jobs"],
                                                          key=lambda j: j["done_sec"]))
        servers = concurrent.get("servers", 1)
        lines += ["## 동시 접수", "",
                  f"{concurrent['count']}건 동시 접수 · 서버 {servers}대 · 전체 {concurrent['total_sec']}초 · "
                  f"건당 {concurrent['per_image_sec']}초 · 평균 대기 {concurrent['mean_wait_sec']}초",
                  f"완료 시각(초): {done}"]
        if "throughput_per_min" in concurrent:
            lines.append(f"성공 {concurrent['succeeded']}/{concurrent['count']}건 · 처리량 "
                         f"{concurrent['throughput_per_min']}건/분 · 건당 생성 평균 "
                         f"{concurrent['generation_sec_mean']}초")
        if servers > 1:
            lines += ["", "| 서버 | 건수 | 성공 | 생성 평균(초) | 마지막 완료(초) |", "|---|---|---|---|---|"]
            for server in range(servers):
                jobs = [j for j in concurrent["jobs"] if j["server"] == server]
                ok = [j for j in jobs if j["status"] == "SUCCEEDED"]
                mean = f"{sum(j['done_sec'] - j['start_sec'] for j in ok) / len(ok):.1f}" if ok else "-"
                lines.append(f"| {server} | {len(jobs)} | {len(ok)} | {mean} | "
                             f"{max(j['done_sec'] for j in jobs) if jobs else '-'} |")
        lines.append("")
    if results.get("gpu_peak_mib"):
        lines += ["## GPU 메모리 최대(MiB, 시험 전체)", "",
                  ", ".join(f"GPU {k}: {v}" for k, v in sorted(results["gpu_peak_mib"].items())), ""]
    if results.get("image_diff"):
        lines += [f"## 이미지 비교 (대상: {results['compare']})", "",
                  "| 이미지 | 픽셀 평균 차이 | 최대 차이 |", "|---|---|---|"]
        lines += [f"| {r['image']} | {r.get('mean', r.get('note'))} | {r.get('max', '-')} |"
                  for r in results["image_diff"]]
        lines.append("")
    text = "\n".join(lines)
    (out / "summary.md").write_text(text)
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="http://localhost:8077")
    parser.add_argument("--bases", default="",
                        help="서버 여러 대의 주소(쉼표로 구분). concurrent 는 건마다 돌아가며 나눠 넣고 "
                             "seq·cancel 은 첫 서버만 쓴다")
    parser.add_argument("--no-images", action="store_true",
                        help="생성 이미지를 저장하지 않는다(외부 서버에 얼굴이 든 결과를 남기지 않을 때)")
    parser.add_argument("--tag", required=True, help="결과 폴더 이름(서버 구성 구분용)")
    parser.add_argument("--tests", default="seq,cancel,concurrent")
    parser.add_argument("--cancel-at", default="1,5,12,25,35")
    parser.add_argument("--concurrent", type=int, default=4)
    parser.add_argument("--repeat", type=int, default=1, help="seq 반복 횟수")
    parser.add_argument("--faces-dir", default=str(ROOT / "assets" / "faces"))
    parser.add_argument("--compare", default="", help="seq 이미지를 비교할 다른 태그")
    parser.add_argument("--no-warmup", action="store_true", help="측정 전 버리는 생성 1건을 생략")
    args = parser.parse_args()

    out = OUT / args.tag
    out.mkdir(parents=True, exist_ok=True)
    bases = [b for b in args.bases.split(",") if b] or [args.base]
    clients = [Client(base, Path(args.faces_dir)) for base in bases]
    client = clients[0]
    for one in clients:
        health = one.call("GET", "/health")
        if not health.get("model_loaded"):
            print(f"서버가 준비되지 않았다: {one.base} {health}")
            return 1
    results: dict = {"tag": args.tag, "base": ", ".join(bases), "health": health,
                     "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    monitor = GpuMonitor()
    tests = args.tests.split(",")
    try:
        if not args.no_warmup:
            # 재시작 직후 첫 생성에는 CUDA 초기화 비용이 얹힌다. 한 건을 버리고 잰다.
            t0 = time.monotonic()
            with ThreadPoolExecutor(max_workers=len(clients)) as pool:
                warm = list(pool.map(lambda c: c.wait(c.submit(REQUESTS[0]), set())[0], clients))
            failed = [f"{st['status']}/{st.get('reason_code')}" for st in warm
                      if st["status"] != "SUCCEEDED"]
            results["warmup"] = {"status": "SUCCEEDED" if not failed else ", ".join(failed),
                                 "sec": round(time.monotonic() - t0, 1)}
            print("warmup", results["warmup"], flush=True)
            if failed:
                # 첫 생성부터 실패하면(메모리 부족 등) 뒤 시험은 의미가 없다.
                print("첫 생성이 실패해 측정을 중단한다.", flush=True)
                return 2
        if "seq" in tests:
            results["seq"] = run_seq(client, out, args.repeat, save_images=not args.no_images)
        if "cancel" in tests:
            baseline: dict[str, float] = {}
            for row in results.get("seq", []):
                if row["status"] == "SUCCEEDED":
                    baseline.setdefault(row["costume"], row["generation_sec"])
            results["cancel"] = run_cancel(
                client, [float(v) for v in args.cancel_at.split(",")], baseline)
        if "concurrent" in tests:
            results["concurrent"] = run_concurrent(clients, args.concurrent)
    finally:
        monitor.stop()
        results["gpu_peak_mib"] = monitor.take()
        if args.compare:
            results["compare"] = args.compare
            results["image_diff"] = compare_images(out, OUT / args.compare)
        (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
        print(write_summary(out, results), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

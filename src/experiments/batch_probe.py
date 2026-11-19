"""배치 생성 검증: 여러 요청을 모델 한 번 호출로 처리했을 때의 시간·VRAM·단건 결과와의 차이.

2026-11-16: 서버가 한 번에 한 장만 처리해서, pipeline.compose_scene_batch(배치 경로)를 만들고
운영에 넣기 전에 잰다. 요청마다 얼굴·의상·배경·프롬프트가 다른 실제 조합으로 돌린다.

    CUDA_VISIBLE_DEVICES=1 .venv/bin/python -m src.experiments.batch_probe --sizes 1,2,4 --tag q6_offload

같은 요청을 단건(compose_scene)으로 먼저 만들어 기준으로 두고, 배치 결과와 픽셀 차이를 잰다.
크기 "1b"는 한 건을 배치 경로(_edit_batch)로 돌린 것 — 옮겨 쓴 배치 경로가 원본 파이프라인과
같은 결과를 내는지 본다.

조건은 환경변수로 바꾼다(프로세스를 새로 띄워야 한다).
- JOSEON_CPU_OFFLOAD=0 : 모델을 GPU에 계속 둔다(VRAM 40GB 이상).
- JOSEON_QUANT=Q3_K_M  : 작은 양자화본. 24GB GPU에서 배치 2 이상을 돌려 보려는 용도.

결과는 outputs/batch_probe/<tag>/ (b{배치크기}_{번호}_{프리셋}_{얼굴}.png, metrics.jsonl, summary.md).
metrics.jsonl의 stages는 구간별 초: text(프롬프트·입력 이미지 인코딩), vae_encode, denoise(스텝별),
vae_decode, other(나머지 — 전처리와 오프로드 복귀). CPU 오프로드가 켜져 있으면 모듈을 GPU로 옮기는
시간이 그 모듈을 처음 쓰는 구간(text, denoise의 첫 스텝 등)에 들어간다.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import numpy as np

OUT = ROOT / "outputs" / "batch_probe"
# 프롬프트 길이가 서로 다른 조합(초례·환갑·돌)을 섞어 마스크 처리까지 확인한다.
REQUESTS = [("ben", "CHORYE_MALE"), ("kevin", "HWANGAP_MALE"), ("won", "DOL_MALE"),
            ("jini", "CHORYE_FEMALE"), ("kevin", "CHORYE_MALE"), ("jini", "HWANGAP_FEMALE"),
            ("ben", "DOL_MALE"), ("won", "HWANGAP_MALE")]
MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


class StageTimer:
    """파이프라인 구간별 소요 시간. 운영 코드를 건드리지 않고 메서드를 감싸서 잰다."""

    def __init__(self, pipe, torch) -> None:
        self._torch = torch
        self.stages: dict[str, float] = {}
        self.steps: list[float] = []
        self._step_start = 0.0
        for owner, name, label in ((pipe, "encode_prompt", "text"),
                                   (pipe, "prepare_latents", "vae_encode"),
                                   (pipe.vae, "decode", "vae_decode")):
            setattr(owner, name, self._timed(getattr(owner, name), label))
        # 트랜스포머는 nn.Module 훅으로 잰다. accelerate가 forward를 갈아 끼워도 유지된다.
        pipe.transformer.register_forward_pre_hook(self._before_step)
        pipe.transformer.register_forward_hook(self._after_step)

    def _now(self) -> float:
        for index in range(self._torch.cuda.device_count()):     # 장치를 나눠 쓰는 경우까지
            self._torch.cuda.synchronize(index)
        return time.monotonic()

    def _timed(self, fn, label: str):
        def wrapper(*args, **kwargs):
            t0 = self._now()
            try:
                return fn(*args, **kwargs)
            finally:
                self.stages[label] = self.stages.get(label, 0.0) + self._now() - t0
        return wrapper

    def _before_step(self, module, args, kwargs=None) -> None:
        self._step_start = self._now()

    def _after_step(self, module, args, output) -> None:
        self.steps.append(self._now() - self._step_start)

    def reset(self) -> None:
        self.stages, self.steps = {}, []

    def report(self, total: float) -> dict:
        out = {key: round(value, 1) for key, value in self.stages.items()}
        out["denoise"] = [round(value, 1) for value in self.steps]
        out["other"] = round(total - sum(self.stages.values()) - sum(self.steps), 1)
        return out


def load_items(args, settings, pipeline, input_quality, get_preset, Image):
    """(얼굴 크롭, 의상, 배경, 프롬프트, 이름) 목록. 지정한 얼굴이 폴더에 없으면 있는 얼굴로 돌려 쓴다."""
    faces_dir = Path(args.faces_dir)
    available = {p.stem: p for p in sorted(faces_dir.iterdir()) if p.suffix.lower() in MIME}
    if not available:
        raise SystemExit(f"{faces_dir}: 얼굴 사진(jpg/png)이 없습니다")
    names = sorted(available)
    items = []
    for index, (face_name, preset_id) in enumerate(REQUESTS[:args.count]):
        preset_id = args.preset or preset_id
        if face_name not in available:
            face_name = names[index % len(names)]
        path = available[face_name]
        decoded, report = input_quality.validate(
            path.read_bytes(), MIME[path.suffix.lower()],
            settings.input_quality, settings.security.allowed_mime_types)
        if decoded is None:
            raise SystemExit(f"{path.name}: 입력 검사 불합격 {report.reason_code}")
        preset = get_preset(preset_id)
        face = pipeline.face_crop(decoded.image, decoded.face_box)
        items.append((face, Image.open(preset.costume_path).convert("RGB"),
                      Image.open(preset.background_path).convert("RGB"), preset.prompt,
                      f"{preset_id}_{face_name}"))
    return items


def write_summary(path: Path, header: dict, rows: list[dict]) -> str:
    lines = [f"GPU: {header['gpu']} ({header['vram_gb']}GB) · 양자화 {header['quant']} · "
             f"CPU 오프로드 {'켬' if header['cpu_offload'] else '끔'} · {header['steps']}스텝",
             "",
             "| 배치 | 측정 횟수 | 배치 1회(초) | 건당(초) | 단건 대비 | VRAM 최대 할당(GB) | 단건과 픽셀 차이(평균) |",
             "|---|---|---|---|---|---|---|"]
    single = [r["per_image"] for r in rows if r["batch"] == "1" and "seconds" in r]
    base = sum(single) / len(single) if single else None
    for label in dict.fromkeys(r["batch"] for r in rows):
        sub = [r for r in rows if r["batch"] == label]
        done = [r for r in sub if "seconds" in r]
        if not done:
            lines.append(f"| {label} | 0 | {sub[0].get('error', '?')} | - | - | - | - |")
            continue
        seconds = sum(r["seconds"] for r in done) / len(done)
        per_image = sum(r["per_image"] for r in done) / len(done)
        diffs = [d["mean"] for r in done for d in r["diff_vs_single"]]
        lines.append(
            f"| {label} | {len(done)} | {seconds:.1f} | {per_image:.1f} | "
            f"{f'{base / per_image:.2f}배' if base else '-'} | "
            f"{max(r['peak_vram_gb'] for r in done):.1f} | "
            f"{f'{sum(diffs) / len(diffs):.2f}' if diffs else '-'} |")
    text = "\n".join(lines) + "\n"
    path.write_text(text)
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sizes", default="1,2,4",
                        help="배치 크기 목록. 1은 단건 기준, 1b는 한 건을 배치 경로로")
    parser.add_argument("--count", type=int, default=4, help="요청 수(REQUESTS 앞에서부터, 최대 8)")
    parser.add_argument("--seed", type=int, default=2024)
    parser.add_argument("--steps", type=int, default=4)
    parser.add_argument("--tag", default="", help="결과 하위 폴더 이름(조건 구분용)")
    parser.add_argument("--faces-dir", default=str(ROOT / "assets" / "faces"))
    parser.add_argument("--preset", default="",
                        help="모든 요청을 이 프리셋으로(프롬프트 길이가 같아 마스크 없이 묶이는 경우를 잰다)")
    parser.add_argument("--no-warmup", action="store_true",
                        help="측정 전 버리는 생성 1회(CUDA 초기화 비용 제외용)를 생략")
    args = parser.parse_args()

    import diffusers
    import torch
    from PIL import Image

    from src.config.settings import get_settings
    from src.inference import input_quality, pipeline
    from src.inference.preset_registry import get_preset

    out = OUT / args.tag if args.tag else OUT
    out.mkdir(parents=True, exist_ok=True)
    items = load_items(args, get_settings(), pipeline, input_quality, get_preset, Image)

    t0 = time.monotonic()
    pipe = pipeline._lazy_pipeline.get(args.steps)
    load_seconds = time.monotonic() - t0
    timer = StageTimer(pipe, torch)
    log = out / "metrics.jsonl"
    rows: list[dict] = []
    baseline: dict[str, np.ndarray] = {}

    def record(row: dict) -> None:
        with log.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(row, flush=True)

    header = {
        "header": True, "gpu": torch.cuda.get_device_name(0),
        "vram_gb": round(torch.cuda.get_device_properties(0).total_memory / 2**30, 1),
        "torch": torch.__version__, "diffusers": diffusers.__version__,
        "quant": os.environ.get("JOSEON_QUANT", pipeline.DEFAULT_QUANT),
        "cpu_offload": pipeline.CPU_OFFLOAD, "steps": args.steps, "seed": args.seed,
        "devices": [str(d) for d in pipeline._devices(pipe)],     # 트랜스포머, 텍스트 인코더, VAE
        "load_seconds": round(load_seconds, 1), "requests": [item[4] for item in items],
    }
    record(header)

    def run(chunk, via_batch: bool):
        if not via_batch:
            face, costume, background, prompt, _ = chunk[0]
            return [pipeline.compose_scene(
                face=face, costume=costume, background=background, prompt=prompt,
                steps=args.steps, guidance=1.0, seed=args.seed)]
        return pipeline.compose_scene_batch(
            [item[:4] for item in chunk], steps=args.steps, seed=args.seed)

    if not args.no_warmup:
        t0 = time.monotonic()
        run(items[:1], via_batch=False)
        record({"warmup_seconds": round(time.monotonic() - t0, 1)})

    gpus = torch.cuda.device_count()

    def peaks() -> list[float]:
        return [round(torch.cuda.max_memory_allocated(i) / 2**30, 2) for i in range(gpus)]

    oom_at = None
    for label in args.sizes.split(","):
        size, via_batch = int(label.rstrip("b")), label != "1"
        if oom_at is not None and size >= oom_at:
            row = {"batch": label, "error": f"생략(배치 {oom_at}에서 메모리 부족)"}
            rows.append(row)
            record(row)
            continue
        for start in range(0, len(items) - size + 1, size):
            chunk = items[start:start + size]
            for index in range(gpus):
                torch.cuda.reset_peak_memory_stats(index)
            timer.reset()
            t0 = time.monotonic()
            try:
                images = run(chunk, via_batch)
            except Exception as exc:
                if not isinstance(exc, torch.cuda.OutOfMemoryError) \
                        and "out of memory" not in str(exc).lower():
                    raise
                del exc
                pipeline.release_gpu_cache()
                oom_at = size
                row = {"batch": label, "start": start, "error": "OOM",
                       "peak_vram_gb": max(peaks()), "peak_by_gpu": peaks()}
                rows.append(row)
                record(row)
                break
            seconds = time.monotonic() - t0
            diffs = []
            for index, (image, item) in enumerate(zip(images, chunk)):
                name = item[4]
                image.save(out / f"b{label}_{start + index}_{name}.png")
                pixels = np.asarray(image.convert("RGB"), dtype=np.int16)
                if not via_batch:
                    baseline[name] = pixels
                elif name in baseline:
                    delta = np.abs(pixels - baseline[name])
                    diffs.append({"name": name, "mean": round(float(delta.mean()), 3),
                                  "max": int(delta.max())})
            row = {"batch": label, "start": start, "seconds": round(seconds, 1),
                   "per_image": round(seconds / size, 1),
                   "peak_vram_gb": max(peaks()), "peak_by_gpu": peaks(),
                   "reserved_vram_gb": round(max(
                       torch.cuda.max_memory_reserved(i) for i in range(gpus)) / 2**30, 2),
                   "stages": timer.report(seconds), "diff_vs_single": diffs}
            rows.append(row)
            record(row)

    print(write_summary(out / "summary.md", header, rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

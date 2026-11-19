"""입력 사진을 운영 경로 그대로 생성해 비교 시트를 만드는 실험 도구.

피사체 사진(base)을 가공하지 않고 넣는다. 액세서리를 그려 넣던 합성 조건은
뺐다(outputs/accessories에 그 결과가 남아 있다).

    # 1) 입력 준비 + 품질검사 기록 (CPU)
    python -m src.experiments.accessories_probe make --out outputs/accessories

    # 2) 생성 (GPU, 1장 약 2.5분). 운영 경로와 같이 품질검사 박스 → face_crop → compose_scene
    CUDA_VISIBLE_DEVICES=1 python -m src.experiments.accessories_probe generate \
        --out outputs/accessories --subject kevin

    # 3) 비교 시트
    python -m src.experiments.accessories_probe sheet --out outputs/accessories

pytest에는 넣지 않는다. 결과는 outputs/ 아래에만 남긴다(.gitignore).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from src.config.settings import get_settings
from src.inference import input_quality

ROOT = Path(__file__).resolve().parents[2]
SUBJECTS = {
    "won": ROOT / "assets" / "faces" / "won.jpg",
    "kevin": ROOT / "assets" / "faces" / "kevin.jpg",
    "ben": ROOT / "assets" / "faces" / "ben.jpg",
    "jini": ROOT / "assets" / "faces" / "jini.jpg",
}
CONDITIONS = ["base"]


def cmd_make(out: Path) -> int:
    inputs = out / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    config = get_settings().input_quality
    meta = {}
    for subject, path in SUBJECTS.items():
        if not path.exists():
            print(f"건너뜀: {path} 없음")
            continue
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        decoded, report = input_quality.check_face_image(image, config)
        if decoded is None:
            print(f"{subject}: 기준 사진이 품질검사 불합격 {report.reason_code}")
            return 1
        box = decoded.face_box
        print(f"{subject}: box={box}")
        image.save(inputs / f"{subject}_base.png")
        meta[subject] = {"box": list(box), "quality": {}}
        # 운영 품질검사 판정을 기록한다
        for cond in CONDITIONS:
            img = Image.open(inputs / f"{subject}_{cond}.png").convert("RGB")
            dec, rep = input_quality.check_face_image(img, config)
            meta[subject]["quality"][cond] = {
                "passed": rep.passed, "reason_code": rep.reason_code,
                "box": list(dec.face_box) if dec else None,
                "metrics": {k: round(v, 2) for k, v in rep.metrics.items()}}
            print(f"  {cond:10} passed={rep.passed} {rep.reason_code or ''} "
                  f"box={dec.face_box if dec else None} "
                  f"{ {k: round(v, 1) for k, v in rep.metrics.items()} }")
    (out / "inputs" / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2, default=str))
    return 0


# ------------------------------------------------------------------ 생성

def cmd_generate(out: Path, subjects: list[str], conditions: list[str],
                 preset_id: str, seed: int, steps: int) -> int:
    from src.inference.generator import DiffusionGenerator
    from src.inference.preset_registry import get_preset

    preset = get_preset(preset_id)
    meta = json.loads((out / "inputs" / "meta.json").read_text())
    results = out / "results"
    results.mkdir(parents=True, exist_ok=True)
    generator = DiffusionGenerator(steps=steps, seed=seed)
    log = out / "results" / "generate_log.jsonl"
    for subject in subjects:
        # 얼굴 박스는 make 단계의 품질검사 결과(inputs/meta.json)를 쓴다.
        box = tuple(meta[subject]["box"])
        for cond in conditions:
            target = results / f"{subject}_{cond}.png"
            if target.exists():
                print(f"있음: {target}")
                continue
            face = Image.open(out / "inputs" / f"{subject}_{cond}.png").convert("RGB")
            t0 = time.monotonic()
            output = generator.generate(face, preset, face_box=box)
            elapsed = time.monotonic() - t0
            output.image.save(target)
            entry = {"subject": subject, "condition": cond, "sec": round(elapsed, 1),
                     "box": list(box), **output.meta}
            with log.open("a") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            print(f"{subject}/{cond}: {elapsed:.0f}s -> {target}")
    return 0


# ------------------------------------------------------------------ 비교 시트

def _font(size: int):
    for cand in ("/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(cand).exists():
            return ImageFont.truetype(cand, size)
    return ImageFont.load_default()


def _face_zoom(image: Image.Image, box, scale: float = 2.0, ratio: float = 0.75):
    """비교용 얼굴 확대. face_crop과 같은 기하(머리 위 여백 포함)."""
    from src.inference.pipeline import face_crop
    return face_crop(image, box, scale=scale, ratio=ratio)


def _result_face_box(image: Image.Image):
    faces = input_quality._detect_faces(np.asarray(image.convert("RGB")))
    return max(faces, key=lambda b: b[2] * b[3]) if faces else None


def cmd_sheet(out: Path) -> int:
    meta = json.loads((out / "inputs" / "meta.json").read_text())
    cell_w, cell_h = 360, 480
    font = _font(22)
    for subject in SUBJECTS:
        if subject not in meta:
            continue
        box = tuple(meta[subject]["box"])
        cols = [c for c in CONDITIONS if (out / "results" / f"{subject}_{c}.png").exists()]
        if not cols:
            continue
        rows = 3   # 입력(얼굴 확대) / 결과 전체 / 결과 얼굴 확대
        sheet = Image.new("RGB", (cell_w * len(cols), cell_h * rows + 40), "white")
        d = ImageDraw.Draw(sheet)
        for i, cond in enumerate(cols):
            x0 = i * cell_w
            src = Image.open(out / "inputs" / f"{subject}_{cond}.png").convert("RGB")
            res = Image.open(out / "results" / f"{subject}_{cond}.png").convert("RGB")
            tiles = [ImageOps.fit(_face_zoom(src, box), (cell_w, cell_h)),
                     ImageOps.fit(res, (cell_w, cell_h))]
            rbox = _result_face_box(res)
            if rbox is not None:
                tiles.append(ImageOps.fit(_face_zoom(res, rbox, scale=2.6), (cell_w, cell_h)))
            else:
                tiles.append(Image.new("RGB", (cell_w, cell_h), (230, 230, 230)))
            for r, tile in enumerate(tiles):
                sheet.paste(tile, (x0, 40 + r * cell_h))
            d.text((x0 + 10, 8), cond, fill="black", font=font)
        sheet.save(out / f"{subject}_compare.png")
        print(f"저장: {out / f'{subject}_compare.png'}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("make", "generate", "sheet"):
        p = sub.add_parser(name)
        p.add_argument("--out", default=str(ROOT / "outputs" / "accessories"))
        if name == "generate":
            p.add_argument("--subject", nargs="+", default=list(SUBJECTS))
            p.add_argument("--condition", nargs="+", default=CONDITIONS)
            p.add_argument("--preset", default="CHORYE_MALE")
            p.add_argument("--seed", type=int, default=2024)
            p.add_argument("--steps", type=int, default=4)
    args = parser.parse_args()
    out = Path(args.out)
    if args.cmd == "make":
        return cmd_make(out)
    if args.cmd == "generate":
        return cmd_generate(out, args.subject, args.condition, args.preset,
                            args.seed, args.steps)
    return cmd_sheet(out)


if __name__ == "__main__":
    raise SystemExit(main())

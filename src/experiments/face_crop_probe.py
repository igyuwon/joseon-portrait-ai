"""얼굴 크롭 스케일(JOSEON_FACE_CROP_SCALE) 실측.

입력에서 머리 위·귀·목을 잘라내고 얼굴만 남기면 모자·이어폰·머리띠를 한꺼번에
없앨 수 있는지 본다. 크롭 스케일(얼굴 박스 높이의 몇 배를 담는지)만 바꾸고 나머지는
운영 경로와 같다.

    CUDA_VISIBLE_DEVICES=1 python -m src.experiments.face_crop_probe generate --subject kevin
    python -m src.experiments.face_crop_probe sheet
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from PIL import Image, ImageDraw, ImageFont, ImageOps

from src.config.settings import get_settings
from src.inference import input_quality

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "outputs" / "facecrop_scale"
SUBJECTS = {
    "won": ROOT / "assets" / "faces" / "won.jpg",
    "kevin": ROOT / "assets" / "faces" / "kevin.jpg",
    "ben": ROOT / "assets" / "faces" / "ben.jpg",
    "jini": ROOT / "assets" / "faces" / "jini.jpg",
}
# 0.85·1.0은 Haar 박스 안쪽(눈썹~턱)만 남는 "얼굴만" 조건. 1.3은 챙·귀가 아직 보인다.
SCALES = [0.85, 1.0, 1.3, 1.6, 2.2]
# 크롭 뒤 짧은 변을 이 값으로 맞춰 넣는다(0이면 크롭 그대로). 피사체마다 크롭 크기가
# 달라(selfie 835px vs won 137px) 프레임 범위와 해상도가 같이 바뀌는 혼동을 없앤다.
# 모델 파이프라인이 어차피 384²·1024² 면적으로 다시 맞추므로 정보량은 늘지 않고
# 입력 조건만 같아진다.
NORM_SIDE = 0
SEEDS = [2024, 7]
PRESETS = ["CHORYE_MALE", "CHORYE_FEMALE"]

# 프롬프트 변형. 얼굴만 자른 입력(≤1.0)에서 모델이 머리쓰개 대신 현대식 머리를
# 지어내는 실패(README 2번)를 막기 위해, 머리쓰개가 머리를 덮는다는 긍정문 한 문장을
# 의상 문장 바로 뒤에 넣는다. 원하지 않는 사물의 이름은 부르지 않는다(상위 README 원칙 1).
HEADWEAR_CLAUSE = "The headwear from image 3 covers their hair. "
VARIANTS = {"base": "", "hw": HEADWEAR_CLAUSE}


def _preset_with_variant(preset, variant: str):
    """프롬프트 변형을 적용한 Preset. base면 그대로."""
    import dataclasses

    from src.inference import preset_registry

    if not VARIANTS[variant]:
        return preset
    new_id = f"{preset.prompt_id}__{variant}"
    if new_id not in preset_registry.PROMPTS:
        base = preset_registry.PROMPTS[preset.prompt_id]
        anchor = "headwear from image 3. "
        assert anchor in base, base
        preset_registry.PROMPTS[new_id] = base.replace(
            anchor, anchor + VARIANTS[variant], 1)
    return dataclasses.replace(preset, prompt_id=new_id)


def _crop(image: Image.Image, box, scale: float) -> Image.Image:
    """운영 face_crop과 같은 크롭. NORM_SIDE가 있으면 짧은 변을 맞춘다(Lanczos)."""
    from src.inference.pipeline import face_crop

    face = face_crop(image, box, scale=scale)
    if NORM_SIDE:
        k = NORM_SIDE / min(face.size)
        face = face.resize((round(face.width * k), round(face.height * k)),
                           Image.LANCZOS)
    return face


def _load(subject: str) -> tuple[Image.Image, tuple[int, int, int, int]]:
    image = ImageOps.exif_transpose(Image.open(SUBJECTS[subject])).convert("RGB")
    decoded, report = input_quality.check_face_image(image, get_settings().input_quality)
    if decoded is None:
        raise SystemExit(f"{subject}: 품질검사 불합격 {report.reason_code}")
    return image, decoded.face_box


def cmd_generate(subjects: list[str], scales: list[float], variant: str) -> int:
    from src.inference import pipeline
    from src.inference.generator import DiffusionGenerator
    from src.inference.preset_registry import get_preset

    results = OUT / "results"
    results.mkdir(parents=True, exist_ok=True)
    (OUT / "inputs").mkdir(exist_ok=True)
    log = results / "generate_log.jsonl"
    for subject in subjects:
        image, box = _load(subject)
        for scale in scales:
            # 모델에 들어가는 크롭을 기록용으로 저장.
            _crop(image, box, scale).save(OUT / "inputs" / f"{subject}_s{scale}.png")
        suffix = "" if variant == "base" else f"_{variant}"
        for preset_id in PRESETS:
            preset = _preset_with_variant(get_preset(preset_id), variant)
            for scale in scales:
                os.environ["JOSEON_FACE_CROP_SCALE"] = str(scale)
                for seed in SEEDS:
                    target = results / f"{subject}_{preset_id}_s{scale}_seed{seed}{suffix}.png"
                    if target.exists():
                        continue
                    generator = DiffusionGenerator(steps=4, seed=seed)
                    t0 = time.monotonic()
                    if NORM_SIDE:
                        # 크롭·리사이즈를 여기서 하고 generator의 크롭은 건너뛴다.
                        output = generator.generate(_crop(image, box, scale), preset,
                                                    face_box=None)
                    else:
                        output = generator.generate(image, preset, face_box=box)
                    sec = time.monotonic() - t0
                    output.image.save(target)
                    with log.open("a") as f:
                        f.write(json.dumps({"subject": subject, "preset": preset_id,
                                            "scale": scale, "seed": seed,
                                            "variant": variant,
                                            "norm_side": NORM_SIDE,
                                            "sec": round(sec, 1), **output.meta},
                                           ensure_ascii=False) + "\n")
                    print(f"{target.name}: {sec:.0f}s")
    return 0


def _font(size: int):
    for cand in ("/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(cand).exists():
            return ImageFont.truetype(cand, size)
    return ImageFont.load_default()


def cmd_sheet() -> int:
    from src.inference import output_quality
    from src.inference.pipeline import face_crop

    font = _font(20)
    W, H = 300, 400
    for subject in SUBJECTS:
        image, box = _load(subject)
        for preset_id in PRESETS:
            # 열: 스케일. 행: 입력 크롭 / 시드별 결과 / 시드별 결과 얼굴 확대
            rows = 1 + 2 * len(SEEDS)
            sheet = Image.new("RGB", (W * len(SCALES), H * rows + 30), "white")
            d = ImageDraw.Draw(sheet)
            for c, scale in enumerate(SCALES):
                d.text((c * W + 8, 4), f"scale {scale}", fill="black", font=font)
                sheet.paste(ImageOps.fit(_crop(image, box, scale), (W, H)), (c * W, 30))
                for r, seed in enumerate(SEEDS):
                    path = OUT / "results" / f"{subject}_{preset_id}_s{scale}_seed{seed}.png"
                    if not path.exists():
                        continue
                    res = Image.open(path).convert("RGB")
                    sheet.paste(ImageOps.fit(res, (W, H)), (c * W, 30 + H * (1 + r)))
                    rbox = output_quality._largest_face(res)
                    y_zoom = 30 + H * (1 + len(SEEDS) + r)
                    if rbox is not None:
                        sim = output_quality.identity_similarity(image, box, res, rbox)
                        sheet.paste(ImageOps.fit(face_crop(res, rbox, scale=2.6), (W, H)),
                                    (c * W, y_zoom))
                        d.text((c * W + 8, y_zoom + 4), f"seed {seed} sim {sim:.2f}",
                               fill="yellow", font=font)
                    else:
                        d.text((c * W + 8, y_zoom + 4), f"seed {seed} 얼굴 미검출",
                               fill="red", font=font)
            out = OUT / f"{subject}_{preset_id}_compare.png"
            sheet.save(out)
            print(f"저장: {out}")
    return 0


def cmd_sheet_variant(scale: float, variant: str) -> int:
    """같은 스케일에서 base 프롬프트와 변형 프롬프트를 나란히 놓는다."""
    from src.inference import output_quality
    from src.inference.pipeline import face_crop

    font = _font(20)
    W, H = 300, 400
    cols = [("base", ""), (variant, f"_{variant}")]
    for subject in SUBJECTS:
        image, box = _load(subject)
        for preset_id in PRESETS:
            sheet = Image.new("RGB", (W * len(cols) * len(SEEDS), H * 2 + 30), "white")
            d = ImageDraw.Draw(sheet)
            for si, seed in enumerate(SEEDS):
                for ci, (label, suffix) in enumerate(cols):
                    x0 = (si * len(cols) + ci) * W
                    d.text((x0 + 8, 4), f"seed {seed} · {label}", fill="black", font=font)
                    path = OUT / "results" / f"{subject}_{preset_id}_s{scale}_seed{seed}{suffix}.png"
                    if not path.exists():
                        continue
                    res = Image.open(path).convert("RGB")
                    sheet.paste(ImageOps.fit(res, (W, H)), (x0, 30))
                    rbox = output_quality._largest_face(res)
                    if rbox is not None:
                        sim = output_quality.identity_similarity(image, box, res, rbox)
                        sheet.paste(ImageOps.fit(face_crop(res, rbox, scale=2.6), (W, H)),
                                    (x0, 30 + H))
                        d.text((x0 + 8, 34 + H), f"sim {sim:.2f}", fill="yellow", font=font)
            out = OUT / f"{subject}_{preset_id}_s{scale}_{variant}_compare.png"
            sheet.save(out)
            print(f"저장: {out}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--norm-side", type=int, default=0,
                        help="크롭 뒤 짧은 변을 이 값으로 맞춘다. 출력은 outputs/facecrop_scale_n<값>/")
    sub = parser.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--subject", nargs="+", default=list(SUBJECTS))
    g.add_argument("--scale", nargs="+", type=float, default=SCALES)
    g.add_argument("--variant", choices=list(VARIANTS), default="base")
    sub.add_parser("sheet")
    v = sub.add_parser("sheet-variant")
    v.add_argument("--scale", type=float, default=1.0)
    v.add_argument("--variant", default="hw")
    args = parser.parse_args()
    global NORM_SIDE, OUT
    if args.norm_side:
        NORM_SIDE = args.norm_side
        OUT = ROOT / "outputs" / f"facecrop_scale_n{NORM_SIDE}"
    if args.cmd == "generate":
        return cmd_generate(args.subject, args.scale, args.variant)
    if args.cmd == "sheet-variant":
        return cmd_sheet_variant(args.scale, args.variant)
    return cmd_sheet()


if __name__ == "__main__":
    raise SystemExit(main())

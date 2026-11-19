"""실행 조건(시드 × 의상 구절 변형) 비교. 자산은 그대로 두고 조건만 바꿔 같은 얼굴·프리셋을 생성한다.

2026-11-16: 초례·환갑 남 의상에서 사모에 갓 챙이 섞여 나오는 것이 프롬프트 탓인지 조건 탓인지 가르려고
만들었다. 운영 API와 같은 경로(입력 검사 → 얼굴 박스 → DiffusionGenerator)를 탄다. 처음에는 Stage 0
켬/끔도 조건이었으나 Stage 0를 코드에서 삭제하면서 뺐다(당시 결과는 outputs/headwear_condition 의
s{시드}_st{0|1}_*.png — 이 스크립트의 sheet 로는 다시 묶지 않는다).

    CUDA_VISIBLE_DEVICES=1 .venv/bin/python -m src.experiments.condition_probe run \
        --presets CHORYE_MALE,HWANGAP_MALE --faces ben,kevin,won \
        --seeds 1024,2024 --wear base,oneA --out outputs/headwear_seed
    .venv/bin/python -m src.experiments.condition_probe sheet --out outputs/headwear_seed

결과는 <out>/s{시드}_w{변형}_{프리셋}_{얼굴}.png, 시간은 metrics.jsonl.
--wear 는 의상 구절 변형(WEAR_VARIANTS). 운영 코드는 바꾸지 않고 실행 중에만
preset_registry._wear_clause 를 바꿔 끼운다.
sheet는 머리·상반신만 잘라 행 = 프리셋×얼굴, 열 = 조건으로 붙인다(머리쓰개 확인용).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw

FACES_DIR = ROOT / "assets" / "faces"

# 의상 구절("wearing the garments and headwear from image 3") 변형. base는 운영 문구 그대로.
# 규칙(preset_registry 주석): 머리쓰개 생김새를 글로 묘사하지 않고, 원하지 않는 것의 이름을 부르지 않는다.
WEAR_VARIANTS = {
    "base": None,
    # 머리쓰개는 image 3의 것 하나만(2026-11-16 사용자 제안).
    "oneA": ("wearing the garments from image 3 and exactly one hat: the hat from image 3, "
             "in the same shape it has there"),
    "oneB": ("wearing the garments and headwear from image 3. They wear a single piece of "
             "headwear, the one in image 3, and nothing else on their head"),
}


def _name(seed: int, preset: str, face: str, wear: str = "base") -> str:
    return f"s{seed}_w{wear}_{preset}_{face}.png"


def cmd_run(args) -> int:
    from src.config.settings import get_settings
    from src.inference import input_quality, preset_registry
    from src.inference.generator import DiffusionGenerator
    from src.inference.preset_registry import get_preset

    out = ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    faces = {}
    for name in args.faces.split(","):
        decoded, report = input_quality.validate(
            (FACES_DIR / f"{name}.jpg").read_bytes(), "image/jpeg",
            settings.input_quality, settings.security.allowed_mime_types)
        if decoded is None:
            print(f"{name}: 입력 검사 불합격 {report.reason_code}")
            return 1
        faces[name] = decoded

    log = out / "metrics.jsonl"
    original_wear_clause = preset_registry._wear_clause
    jobs = [(wear, int(seed)) for wear in args.wear.split(",") for seed in args.seeds.split(",")]
    for wear, seed in jobs:
        clause = WEAR_VARIANTS[wear]
        preset_registry._wear_clause = (original_wear_clause if clause is None
                                        else (lambda costume_id, _c=clause: _c))
        generator = DiffusionGenerator(steps=args.steps, seed=seed)
        for preset_id in args.presets.split(","):
            for name, decoded in faces.items():
                path = out / _name(seed, preset_id, name, wear)
                if path.exists():
                    continue
                preset = get_preset(preset_id)
                if not log.exists() or wear != "base":
                    (out / f"prompt_{wear}_{preset_id}.txt").write_text(preset.prompt + "\n")
                t0 = time.monotonic()
                result = generator.generate(decoded.image, preset, face_box=decoded.face_box)
                seconds = time.monotonic() - t0
                result.image.save(path)
                row = {"seed": seed, "wear": wear, "preset": preset_id,
                       "face": name, "seconds": round(seconds, 1), "mode": result.meta["mode"],
                       "prompt_id": result.meta["prompt_id"]}
                with log.open("a") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                print(row, flush=True)
    return 0


def cmd_sheet(args) -> int:
    out = ROOT / args.out
    files = sorted(out.glob("s*_w*_*.png"))
    conds = sorted({tuple(p.stem.split("_")[:2]) for p in files})
    rows = sorted({p.stem.split("_", 2)[2] for p in files})
    rows = [row for row in rows if args.only in row]
    cw, ch, pad = 300, 300, 26
    sheet = Image.new("RGB", (len(conds) * cw, len(rows) * (ch + pad)), "white")
    draw = ImageDraw.Draw(sheet)
    for r, row in enumerate(rows):
        for c, (seed, st) in enumerate(conds):
            path = out / f"{seed}_{st}_{row}.png"
            draw.text((c * cw + 4, r * (ch + pad) + 6), f"{row}  {seed} {st}", fill="black")
            if not path.exists():
                continue
            image = Image.open(path).convert("RGB")
            w, h = image.size
            # 머리쓰개가 들어오는 위쪽 가운데만 자른다.
            crop = image.crop((int(w * 0.25), int(h * args.top), int(w * 0.75),
                               int(h * args.top) + int(w * 0.5)))
            sheet.paste(crop.resize((cw, ch), Image.LANCZOS), (c * cw, r * (ch + pad) + pad))
    dest = out / "sheet.jpg"
    sheet.save(dest, quality=88)
    print(dest)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--presets", default="CHORYE_MALE,HWANGAP_MALE")
    r.add_argument("--faces", default="ben,kevin,won")
    r.add_argument("--seeds", default="1024,2024")
    r.add_argument("--wear", default="base", help=f"의상 구절 변형: {','.join(WEAR_VARIANTS)}")
    r.add_argument("--steps", type=int, default=4)
    r.add_argument("--out", default="outputs/headwear_seed")
    s = sub.add_parser("sheet")
    s.add_argument("--out", default="outputs/headwear_seed")
    s.add_argument("--top", type=float, default=0.0, help="자르기 시작 높이(이미지 높이 대비)")
    s.add_argument("--only", default="", help="이 문자열이 든 행(프리셋_얼굴)만")
    args = parser.parse_args()
    return cmd_run(args) if args.cmd == "run" else cmd_sheet(args)


if __name__ == "__main__":
    raise SystemExit(main())

"""실제 추론 스모크 테스트.

API를 거치지 않고 generator만 직접 호출해 GPU 경로를 확인한다. 모델 적재에 수십 초,
생성에 수 분이 걸리므로 pytest에는 넣지 않는다.

    CUDA_VISIBLE_DEVICES=0 ../.venv/bin/python scripts/smoke_generate.py \
        --face tests/fixtures/selfie.jpg --background PALACE_COURTYARD \
        --costume NAVY_ROBE_GAT --style REALISTIC --out /tmp/out.png

--preset 으로 구 preset_id 별칭(JOSEON_MALE_001 등)을 써도 된다(배경·의상 인자를 대신한다).

배경 코드 합성의 중간 단계를 보고 싶으면 --debug-dir 로 의상 생성 결과를 저장한다. 운영에서는 쓰지
않는다(§8-5 디스크 미저장).
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image

from app.services.generator import DiffusionGenerator
from app.services.preset_registry import (get_preset, list_backgrounds, list_costumes,
                                          list_presets, list_styles, resolve)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--face", required=True)
    parser.add_argument("--background", default="PALACE_COURTYARD", choices=list_backgrounds())
    parser.add_argument("--costume", default="NAVY_ROBE_GAT", choices=list_costumes())
    parser.add_argument("--style", default="REALISTIC", choices=list_styles(),
                        help="PENDING_STYLE_IDS로 막힌 화풍도 실험용으로 허용")
    parser.add_argument("--preset", default=None, choices=list_presets(),
                        help="구 preset_id 별칭. 주면 --background/--costume 대신 쓴다")
    parser.add_argument("--out", required=True)
    parser.add_argument("--steps", type=int, default=None)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--debug-dir", default=None)
    args = parser.parse_args()

    preset = (get_preset(args.preset, style_id=args.style) if args.preset
              else resolve(args.background, args.costume, args.style, allow_pending=True))
    face = Image.open(args.face).convert("RGB")

    if args.debug_dir:
        # 단계별로 나눠 호출해 중간 산출물을 남긴다.
        from app.services import pipeline

        debug = Path(args.debug_dir)
        debug.mkdir(parents=True, exist_ok=True)
        generator = DiffusionGenerator(steps=args.steps, seed=args.seed)

        t0 = time.monotonic()
        step1 = pipeline.wear_costume(
            face=face, costume=Image.open(preset.costume_path).convert("RGB"),
            prompt=preset.costume_prompt, steps=generator.steps,
            guidance=generator.guidance, seed=generator.seed)
        step1.save(debug / "step1_costume.png")
        print(f"1단계(모델)  {time.monotonic() - t0:6.1f}s  -> {debug/'step1_costume.png'}")

        t1 = time.monotonic()
        final = pipeline.place_on_background(
            person=step1,
            place=Image.open(preset.background_path).convert("RGB"),
            person_height=generator.person_height, ground_y=generator.ground_y,
            center_x=generator.center_x, match=generator.color_match,
            shadow_angle=generator.shadow_angle)
        print(f"2단계(배경)  {time.monotonic() - t1:6.1f}s")
        meta = {"generator": "diffusion(step-by-step)"}
    else:
        # 운영 경로와 같게 입력 품질 검사의 얼굴 박스를 넘긴다. 안 넘기면 얼굴 크롭이
        # 꺼진 채 돌아 실험 조건이 운영과 달라진다.
        from app.config import InputQualityConfig
        from app.services.input_quality import check_face_image

        decoded, report = check_face_image(face, InputQualityConfig())
        face_box = decoded.face_box if decoded is not None else None
        if face_box is None:
            print(f"얼굴 박스 없음({report.reason_code}): 크롭 없이 진행")

        generator = DiffusionGenerator(steps=args.steps, seed=args.seed)
        t0 = time.monotonic()
        output = generator.generate(face, preset, face_box=face_box)
        final, meta = output.image, output.meta
        print(f"전체 {time.monotonic() - t0:.1f}s")

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    final.save(args.out)
    print(f"저장: {args.out}  {final.size}")
    print(f"메타: {meta}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

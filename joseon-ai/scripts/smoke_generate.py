"""실제 추론 스모크 테스트.

API를 거치지 않고 generator만 직접 호출해 GPU 경로를 확인한다. 모델 적재에 수십 초,
생성에 수 분이 걸리므로 pytest에는 넣지 않는다.

    CUDA_VISIBLE_DEVICES=0 ../.venv/bin/python scripts/smoke_generate.py \
        --face tests/fixtures/selfie.jpg --preset JOSEON_MALE_001 --out /tmp/out.png

중간 단계를 보고 싶으면 --debug-dir 로 1·2단계 결과를 저장한다. 운영에서는 쓰지
않는다(§8-5 디스크 미저장).
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image

from app.services.generator import DiffusionGenerator
from app.services.preset_registry import get_preset, list_presets


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--face", required=True)
    parser.add_argument("--preset", default="JOSEON_MALE_001",
                        choices=list_presets())
    parser.add_argument("--out", required=True)
    parser.add_argument("--steps", type=int, default=None)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--debug-dir", default=None)
    args = parser.parse_args()

    preset = get_preset(args.preset)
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
        step2 = pipeline.swap_face(source=face, target=step1)
        step2.save(debug / "step2_faceswap.png")
        swapped = step2 is not step1
        print(f"2단계(얼굴)  {time.monotonic() - t1:6.1f}s  교체 {'성공' if swapped else '건너뜀'}")

        t2 = time.monotonic()
        final = pipeline.place_on_background(
            person=step2,
            place=Image.open(preset.background_path).convert("RGB"),
            person_height=generator.person_height, ground_y=generator.ground_y,
            center_x=generator.center_x, match=generator.color_match,
            shadow_angle=generator.shadow_angle)
        print(f"3단계(배경)  {time.monotonic() - t2:6.1f}s")
        meta = {"generator": "diffusion(step-by-step)"}
    else:
        generator = DiffusionGenerator(steps=args.steps, seed=args.seed)
        t0 = time.monotonic()
        output = generator.generate(face, preset)
        final, meta = output.image, output.meta
        print(f"전체 {time.monotonic() - t0:.1f}s")

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    final.save(args.out)
    print(f"저장: {args.out}  {final.size}")
    print(f"메타: {meta}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

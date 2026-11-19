"""프롬프트 비교 하네스. 프롬프트 변형 × 얼굴 × 프리셋 × 시드를 돌려 지표를 남긴다.

저장소 코드는 건드리지 않고 preset_registry.PROMPTS에 변형을 런타임에 등록한다.
운영 경로와 같은 순서(입력 품질 검사 박스 → face_crop → compose_scene)로 생성한다.

    CUDA_VISIBLE_DEVICES=1 .venv/bin/python -m src.experiments.prompt_harness run --shard 0/2
    CUDA_VISIBLE_DEVICES=2 .venv/bin/python -m src.experiments.prompt_harness run --shard 1/2
    .venv/bin/python -m src.experiments.prompt_harness report

지표(결과 1장당):
  face_h      결과의 얼굴 박스 높이(px). 클수록 인물이 크게 나온 것.
  identity    output_quality.identity_similarity (0~1 대리 지표).
  bg_corr     결과 상단 30%와 배경 프리셋 상단 30%의 HSV 히스토그램 상관(1=동일).
              배경이 흰 스튜디오로 날아가면 크게 떨어진다.
  seconds     생성 시간(모델 적재 제외).
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np
from PIL import Image, ImageDraw

OUT = ROOT / "outputs" / "prompt_v3"   # --out 으로 바꾼다

FACES = {
    "won": ROOT / "assets" / "faces" / "won.jpg",
    "kevin": ROOT / "assets" / "faces" / "kevin.jpg",
    "ben": ROOT / "assets" / "faces" / "ben.jpg",
    "jini": ROOT / "assets" / "faces" / "jini.jpg",
}

_FACE_CLAUSE = (
    "This is a photograph of the person in image 2 and of nobody else. "
    "Their face "
    "is copied from image 2 feature for feature: the same eye shape and the "
    "same distance between the eyes, the same eyelids and eye corners, the "
    "same eyebrow shape and thickness, the same nose length, width and tip, "
    "the same lips and mouth width, the same cheeks and their fullness, the "
    "same chin and jawline, the same face width and the same face length, "
    "the same skin and the same age. Anyone who knows them recognises them "
    "instantly."
)
_FRAMING_V3 = (
    "A close waist-up portrait, framed from the waist up: their waist sits at "
    "the bottom edge of the frame and their headwear nearly reaches the top "
    "edge, so their face is large and sharp. "
)
# V3a에서 역효과가 난 두 구절을 뺀 것. "headwear ... top edge"는 갓·가체 꼭대기를
# 잘랐고, "face is large and sharp"는 가체에서 얼굴이 지워진 장들의 용의자다.
_FRAMING_V3C = (
    "A close waist-up portrait, framed from the waist up: their waist sits at "
    "the bottom edge of the frame. "
)
_FRAMING_V2 = ("A waist-up portrait: their head and upper body fill most of the "
               "frame. ")
_FACE_SHORT = (
    "This is a photograph of the person in image 2 and of nobody else, with "
    "exactly the same face, at the same age. Anyone who knows them recognises "
    "them instantly."
)
_SCENE_V2 = "Use image 1 as the scene. "
_SCENE_V3 = "Use image 1 as the scene: it stays exactly as it is behind them. "
_PERSON = ("The person from image 2 {placement}, "
           "wearing the garments and headwear from image 3. ")

PROMPTS = {
    # 대조군: 운영 중인 V2 그대로(preset_registry.PROMPTS에서 가져온다).
    "V2": None,
    # 배경 유지 문장 + 구체적 구도 문장, 얼굴 문구 앞.
    "V3a": (
        "Use image 1 as the scene: it stays exactly as it is behind them. "
        "The person from image 2 {placement}, "
        "wearing the garments and headwear from image 3. "
        + _FRAMING_V3 + _FACE_CLAUSE
    ),
    # 같은 문장을 맨 끝에. 뒤 문장이 세다는 원칙 5와 "얼굴 문구 맨 뒤" 규칙의 충돌 측정.
    "V3b": (
        "Use image 1 as the scene: it stays exactly as it is behind them. "
        "The person from image 2 {placement}, "
        "wearing the garments and headwear from image 3. "
        + _FACE_CLAUSE + " " + _FRAMING_V3.strip()
    ),
    # 2라운드. V3c = 배경 유지 문장 + 축소된 구도 문장. V3d = 구도 문장만(배경 문장
    # 효과 분리용).
    "V3c": _SCENE_V3 + _PERSON + _FRAMING_V3C + _FACE_CLAUSE,
    "V3d": _SCENE_V2 + _PERSON + _FRAMING_V3C + _FACE_CLAUSE,
    # 3라운드. V2b = V2 + 배경 유지 문장(채택 후보, 회귀 확인). V2s = 얼굴 목록을 한
    # 문장으로 줄인 것(목록이 정체성에 기여하는지). V3cs = 짧은 얼굴 문구 + 구도 문장
    # (얼굴 목록이 빠지면 구도 문장과의 충돌 — 빈 얼굴·비례 — 이 사라지는지).
    "V2b": _SCENE_V3 + _PERSON + _FRAMING_V2 + _FACE_CLAUSE,
    "V2s": _SCENE_V2 + _PERSON + _FRAMING_V2 + _FACE_SHORT,
    "V3cs": _SCENE_V3 + _PERSON + _FRAMING_V3C + _FACE_SHORT,
}


def _face_box(image: Image.Image):
    from src.config.settings import InputQualityConfig
    from src.inference.input_quality import _detect_faces, check_face_image

    decoded, report = check_face_image(image, InputQualityConfig())
    if decoded is not None:
        return decoded.face_box
    boxes = _detect_faces(np.asarray(image.convert("RGB")))
    if not boxes:
        raise RuntimeError(f"얼굴 검출 실패: {report}")
    return max(boxes, key=lambda b: b[2] * b[3])


def _bg_corr(result: Image.Image, background: Image.Image, top: float = 0.30) -> float:
    def hist(im: Image.Image):
        im = im.convert("RGB").resize((256, 256))
        arr = np.asarray(im)[: int(256 * top)]
        hsv = cv2.cvtColor(arr, cv2.COLOR_RGB2HSV)
        h = cv2.calcHist([hsv], [0, 1], None, [30, 32], [0, 180, 0, 256])
        return cv2.normalize(h, h).flatten()
    return float(cv2.compareHist(hist(result), hist(background), cv2.HISTCMP_CORREL))


def _prep_input(face: Image.Image, box, variant: str):
    """image 2를 "얼굴만" 남기는 입력 변형. (모델에 넣을 이미지, generator에 넘길 박스)

    base       운영 그대로: generator가 face_crop(2.2배, 위 45%)을 적용.
    tight      크롭 배율 1.4, 위 여백 25%. 캡·머리카락이 대부분 프레임 밖. 여기서 직접
               자르고 generator에는 박스를 안 넘겨 2.2배 크롭을 건너뛴다.
    oval       얼굴 박스보다 조금 넉넉한 타원 밖을 중립 회색으로 덮는다(페더링). 머리카락
               ·모자·귀·옷 전부 사라지고 피부 영역만 남는다. 크롭은 generator의 2.2배.
    ovaltight  oval + tight.
    """
    from src.inference import pipeline

    if variant == "base":
        return face, box
    img = face
    if variant in ("oval", "ovaltight"):
        x, y, w, h = box
        src = np.asarray(img).astype(np.float32)
        mask = np.zeros(src.shape[:2], dtype=np.float32)
        # 타원: 가로는 귀 안쪽(±0.46w), 세로는 이마 윗부분(y+0.04h)~턱 끝(y+1.08h).
        # 귀·이어폰·모자 챙·머리카락 옆선이 빠지고 피부 영역만 남는다. 이마 위쪽은
        # 어차피 갓·가체가 덮으므로 잘라도 손해가 없다.
        cv2.ellipse(mask, (int(x + w / 2), int(y + h * 0.56)),
                    (int(w * 0.46), int(h * 0.52)), 0, 0, 360, 1.0, -1)
        k = max(3, int(w * 0.08) | 1)
        mask = cv2.GaussianBlur(mask, (k, k), 0)[..., None]
        grey = np.full_like(src, 128.0)
        img = Image.fromarray(np.clip(src * mask + grey * (1 - mask), 0, 255).astype(np.uint8))
    if variant in ("tight", "ovaltight"):
        return pipeline.face_crop(img, box, scale=1.4, up=0.25), None
    return img, box


def _run(args) -> int:
    global OUT
    OUT = ROOT / "outputs" / args.out
    import torch  # noqa: F401  (GPU 확인용)

    from src.inference import preset_registry
    from src.inference.generator import DiffusionGenerator
    from src.inference.output_quality import _largest_face, identity_similarity
    from src.inference.preset_registry import get_preset

    for name, text in PROMPTS.items():
        if text is not None:
            preset_registry.PROMPTS[name] = text

    prompts = args.prompts.split(",")
    inputs = args.inputs.split(",")
    faces = []
    for f in args.faces.split(","):
        # "이름=경로"로 FACES에 없는 사진(예: 편집본)을 넣을 수 있다.
        if "=" in f:
            f, path = f.split("=", 1)
            FACES[f] = ROOT / path
        faces.append(f)
    presets = args.presets.split(",")
    seeds = [int(s) for s in args.seeds.split(",")]
    jobs = [(p, i, f, pr, s) for s in seeds for f in faces for pr in presets
            for p in prompts for i in inputs]
    k, n = (int(v) for v in args.shard.split("/"))
    jobs = jobs[k::n]
    OUT.mkdir(parents=True, exist_ok=True)
    log = OUT / f"metrics_{k}.jsonl"
    done = set()
    if log.exists():
        done = {json.loads(l)["id"] for l in log.read_text().splitlines() if l.strip()}

    face_cache = {}
    for prompt, inp, face_name, preset_id, seed in jobs:
        label = prompt if inp == "base" else f"{prompt}+{inp}"
        job_id = f"{label}_{face_name}_{preset_id}_{seed}"
        if job_id in done:
            continue
        if face_name not in face_cache:
            img = Image.open(FACES[face_name]).convert("RGB")
            face_cache[face_name] = (img, _face_box(img))
        face, box = face_cache[face_name]
        preset = get_preset(preset_id)
        if prompt != "V2":
            preset = dataclasses.replace(preset, prompt_id=prompt)

        model_face, model_box = _prep_input(face, box, inp)
        if inp != "base":
            model_face.save(OUT / f"{job_id}_input.png")

        t0 = time.monotonic()
        out = DiffusionGenerator(steps=4, seed=seed).generate(
            model_face, preset, face_box=model_box)
        seconds = time.monotonic() - t0
        result = out.image
        result.save(OUT / f"{job_id}.png")

        rbox = _largest_face(result)
        identity = identity_similarity(face, box, result, rbox) if rbox else None
        row = {
            "id": job_id, "prompt": label, "face": face_name, "preset": preset_id,
            "seed": seed, "seconds": round(seconds, 1),
            "face_h": int(rbox[3]) if rbox else None,
            "identity": round(identity, 4) if identity is not None else None,
            "bg_corr": round(_bg_corr(result, Image.open(preset.background_path)), 4),
        }
        with log.open("a") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(json.dumps(row, ensure_ascii=False), flush=True)
    return 0


def _report(args) -> int:
    global OUT
    OUT = ROOT / "outputs" / args.out
    rows = []
    for log in sorted(OUT.glob("metrics_*.jsonl")):
        rows += [json.loads(l) for l in log.read_text().splitlines() if l.strip()]
    if not rows:
        print("결과 없음")
        return 1

    def med(vals):
        vals = [v for v in vals if v is not None]
        return float(np.median(vals)) if vals else float("nan")

    prompts = sorted({r["prompt"] for r in rows}, key=lambda p: (p != "V2", p))
    # small = 결과 얼굴 박스 높이 150px 미만(1072×1440 기준). 인물이 전신·원경으로
    # 작게 나온 실패로 본다. 이 실패가 있는 변형은 채택하지 않는다.
    print(f"{'prompt':6} {'n':>3} {'face_h(med)':>12} {'small<150':>10} {'identity(med)':>14} "
          f"{'bg_corr(med)':>13} {'bg<0.5':>7} {'sec(med)':>9}")
    for p in prompts:
        sub = [r for r in rows if r["prompt"] == p]
        low = sum(1 for r in sub if r["bg_corr"] < 0.5)
        small = sum(1 for r in sub if (r["face_h"] or 0) < 150)
        print(f"{p:6} {len(sub):3d} {med([r['face_h'] for r in sub]):12.0f} {small:10d} "
              f"{med([r['identity'] for r in sub]):14.3f} "
              f"{med([r['bg_corr'] for r in sub]):13.3f} {low:7d} "
              f"{med([r['seconds'] for r in sub]):9.1f}")
    # 프리셋별 분해(가체 프리셋에서 구도 문장이 역효과인지 보기 위함)
    print()
    for preset in sorted({r["preset"] for r in rows}):
        for p in prompts:
            sub = [r for r in rows if r["prompt"] == p and r["preset"] == preset]
            if sub:
                print(f"{preset:18} {p:4} n={len(sub):2d} face_h={med([r['face_h'] for r in sub]):4.0f} "
                      f"identity={med([r['identity'] for r in sub]):.3f} "
                      f"bg_corr={med([r['bg_corr'] for r in sub]):.3f}")

    # 비교 시트: 얼굴×프리셋마다 행=프롬프트, 열=시드
    faces = sorted({r["face"] for r in rows})
    presets = sorted({r["preset"] for r in rows})
    seeds = sorted({r["seed"] for r in rows})
    W, H = 268, 360
    for face in faces:
        for preset in presets:
            sheet = Image.new("RGB", (W * len(seeds) + 60, H * len(prompts) + 24), "white")
            d = ImageDraw.Draw(sheet)
            for j, s in enumerate(seeds):
                d.text((60 + j * W + 4, 6), f"seed {s}", fill="black")
            for i, p in enumerate(prompts):
                d.text((4, 24 + i * H + H // 2), p, fill="black")
                for j, s in enumerate(seeds):
                    path = OUT / f"{p}_{face}_{preset}_{s}.png"
                    if path.exists():
                        sheet.paste(Image.open(path).resize((W, H)), (60 + j * W, 24 + i * H))
            name = OUT / f"sheet_{face}_{preset}.png"
            sheet.save(name)
            print("시트:", name)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--prompts", default="V2,V3a,V3b")
    r.add_argument("--faces", default="won,kevin,ben,jini")
    r.add_argument("--presets", default="CHORYE_MALE,CHORYE_FEMALE")
    r.add_argument("--seeds", default="2024,7,11,23")
    r.add_argument("--inputs", default="base",
                   help="image 2 전처리 변형: base,tight,oval,ovaltight")
    r.add_argument("--shard", default="0/1")
    r.add_argument("--out", default="prompt_v3")
    rp = sub.add_parser("report")
    rp.add_argument("--out", default="prompt_v3")
    args = parser.parse_args()
    return _run(args) if args.cmd == "run" else _report(args)


if __name__ == "__main__":
    raise SystemExit(main())

"""얼굴 검출기 비교: 지금 쓰는 Haar cascade와 YuNet(OpenCV DNN, MIT 라이선스).

2026-11-16: 흐린 사진에서 얼굴이 검출되지 않는다는 문제 제기에 따라, 상업 이용이 가능한 검출기만
대상으로 비교한다. 얼굴 사진에 흐림·어두움·기울임 등을 단계별로 입혀 각 검출기가 어디까지 찾는지 본다.

    .venv/bin/python -m src.experiments.face_detect_probe

- Haar: 운영 입력 검사(input_quality.check_face_image) 그대로. 통과 여부와 거절 사유를 기록한다.
- YuNet: assets/models/face_detection_yunet_2023mar.onnx (opencv_zoo, MIT). 얼굴 박스와 눈·코·입꼬리
  5점을 준다. 300px 이하 얼굴에 맞춰 학습돼 있어 긴 변을 줄여서 넣는다(--yunet-side).

결과: outputs/face_detect_probe/ (results.jsonl, summary.md, 얼굴별 비교 시트 sheet_{이름}.jpg).
GPU를 쓰지 않는다.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps

OUT = ROOT / "outputs" / "face_detect_probe"
YUNET_MODEL = ROOT / "assets" / "models" / "face_detection_yunet_2023mar.onnx"
FACES = {name: ROOT / "assets" / "faces" / f"{name}.jpg" for name in ("won", "kevin", "ben", "jini")}
# 예전 시험 입력(있으면 함께 본다): 안경 쓴 증명사진, 모자·선글라스.
OLD = ROOT / "outputs" / "90_이전패키지_기타" / "이전_얼굴입력"
EXTRA = {"john(안경)": OLD / "john.jpeg", "won_old(모자)": OLD / "won.jpeg"}


def yunet_detect(rgb: np.ndarray, side: int, score: float = 0.6):
    """가장 큰 얼굴 하나를 (x, y, w, h), 5점, 점수로 돌려준다(원본 좌표). 없으면 None."""
    h, w = rgb.shape[:2]
    scale = min(1.0, side / max(h, w))
    small = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) \
        if scale < 1.0 else rgb
    detector = cv2.FaceDetectorYN.create(str(YUNET_MODEL), "", (small.shape[1], small.shape[0]),
                                         score, 0.3, 50)
    _, found = detector.detect(cv2.cvtColor(small, cv2.COLOR_RGB2BGR))
    if found is None or len(found) == 0:
        return None
    row = max(found, key=lambda r: r[2] * r[3])
    box = tuple(int(round(v / scale)) for v in row[:4])
    points = [(float(row[i] / scale), float(row[i + 1] / scale)) for i in range(4, 14, 2)]
    return box, points, float(row[14])


def roll_from_points(points) -> float:
    (rx, ry), (lx, ly) = points[0], points[1]
    return abs(math.degrees(math.atan2(ly - ry, lx - rx)))


def variants(image: Image.Image, face_w: int):
    """(이름, 이미지) 목록. 흐림 세기는 얼굴 폭 대비 비율로 준다(해상도와 무관하게 같은 정도)."""
    rgb = np.asarray(image)
    out = [("원본", image)]
    for pct in (0.5, 1, 2, 4, 8):
        sigma = face_w * pct / 100
        out.append((f"흐림 {pct}%", Image.fromarray(cv2.GaussianBlur(rgb, (0, 0), sigma))))
    for pct in (3, 8):
        length = max(3, int(face_w * pct / 100)) | 1
        kernel = np.zeros((length, length), np.float32)
        kernel[length // 2, :] = 1.0 / length
        out.append((f"흔들림 {pct}%", Image.fromarray(cv2.filter2D(rgb, -1, kernel))))
    for gain in (0.35, 0.15):
        out.append((f"어두움 x{gain}", Image.fromarray((rgb * gain).astype(np.uint8))))
    out.append(("역광(밝음 x1.8)", Image.fromarray(np.clip(rgb * 1.8, 0, 255).astype(np.uint8))))
    for angle in (15, 30, 45):
        out.append((f"기울임 {angle}°", image.rotate(angle, resample=Image.BICUBIC,
                                                  fillcolor=(128, 128, 128))))
    buffer = io.BytesIO()
    image.resize((image.width // 6, image.height // 6)).save(buffer, format="JPEG", quality=12)
    out.append(("저화질(1/6, JPEG 12)", Image.open(buffer).convert("RGB").resize(image.size)))
    noisy = rgb.astype(np.int16) + np.random.default_rng(0).normal(0, 40, rgb.shape)
    out.append(("노이즈 σ40", Image.fromarray(np.clip(noisy, 0, 255).astype(np.uint8))))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--yunet-side", type=int, default=640, help="YuNet에 넣을 긴 변 크기")
    parser.add_argument("--yunet-score", type=float, default=0.6)
    args = parser.parse_args()

    from src.config.settings import get_settings
    from src.inference import input_quality

    OUT.mkdir(parents=True, exist_ok=True)
    import dataclasses

    config = dataclasses.replace(get_settings().input_quality, face_detector="yunet")
    haar_config = dataclasses.replace(config, face_detector="haar")
    rows = []
    subjects = dict(FACES)
    subjects.update({k: v for k, v in EXTRA.items() if v.exists()})
    for name, path in subjects.items():
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        base = yunet_detect(np.asarray(image), args.yunet_side, args.yunet_score)
        if base is None:
            print(f"{name}: 원본에서 YuNet 미검출 — 건너뜀")
            continue
        face_w = base[0][2]
        cells = []
        for label, variant in variants(image, face_w):
            rgb = np.asarray(variant)
            gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
            haar_boxes = input_quality._detect_faces(gray, "haar")
            decoded, report = input_quality.check_face_image(variant, haar_config)
            _, new_report = input_quality.check_face_image(variant, config)
            found = yunet_detect(rgb, args.yunet_side, args.yunet_score)
            row = {
                "face": name, "variant": label,
                "haar_boxes": len(haar_boxes),
                "haar_check": "통과" if decoded is not None else str(
                    report.reason_code.value if report.reason_code else "?"),
                "blur_score": round(report.metrics.get("blur_variance", float("nan")), 1),
                "new_check": "통과" if new_report.passed else str(
                    new_report.reason_code.value if new_report.reason_code else "?"),
                "new_blur_score": round(new_report.metrics.get("blur_variance", float("nan")), 1),
                "yunet": found is not None,
                "yunet_score": round(found[2], 2) if found else None,
                "yunet_roll": round(roll_from_points(found[1]), 1) if found else None,
            }
            rows.append(row)
            print(row, flush=True)

            thumb = variant.copy()
            draw = ImageDraw.Draw(thumb)
            line = max(4, thumb.width // 150)
            for x, y, w, h in haar_boxes:
                draw.rectangle((x, y, x + w, y + h), outline=(255, 40, 40), width=line)
            if found:
                x, y, w, h = found[0]
                draw.rectangle((x, y, x + w, y + h), outline=(40, 220, 40), width=line)
                for px, py in found[1]:
                    draw.ellipse((px - 2 * line, py - 2 * line, px + 2 * line, py + 2 * line),
                                 fill=(40, 220, 40))
            thumb.thumbnail((240, 320))
            cells.append((label, row, thumb))

        cols = 5
        cw, ch, pad = 244, 324, 34
        sheet = Image.new("RGB", (cols * cw, math.ceil(len(cells) / cols) * (ch + pad)), "white")
        draw = ImageDraw.Draw(sheet)
        for index, (label, row, thumb) in enumerate(cells):
            x, y = (index % cols) * cw, (index // cols) * (ch + pad)
            draw.text((x + 4, y + 3), label, fill="black")
            draw.text((x + 4, y + 17), f"Haar:{row['haar_check']}  YuNet:{row['yunet_score']}",
                      fill="black")
            sheet.paste(thumb, (x + 2, y + pad))
        sheet.save(OUT / f"sheet_{name}.jpg", quality=85)

    (OUT / "results.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    # 변형별 요약: 몇 명 중 몇 명을 찾았나
    labels = list(dict.fromkeys(r["variant"] for r in rows))
    lines = ["| 변형 | Haar 얼굴 검출 | YuNet 얼굴 검출 | 입력 검사 통과(Haar) | 입력 검사 통과(YuNet) "
             "| 거절 사유(Haar) | 거절 사유(YuNet) |",
             "|---|---|---|---|---|---|---|"]
    for label in labels:
        sub = [r for r in rows if r["variant"] == label]
        reasons = sorted({r["haar_check"] for r in sub if r["haar_check"] != "통과"})
        new_reasons = sorted({r["new_check"] for r in sub if r["new_check"] != "통과"})
        lines.append(f"| {label} | {sum(r['haar_boxes'] > 0 for r in sub)}/{len(sub)} | "
                     f"{sum(r['yunet'] for r in sub)}/{len(sub)} | "
                     f"{sum(r['haar_check'] == '통과' for r in sub)}/{len(sub)} | "
                     f"{sum(r['new_check'] == '통과' for r in sub)}/{len(sub)} | "
                     f"{', '.join(reasons) or '-'} | {', '.join(new_reasons) or '-'} |")
    (OUT / "summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

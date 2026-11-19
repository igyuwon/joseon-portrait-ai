"""
원본 사진의 얼굴을 생성 결과에 직접 오려 붙인다.

왜 필요한가
-----------
생성 모델에게 "얼굴을 그대로 유지하라"고 아무리 강하게 지시해도 이목구비가 조금씩
달라진다. 프롬프트로 좁힐 수 있는 폭에는 한계가 있었다:
  - 얼굴 고정 문구를 맨 뒤로 빼고 항목을 일일이 열거 → 개선되지만 완전하지 않음
  - true_cfg_scale을 올림 → 오히려 얼굴이 성숙해지고 대비가 과해짐
  - 앞머리를 보이게 요구 → 모자가 통째로 사라짐

배경 합성에서 이미 같은 결론에 도달했다. 모델이 "다시 그리는" 한 원본은 보존되지
않는다. 그래서 배경은 composite.py로 직접 붙였고, 얼굴도 같은 방식으로 처리한다.

방법
----
1. mediapipe FaceMesh로 원본 사진과 생성 이미지에서 각각 478개 랜드마크를 찾는다.
2. 두 눈과 입의 위치를 기준으로 닮음변환(회전+크기+이동)을 구해 원본 얼굴을
   생성 이미지의 얼굴 위치에 정렬한다.
3. 얼굴 윤곽(convex hull) 안쪽만 남기는 마스크를 만들고 가장자리를 부드럽게 만든다.
4. OpenCV seamlessClone(푸아송 블렌딩)으로 합성한다. 경계에서 색과 밝기가
   생성 이미지 쪽에 맞춰지므로 조명이 달라도 이음선이 남지 않는다.

한계
----
  - 고개 각도가 크게 다르면 정렬이 무너진다. 1단계를 정면으로 뽑기 때문에 대체로
    괜찮지만, 옆을 보는 결과에는 쓸 수 없다.
  - 얼굴 안쪽만 바꾸므로 머리카락·귀·턱선 바깥은 생성 결과 그대로다.
  - seamlessClone이 경계 색을 맞추는 과정에서 원본 피부톤이 약간 이동한다.

사용법
------
  python -m src.experiments.face_swap --face data/face/test1.jpeg \
      --target ../outputs/qwen_twopass/step1/test1_king_cloth.png \
      --out ../outputs/faceswap/test1_king.png

  # 1단계 폴더 전체를 해당 얼굴로 교체 (파일명 앞부분이 얼굴 이름과 일치해야 함)
  python -m src.experiments.face_swap --batch ../outputs/qwen_twopass/step1
"""
import sys
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
FACE_DIR = DATA_DIR / "face"
OUTPUT_DIR = PROJECT_ROOT.parent / "outputs"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}

# FaceMesh 랜드마크 인덱스. 정렬 기준으로 쓸 세 점.
LEFT_EYE = 33      # 왼쪽 눈 바깥 끝
RIGHT_EYE = 263    # 오른쪽 눈 바깥 끝
MOUTH = 13         # 윗입술 중앙

# 얼굴 윤곽선(턱-이마)을 이루는 랜드마크. 이 안쪽만 교체한다.
FACE_OVAL = [
    10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365,
    379, 378, 400, 377, 152, 148, 176, 149, 150, 136, 172, 58, 132, 93,
    234, 127, 162, 21, 54, 103, 67, 109,
]

_mesh = None


def _detect(bgr):
    """한 장에서 랜드마크를 찾는다. 실패하면 None."""
    global _mesh
    import mediapipe as mp

    if _mesh is None:
        _mesh = mp.solutions.face_mesh.FaceMesh(
            static_image_mode=True, max_num_faces=1, refine_landmarks=True,
            min_detection_confidence=0.3,
        )
    res = _mesh.process(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    if not res.multi_face_landmarks:
        return None
    h, w = bgr.shape[:2]
    return np.array([[lm.x * w, lm.y * h]
                     for lm in res.multi_face_landmarks[0].landmark],
                    dtype=np.float32)


def _landmarks(bgr):
    """478개 랜드마크를 픽셀 좌표로 반환. 얼굴이 없으면 None.

    전신 이미지(896x1152)에서는 얼굴이 100px 안팎이라 그대로는 검출에 실패한다.
    그래서 실패하면 상단 절반을 잘라 확대해서 다시 찾고, 좌표를 원본 크기로
    되돌린다. 인물이 정면 전신으로 서 있는 1단계 결과가 대상이라 얼굴은 항상
    이미지 위쪽에 있다.
    """
    lm = _detect(bgr)
    if lm is not None:
        return lm

    h, w = bgr.shape[:2]

    # 상단 절반을 통째로 확대하는 방식은 큰 이미지에서 실패한다. 1344x1792를 2배로
    # 키우면 2688x1792가 되는데, 그 안에서 얼굴은 여전히 작은 비율이라 검출기가
    # 잡지 못한다. 검출기는 "얼굴이 화면에서 차지하는 비율"에 민감하다.
    #
    # 그래서 얼굴이 있을 만한 좁은 창을 훑으면서 각 창을 512px로 확대해 찾는다.
    # 창이 좁을수록 그 안에서 얼굴 비율이 커져 검출된다. 정면 전신 구도라 얼굴은
    # 가로 중앙, 세로 위쪽 1/4 근처에 있다.
    for y_start in (0.20, 0.25, 0.30, 0.15, 0.35):
        for win_h in (0.16, 0.20, 0.12, 0.26):
            for x_start in (0.40, 0.35, 0.45, 0.30):
                win_w = 0.20
                x0, y0 = int(w * x_start), int(h * y_start)
                x1 = min(w, int(w * (x_start + win_w)))
                y1 = min(h, int(h * (y_start + win_h)))
                crop = bgr[y0:y1, x0:x1]
                if crop.size == 0 or min(crop.shape[:2]) < 24:
                    continue
                scale = 512 / max(crop.shape[:2])
                big = cv2.resize(
                    crop, (int(crop.shape[1] * scale), int(crop.shape[0] * scale)),
                    interpolation=cv2.INTER_CUBIC)
                lm = _detect(big)
                if lm is not None:
                    # 창 좌표계 → 원본 좌표계
                    return lm / scale + np.array([x0, y0], dtype=np.float32)
    return None


def _similarity_transform(src_pts, dst_pts):
    """세 점으로 회전+크기+이동만 갖는 변환행렬을 구한다.

    estimateAffinePartial2D는 전단(shear)을 허용하지 않아 얼굴이 찌그러지지 않는다.
    완전 아핀변환을 쓰면 각도 차이를 억지로 맞추다 얼굴이 비틀린다.
    """
    matrix, _ = cv2.estimateAffinePartial2D(
        src_pts.reshape(-1, 1, 2), dst_pts.reshape(-1, 1, 2), method=cv2.LMEDS
    )
    return matrix


def swap(face_path, target_path, out_path, feather=0.06, shrink=0.98,
         top_trim=0.30):
    """face_path의 얼굴을 target_path 이미지의 얼굴 자리에 합성한다.

    feather: 마스크 가장자리를 흐리는 정도(얼굴 크기 대비 비율).
    shrink:  얼굴 윤곽을 줄이거나 넓히는 비율. 작을수록 눈·코·입 주변만 바뀌어
             안전하지만 원본의 얼굴형(볼·턱선)이 반영되지 않는다. 0.92/0.98/1.05를
             비교해보니 값이 클수록 원본과 닮았고, 1.05는 앞머리 경계가 거칠어졌다.
             0.98이 자연스러움과 유사도의 균형점이라 기본값으로 삼는다.
    """
    face = cv2.imread(str(face_path))
    target = cv2.imread(str(target_path))
    if face is None or target is None:
        raise FileNotFoundError(f"이미지를 읽지 못했습니다: {face_path} / {target_path}")

    src_lm = _landmarks(face)
    dst_lm = _landmarks(target)
    if src_lm is None:
        raise RuntimeError(f"원본 사진에서 얼굴을 찾지 못했습니다: {face_path}")
    if dst_lm is None:
        raise RuntimeError(f"생성 이미지에서 얼굴을 찾지 못했습니다: {target_path}")

    idx = [LEFT_EYE, RIGHT_EYE, MOUTH]
    matrix = _similarity_transform(src_lm[idx], dst_lm[idx])
    if matrix is None:
        raise RuntimeError("얼굴 정렬에 실패했습니다")

    h, w = target.shape[:2]
    warped = cv2.warpAffine(face, matrix, (w, h), flags=cv2.INTER_LANCZOS4,
                            borderMode=cv2.BORDER_REFLECT)

    # 대상 이미지의 얼굴 윤곽으로 마스크를 만든다. 원본이 아니라 대상 기준이어야
    # 생성된 머리카락·모자와 어긋나지 않는다.
    hull = cv2.convexHull(dst_lm[FACE_OVAL].astype(np.int32))
    center = hull.mean(axis=0).reshape(1, 1, 2)
    hull = ((hull - center) * shrink + center).astype(np.int32)

    mask = np.zeros((h, w), dtype=np.uint8)
    cv2.fillConvexPoly(mask, hull, 255)

    # 마스크 상단을 잘라낸다. 원본 사진의 앞머리가 이마를 덮고 있는데 생성 결과는
    # 모자 때문에 이마가 드러나 있으면, 그 앞머리가 이마 자리로 끌려 들어와 검은
    # 얼룩이 된다. 눈썹 위를 교체 대상에서 빼면 사라진다.
    # shrink로 윤곽을 줄여도 얼룩은 잡히지만 턱선·볼까지 빠져 얼굴형을 잃는다.
    # 윤곽은 그대로 두고 상단만 자르는 것이 핵심이다.
    if top_trim > 0:
        y_top, y_bottom = hull[:, 0, 1].min(), hull[:, 0, 1].max()
        mask[:int(y_top + (y_bottom - y_top) * top_trim)] = 0

    size = int(np.sqrt(cv2.contourArea(hull)))
    k = max(3, int(size * feather) | 1)      # 홀수로
    mask = cv2.GaussianBlur(mask, (k, k), 0)

    # seamlessClone은 경계 밝기·색을 대상에 맞춰주므로 조명 차이를 흡수한다.
    # 마스크 상단을 자르면 무게중심이 바뀌므로 실제 마스크 기준으로 다시 구한다.
    ys, xs = np.nonzero(mask)
    if ys.size == 0:
        return target_path
    cx, cy = int(xs.mean()), int(ys.mean())
    out = cv2.seamlessClone(warped, target, mask, (int(cx), int(cy)),
                            cv2.NORMAL_CLONE)

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), out)
    return out_path


def _take(args, flag, default=None):
    if flag in args:
        i = args.index(flag)
        value = args[i + 1]
        del args[i:i + 2]
        return value
    return default


def main():
    args = sys.argv[1:]
    batch = _take(args, "--batch")
    face = _take(args, "--face")
    target = _take(args, "--target")
    out = _take(args, "--out")
    feather = float(_take(args, "--feather", 0.06))
    shrink = float(_take(args, "--shrink", 0.98))
    top_trim = float(_take(args, "--top-trim", 0.30))

    if args:
        print(f"알 수 없는 인자: {args}")
        print(__doc__)
        sys.exit(1)

    if batch:
        faces = {p.stem: p for p in FACE_DIR.iterdir()
                 if p.suffix.lower() in IMAGE_EXTS}
        targets = sorted(p for p in Path(batch).iterdir()
                         if p.suffix.lower() in IMAGE_EXTS)
        out_dir = OUTPUT_DIR / "faceswap"
        done = fail = 0
        for t in targets:
            # 파일명 규칙이 {얼굴}_{의상}.png 이므로 앞부분으로 얼굴을 찾는다.
            name = next((n for n in faces if t.stem.startswith(n + "_")), None)
            if name is None:
                print(f"  건너뜀(얼굴을 못 찾음): {t.name}")
                continue
            try:
                path = swap(faces[name], t, out_dir / t.name, feather, shrink, top_trim)
                done += 1
                print(f"[{done}] 저장 완료: {path}")
            except RuntimeError as exc:
                fail += 1
                print(f"  실패: {t.name} — {exc}")
        print(f"완료 {done}건, 실패 {fail}건")
        return

    if not (face and target):
        print(__doc__)
        sys.exit(1)

    out = out or (OUTPUT_DIR / "faceswap" / Path(target).name)
    print("저장 완료:", swap(face, target, out, feather, shrink, top_trim))


if __name__ == "__main__":
    main()

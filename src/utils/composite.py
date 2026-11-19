"""
단순 합성: 1단계 결과에서 인물만 오려내 배경 사진에 그대로 붙인다.

왜 모델을 두 번 부르지 않는가
-----------------------------
2단계를 모델에게 맡겼더니, 모델이 배경과 인물을 "다시 그리면서" 매번 뭔가를
망가뜨렸다:
  - 1단계 결과의 무채색 스튜디오 배경이 회색 사각형 판으로 따라 들어옴
  - 인물이 화면의 1/3 크기로 줄어들고 배경 위에 떠 보임
  - 배경의 색·대비가 바래거나 바닥이 재구성되면서 경계가 생김
  - 카툰체로 전환하면 이음새는 사라지지만 얼굴 유사도가 크게 떨어짐

반면 1단계 결과물 자체는 계속 좋았다. 얼굴·모자·의상·신발이 레퍼런스대로 나온다.
즉 문제는 "합성"이 아니라 "모델이 다시 그린다"는 점이었다. 그래서 2단계에서는
모델을 쓰지 않고, 배경을 제거해 인물만 오린 뒤 배경 사진 위에 직접 얹는다.

이 방식의 장점
  - 1단계 품질이 픽셀 그대로 보존된다. 얼굴이 변하지 않는다.
  - 인물 크기와 위치를 코드로 정확히 통제한다. 프롬프트로 부탁할 필요가 없다.
  - 배경 사진도 손대지 않으므로 색·디테일이 그대로다.
  - 모델 호출이 절반으로 줄어 빨라진다.

한계
  - 인물 쪽 광원이 배경과 다르면 그대로 남는다. 1단계를 정면 균일광으로 뽑기
    때문에 대체로 무난하지만, 역광 배경에서는 어색할 수 있다.
  - 그림자는 진짜 그림자가 아니라 발밑에 그려 넣는 근사치다.

사용법
------
  # 이미 있는 1단계 결과를 배경에 합성
  python -m src.utils.composite --person ../outputs/grid_twopass/step1/test1_king_cloth.png \
      --place data/place/town_2.jpg --out ../outputs/composite/king_town_2.png

  # 1단계 폴더 전체 x 배경 전체를 일괄 합성
  python -m src.utils.composite --batch ../outputs/grid_twopass/step1
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
PLACE_DIR = DATA_DIR / "place"
OUTPUT_DIR = PROJECT_ROOT.parent / "outputs"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}

# 인물 키를 배경 높이의 몇 배로 둘지. 사람이 카메라에서 몇 걸음 앞에 선 전신 사진은
# 대략 프레임 높이의 0.7~0.85를 차지한다. 모델에게 맡겼을 때 0.3까지 줄어들던 것을
# 여기서는 숫자로 고정한다.
DEFAULT_PERSON_HEIGHT = 0.78

# 발이 놓일 위치. 화면 세로 기준 비율이고, 1.0이 맨 아래다. 배경마다 지평선 높이가
# 달라서 배경별로 조정이 필요할 수 있다.
DEFAULT_GROUND_Y = 0.97

# 가로 위치. 0.5가 정중앙.
DEFAULT_CENTER_X = 0.5

# 인물 색을 배경 쪽으로 얼마나 끌어올지. 1단계는 무채색 스튜디오 균일광에서 뽑기
# 때문에, 역광이거나 그늘진 배경에 그대로 얹으면 인물만 도드라진다. 0이면 보정
# 없음, 1이면 배경 통계에 완전히 맞춤(옷 색까지 배경에 물들어 버린다).
DEFAULT_MATCH = 0.35

# 그림자가 뻗는 방향(도). 0이 오른쪽, 90이 아래, 180이 왼쪽. 배경 사진의 기존
# 그림자와 같은 방향으로 주면 접지감이 좋아진다.
DEFAULT_SHADOW_ANGLE = 120.0

_session = None


def _remove_background(img):
    """rembg로 인물만 남기고 알파 채널을 만든다."""
    global _session
    from rembg import new_session, remove

    if _session is None:
        # isnet-general-use가 u2net보다 머리카락·모자 경계를 깔끔하게 딴다.
        _session = new_session("isnet-general-use")
    cut = remove(img, session=_session)
    return cut.convert("RGBA")


def _trim(img):
    """알파가 있는 영역만 남기고 여백을 잘라낸다. 크기 계산의 기준을 맞추기 위함."""
    bbox = img.getchannel("A").getbbox()
    return img.crop(bbox) if bbox else img


def _match_color(person, place, strength):
    """인물의 색·밝기를 배경 통계 쪽으로 strength만큼 끌어온다.

    배경 전체 평균을 쓰면 하늘의 파랑이 섞여 인물이 푸르뎅뎅해진다. 인물에게 실제로
    닿는 빛은 지면과 건물에서 오는 쪽에 가까우므로, 하늘을 뺀 아래쪽 절반만 표본으로
    삼는다. 채널별 평균과 표준편차를 배경 쪽으로 부분 이동시키는 방식이라, strength를
    낮게 두면 옷 색은 유지한 채 전체 톤만 배경에 맞춰진다.
    """
    if strength <= 0:
        return person

    arr = np.asarray(person).astype(np.float32)
    rgb, alpha = arr[..., :3], arr[..., 3]
    mask = alpha > 8
    if not mask.any():
        return person

    bg = np.asarray(place).astype(np.float32)
    bg = bg[bg.shape[0] // 2:]          # 하늘을 뺀 아래쪽 절반

    # 채널별 평균을 그대로 끌어오면 배경의 색이 인물에 그대로 옮겨붙는다. 실제로
    # 그렇게 했더니 잔디·단청의 녹색이 번져서 검은 익선관과 흑화가 초록빛이 되고
    # 얼굴까지 탁해졌다. 인물에게 필요한 것은 배경의 "색"이 아니라 "빛의 세기"이므로,
    # 밝기(휘도)만 배경에 맞추고 색조는 아주 약하게만 건드린다.
    lum_w = np.array([0.299, 0.587, 0.114], dtype=np.float32)
    p_lum = (rgb[..., :3] * lum_w).sum(-1)[mask]
    b_lum = (bg * lum_w).sum(-1)

    pm, ps = p_lum.mean(), p_lum.std() + 1e-6
    bm, bs = b_lum.mean(), b_lum.std() + 1e-6
    scale = 1.0 + strength * (bs / ps - 1.0)
    shift = strength * (bm - pm)

    # 휘도 보정량을 비율로 만들어 세 채널에 똑같이 곱한다. 채널을 따로 건드리지
    # 않으므로 옷과 모자의 고유색이 유지된다.
    new_lum = (p_lum - pm) * scale + pm + shift
    ratio = np.clip(new_lum / np.maximum(p_lum, 1e-3), 0.6, 1.6)
    for c in range(3):
        rgb[..., c][mask] = rgb[..., c][mask] * ratio

    # 색조는 따로, 아주 약하게(휘도 보정의 1/4) 맞춰서 색온도 차이만 줄인다.
    tint = strength * 0.25
    if tint > 0:
        for c in range(3):
            pv = rgb[..., c][mask]
            rgb[..., c][mask] = pv + tint * (bg[..., c].mean() - pv.mean())

    out = np.concatenate([np.clip(rgb, 0, 255), alpha[..., None]], axis=-1)
    return Image.fromarray(out.astype(np.uint8), "RGBA")


def _ground_shadow(size, blur, opacity):
    """발밑에 깔 타원형 그림자. 진짜 그림자가 아니라 접지감을 주기 위한 근사치다.

    타원을 캔버스에 꽉 채워 그린 뒤 블러를 먹이면 가장자리가 잘려서 회색 사각형
    띠처럼 보인다. 블러 반경만큼 여백을 두고 그 안쪽에 타원을 그려야 한다.
    """
    w, h = size
    pad = int(blur * 3)
    layer = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.ellipse([pad, pad, pad + w, pad + h], fill=(0, 0, 0, opacity))
    return layer.filter(ImageFilter.GaussianBlur(blur))


def composite(person_path, place_path, out_path,
              person_height=DEFAULT_PERSON_HEIGHT,
              ground_y=DEFAULT_GROUND_Y,
              center_x=DEFAULT_CENTER_X,
              shadow=True,
              match=DEFAULT_MATCH,
              shadow_angle=DEFAULT_SHADOW_ANGLE):
    place = Image.open(place_path).convert("RGB")
    person = _trim(_remove_background(Image.open(person_path).convert("RGB")))
    person = _match_color(person, place, match)

    pw, ph = place.size
    target_h = int(ph * person_height)
    target_w = max(1, int(person.size[0] * target_h / person.size[1]))
    person = person.resize((target_w, target_h), Image.LANCZOS)

    # 발끝이 ground_y에 오도록 놓는다.
    feet_y = int(ph * ground_y)
    x = int(pw * center_x) - target_w // 2
    y = feet_y - target_h

    canvas = place.copy()

    if shadow:
        # 발 폭 정도의 좁고 납작한 타원을 발밑에 깐다. 인물 전체 폭으로 잡으면
        # 옷자락까지 덮어서 바닥에 큰 얼룩이 생긴다.
        sw = max(8, int(target_w * 0.55))
        sh = max(6, int(target_h * 0.035))
        blur = max(3.0, sh * 0.5)
        foot_x = int(pw * center_x)

        # 배경의 기존 그림자와 같은 방향으로 살짝 밀어서 깐다. 발밑에만 두면
        # 광원 방향이 없어 스티커처럼 보인다.
        rad = np.radians(shadow_angle)
        off_x = int(np.cos(rad) * target_w * 0.22)
        off_y = int(abs(np.sin(rad)) * sh * 0.5)

        cast = _ground_shadow((int(sw * 1.5), sh), blur=blur * 1.6, opacity=55)
        canvas.paste(cast, (foot_x + off_x - cast.size[0] // 2,
                            feet_y + off_y - cast.size[1] // 2), cast)

        contact = _ground_shadow((sw, sh), blur=blur, opacity=95)
        canvas.paste(contact, (foot_x - contact.size[0] // 2,
                               feet_y - contact.size[1] // 2), contact)

    canvas.paste(person, (x, y), person)
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path)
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
    batch_dir = _take(args, "--batch")
    person = _take(args, "--person")
    place = _take(args, "--place")
    out = _take(args, "--out")
    height = float(_take(args, "--height", DEFAULT_PERSON_HEIGHT))
    match = float(_take(args, "--match", DEFAULT_MATCH))
    angle = float(_take(args, "--angle", DEFAULT_SHADOW_ANGLE))
    ground = float(_take(args, "--ground", DEFAULT_GROUND_Y))
    center = float(_take(args, "--center", DEFAULT_CENTER_X))
    no_shadow = "--no-shadow" in args
    if no_shadow:
        args.remove("--no-shadow")

    if args:
        print(f"알 수 없는 인자: {args}")
        print(__doc__)
        sys.exit(1)

    if batch_dir:
        persons = sorted(p for p in Path(batch_dir).iterdir()
                         if p.suffix.lower() in IMAGE_EXTS)
        places = sorted(p for p in PLACE_DIR.iterdir()
                        if p.suffix.lower() in IMAGE_EXTS)
        out_dir = OUTPUT_DIR / "composite"
        total = len(persons) * len(places)
        print(f"총 {total}개 합성 (인물 {len(persons)} x 배경 {len(places)})")
        n = 0
        for pp in persons:
            for pl in places:
                path = out_dir / f"{pp.stem}_{pl.stem}.png"
                composite(pp, pl, path, height, ground, center, not no_shadow,
                          match, angle)
                n += 1
                print(f"[{n}/{total}] 저장 완료: {path}")
        return

    if not (person and place):
        print(__doc__)
        sys.exit(1)

    out = out or (OUTPUT_DIR / "composite" /
                  f"{Path(person).stem}_{Path(place).stem}.png")
    print("저장 완료:", composite(person, place, out, height, ground, center,
                               not no_shadow, match, angle))


if __name__ == "__main__":
    main()

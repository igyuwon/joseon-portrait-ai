"""승인된 배경·의상·화풍 조회.

가이드 §2.1의 권장안대로 클라이언트는 ID만 보내고, 의상·배경 이미지와 프롬프트는
전부 서버 안에서 결정한다. 클라이언트가 이미지나 프롬프트를 치환할 수 없어야 §11의
"승인된 ID 외 프리셋/자유 프롬프트 거부"를 만족한다.

API 명세서 v0.4부터 요청은 background_id·costume_id·style_id 세 값을 따로 고른다
(그 전까지는 의상×배경 조합 하나를 preset_id로 받았다. 구 ID는 LEGACY_PRESETS에
스크립트용 별칭으로만 남겼다). 의상 ID의 MALE/FEMALE은 의상 계열 이름일 뿐 관람객
성별 제한이 아니다. 누구나 어느 값이든 고를 수 있으므로 프롬프트도 성별 표현 없이
"the person"으로 쓴다.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

from ..config.settings import get_settings


class CostumeId(str, Enum):
    # 의례 프리셋(2026-10-20). outputs/ceremony_assets/README.md 참고.
    # 포 의상 2종(NAVY_ROBE_GAT·RED_ROBE_GACHE)은 2026-11-16 자산과 함께 제거했다.
    DOL_MALE = "DOL_MALE"                # 돌잔치 아기(남): 색동저고리·전복 + 복건
    DOL_FEMALE = "DOL_FEMALE"            # 돌잔치 아기(여): 색동저고리·당의 + 조바위
    CHORYE_MALE = "CHORYE_MALE"          # 신랑: 청색 단령·쌍학 흉배 + 사모
    CHORYE_FEMALE = "CHORYE_FEMALE"      # 신부: 홍색 활옷·한삼 + 화관
    HWANGAP_MALE = "HWANGAP_MALE"        # 환갑 남성: 남색 단령·학 흉배 + 사모
    HWANGAP_FEMALE = "HWANGAP_FEMALE"    # 환갑 여성: 녹색 원삼·색동 + 족두리


class BackgroundId(str, Enum):
    # 궁궐·골목 배경 4종(PALACE_COURTYARD·PALACE_GATE·THRONE_HALL·HANOK_ALLEY)은 2026-11-16
    # 자산과 함께 제거했다.
    DOL = "DOL"                              # 돌잔치: 돌상·돌잡이·화조도 병풍
    CHORYE = "CHORYE"                        # 초례청: 초례상·기러기·차양
    HWANGAP = "HWANGAP"                      # 환갑잔치: 고임상·십장생 병풍


# 가이드 §5의 고정 합성 프롬프트(PoC용). 프롬프트도 ID로 관리해서 어떤 버전으로
# 생성했는지 추적할 수 있게 한다(§8-6 모델·프리셋 버전 기록).
PROMPTS: dict[str, str] = {
    # 검증된 문안(P1, V1)을 성별 중립으로 바꾼 것. compose_scene의 입력 순서
    # [배경, 얼굴, 의상]에 맞춰 image 1 = 배경, image 2 = 얼굴, image 3 = 의상으로
    # 참조한다.
    #
    # 조명·그림자·원근 지시를 일부러 넣지 않았다. 넣어도 모델이 알아서 잘 하고,
    # 넣으면 그만큼 얼굴 지시의 비중이 줄어 얼굴이 덜 닮게 나온다. 실제로 그 문구를
    # 걷어냈더니 모델이 얼굴을 더 크게 그렸고(114px → 157px) 이목구비도 원본에
    # 가까워졌다. 문구를 더하는 것이 아니라 덜어내는 쪽이 통했다.
    #
    # 얼굴 고정 문구는 맨 뒤에 둔다 — 뒤에 오는 문장이 더 세게 반영된다.
    #
    # 성별 표현(man/woman, his/her)을 쓰지 않는다. 의상은 성별과 무관하게 고르므로
    # 프롬프트가 성별을 단정하면 얼굴과 어긋날 수 있다. {placement}는 배경에 따라
    # 채운다.
    #
    # 입력 사진의 이어폰이 결과에 그대로 옮겨진다(assets/faces/kevin.jpg → 귀에
    # 에어팟). 프롬프트로는 못 지운다 — 2026-10-15 같은 시드로 4가지를 시험했으나
    # 전부 남았다: "Their ears are bare"를 얼굴 문구 앞/맨 끝에, "bare skin from the
    # top of the ear down to the earlobe", 얼굴 복사 목록에 "the same bare ears".
    # 얼굴 문구의 feature-for-feature 복사가 귀까지 끌고 가므로 문장 하나로는 못
    # 이긴다. 지우려면 입력 전처리나 입력 거부로 풀어야 한다.
    "JOSEON_ROYAL_PORTRAIT_V2": (
        "Use image 1 as the scene. The person from image 2 {placement}, "
        "wearing the garments and headwear from image 3. "
        "A waist-up portrait: their head and upper body fill most of the frame. "
        "This is a photograph of the person in image 2 and of nobody else. "
        "Their face "
        "is copied from image 2 feature for feature: the same eye shape and the "
        "same distance between the eyes, the same eyelids and eye corners, the "
        "same eyebrow shape and thickness, the same nose length, width and tip, "
        "the same lips and mouth width, the same cheeks and their fullness, the "
        "same chin and jawline, the same face width and the same face length, "
        "the same skin and the same age. Anyone who knows them recognises them "
        "instantly."
    ),
}


# 의례 프리셋(초례·환갑) 전용. 2026-10-23 돌잔치(JOSEON_DOL_CHILD_V2) 구조로 다시 썼다.
#
# 이전 문안은 ROYAL_PORTRAIT_V2의 긴 얼굴 복사 문장(볼·턱·얼굴 폭/길이·"same age"까지)을 그대로 썼는데,
# 그 문장이 입력 사진의 악세서리(모자·선글라스)와 나이까지 함께 붙잡았다. 돌잔치처럼 눈·눈썹·코·입·피부만
# 적자 won 사진의 선글라스가 6/6 사라지고 환갑은 4/4 60대로 읽혔으며 닮음은 유지됐다
# (outputs/ceremony_v2, scripts/ceremony_v2_probe.py). 그 위에 덧붙였던 scope·headwear 문구들은 전부
# 효과가 없었다 — 문구를 더하는 게 아니라 덜어내는 쪽이 통했다(docs §2와 같은 결론).
#
# 프롬프트 ID는 그대로 둔다(결과 메타데이터·테스트 호환). 본문 버전은 이 주석으로 추적한다.
_FACE_SHORT = ("the same eye shape and the same distance between the eyes, the same eyelids and eye "
               "corners, the same eyebrow shape, the same nose tip, the same lips and mouth, the same skin")

PROMPTS["JOSEON_CEREMONY_V1"] = (
    "Use image 1 as the scene. The person from image 2 {placement}, wearing the garments and "
    "headwear from image 3. This is a photograph of the person in image 2 and of nobody else. "
    f"Their face carries their features from image 2: {_FACE_SHORT}. "
    "Anyone who knows them recognises them instantly."
)

# 환갑: "appears as themselves at sixty" 구문(돌잔치의 "appears as a one-year-old baby"와 같은 꼴).
# 이전의 "same age" 치환 + 노화 묘사 강화(1차·2차)는 40대 후반 인상에서 멈췄다. 얼굴 문장을 줄이고
# 나이를 "appears as"로 앞에 두자 60대로 읽혔다.
PROMPTS["JOSEON_HWANGAP_V1"] = (
    "Use image 1 as the scene. The person from image 2 appears as themselves at sixty years old "
    "{placement}, wearing the garments and headwear from image 3. This is a photograph of the "
    "person in image 2 at sixty and of nobody else. The elder's face carries their features from "
    f"image 2: {_FACE_SHORT.replace('the same skin', 'the same skin tone')}, with the grey hair, "
    "deep wrinkles and softened jawline of sixty years. Anyone who knows them sees them in this "
    "elder instantly."
)
assert PROMPTS["JOSEON_HWANGAP_V1"].count("sixty") == 3

# 초례 남 전용(2026-11-24 사용자 결정). 의례 본문 끝에 머리쓰개 문장 하나를 덧붙였다.
# 초례 남은 사진에 따라 사모에 갓 챙이 섞였다(H200·13번 모두 8장 중 1장). H200에서 변형 5종을 비교하니
# 이 문장을 맨 끝에 둔 것이 8장 모두 사모로 나왔고 구도(상 뒤에 선 모습)도 그대로였다. 같은 뜻을 의상 구절에
# 넣은 것("exactly one hat …")이나 배치 문구를 바꾼 것은 오히려 나빠지거나 인물이 상 앞으로 나왔다
# (outputs/runpod_h200_2026-11-24b/chorye_fix). 머리쓰개의 이름·생김새는 여전히 적지 않는다.
# 부작용: 안경 쓴 사진 한 장에서 안경이 빠졌다(8장 중 1장).
_HEADWEAR_TAIL = " Their headwear is the headwear from image 3, in the same shape it has there."
PROMPTS["JOSEON_CEREMONY_MALE_V1"] = PROMPTS["JOSEON_CEREMONY_V1"] + _HEADWEAR_TAIL

# 돌잔치 프리셋 전용. 관람객을 "돌을 맞은 아기"로 그린다(2026-10-20 요청). 얼굴 복사
# 목록은 그대로 두되(이목구비가 본인 것이어야 하므로) 나이·얼굴 길이·볼 살 문구는 아기
# 비례와 충돌해서 뺐다. "same age"가 들어 있으면 아기로 바뀌지 않는다.
#
# V2: "아기로 나타난다(appears as)" 뒤에 자세·위치를 {placement}(배경 쪽)로 둔다. V1("상 뒤
# 마루에 앉아 … 자기 돌잔치에 온 아기의 모습으로")은 아기를 상 앞 바닥에 앉히고 "잔치" 때문에
# 가랜드·풍선을 지어냈다. 변형 4종 비교(outputs/dol_prompt) 후 사용자가 "돌상에 앉은" 문구를 골랐다.
PROMPTS["JOSEON_DOL_CHILD_V2"] = (
    "Use image 1 as the scene. The person from image 2 appears as a one-year-old baby "
    "{placement}, wearing the garments and headwear from image 3. "
    "This is a photograph of the person in image 2 as a baby and of nobody else. "
    "The baby's face carries their features from image 2: the same eye shape and the "
    "same distance between the eyes, the same eyelids and eye corners, the same eyebrow "
    "shape, the same nose tip, the same lips and mouth, the same skin. Anyone who knows "
    "them sees them in this baby instantly."
)

# 1단계(의상 입히기) 전용 프롬프트. JOSEON_MODE=composite·twopass에서만 쓴다.
#
# 위 PROMPTS는 "얼굴+의상+배경을 한 번에" 그리는 전체 장면용이다. 1단계는 배경
# 없이 의상만 입히므로 배경 이야기가 없는 별도 프롬프트를 쓴다.
#
# 문구 규칙은 상위 폴더 README의 "프롬프트 설계 원칙"을 따른다. 특히 모자·신발의
# 형태를 글로 묘사하지 않는다 — 레퍼런스 이미지가 이미 갖고 있고, 글로 쓰면 오히려
# 망가진다. 의상에 실제로 모자가 있을 때만 "쓰고 있다"는 사실 한 문장을 덧붙인다.
STAGE1_PROMPTS: dict[str, str] = {
    "JOSEON_ROYAL_PORTRAIT_V2": (
        "A photorealistic full-body photograph of the person from the first "
        "photo, wearing the complete outfit from the second photo, standing "
        "against a plain light grey studio background with soft even frontal "
        "light. They stand facing the camera, both feet planted, arms relaxed at "
        "their sides, their whole body in frame from the top of their head down "
        "to their shoes. The outfit is the outfit in the second photo, garment for "
        "garment: the same colours at the same saturation, the same layers worn "
        "the same way, and every embroidered motif, patterned band and ornament "
        "in the same place at the same size. The only clothing in this picture "
        "comes from the second photo. Their face keeps the features it has in the "
        "first photo, at the same age and the same proportions."
    ),
}

# 2단계(배경에 넣기) 전용 프롬프트. JOSEON_MODE=twopass에서만 쓴다.
#
# 얼굴과 의상은 1단계 결과(image 2)에 이미 정해져 있으므로 "image 2 그대로"만
# 요구한다. 위치·구도 문장은 전체 장면 프롬프트와 같게 맞춰 결과를 비교할 수 있게
# 했다. 얼굴 고정 문장은 맨 뒤에 둔다.
STAGE2_PROMPTS: dict[str, str] = {
    "JOSEON_ROYAL_PORTRAIT_V2": (
        "Use image 1 as the scene. The person from image 2 {placement}. "
        "A waist-up portrait: their head and upper body fill most of the frame. "
        "They keep the garments and headwear they wear in image 2. "
        "This is a photograph of the person in image 2 and of nobody else: the "
        "same face, feature for feature, at the same age."
    ),
}

# V3 = V2의 첫 문장에 "배경은 인물 뒤에 있는 그대로"를 더한 것. 2026-10-19 시드 4 ×
# 얼굴 2 × 프리셋 2(갓·가체) = 16장 × 변형 9종을 비교한 결과(outputs/prompt_v3*/README):
# - 이 구절은 구도 문장이 배경을 날리는 상황(6/16)에서 소실을 0으로 막았고 부작용이
#   없었다. V2 대비 구도 편차가 줄어(얼굴 높이 σ 64→45) 갓 잘림·전신 원경이 줄었다.
# - 구도 문장("waist sits at the bottom edge" 등)은 어떤 형태든 가체에서 얼굴을 image 3의
#   빈 얼굴로 바꾸고 어깨만 키운다. 인물 크기는 프롬프트로 키우지 않는다.
# - 얼굴 목록을 한 문장으로 줄이면 의상 충실도가 무너진다(자수 단령 → 밋밋한 포).
#   목록은 얼굴만이 아니라 "레퍼런스를 꼼꼼히 베껴라"는 전체 태도를 유지시킨다.
PROMPTS["JOSEON_ROYAL_PORTRAIT_V3"] = PROMPTS["JOSEON_ROYAL_PORTRAIT_V2"].replace(
    "Use image 1 as the scene. ",
    "Use image 1 as the scene: it stays exactly as it is behind them. ")
# 1·2단계 프롬프트는 V3에서 바꾼 것이 없다(compose 경로만 실험했다).
STAGE1_PROMPTS["JOSEON_ROYAL_PORTRAIT_V3"] = STAGE1_PROMPTS["JOSEON_ROYAL_PORTRAIT_V2"]
STAGE2_PROMPTS["JOSEON_ROYAL_PORTRAIT_V3"] = STAGE2_PROMPTS["JOSEON_ROYAL_PORTRAIT_V2"]

# 돌잔치 프롬프트는 compose 경로만 다르다. 1·2단계는 기본과 같게 둔다.
STAGE1_PROMPTS["JOSEON_DOL_CHILD_V2"] = STAGE1_PROMPTS["JOSEON_ROYAL_PORTRAIT_V2"]
STAGE2_PROMPTS["JOSEON_DOL_CHILD_V2"] = STAGE2_PROMPTS["JOSEON_ROYAL_PORTRAIT_V2"]
STAGE1_PROMPTS["JOSEON_CEREMONY_V1"] = STAGE1_PROMPTS["JOSEON_ROYAL_PORTRAIT_V2"]
STAGE2_PROMPTS["JOSEON_CEREMONY_V1"] = STAGE2_PROMPTS["JOSEON_ROYAL_PORTRAIT_V2"]
STAGE1_PROMPTS["JOSEON_CEREMONY_MALE_V1"] = STAGE1_PROMPTS["JOSEON_ROYAL_PORTRAIT_V2"]
STAGE2_PROMPTS["JOSEON_CEREMONY_MALE_V1"] = STAGE2_PROMPTS["JOSEON_ROYAL_PORTRAIT_V2"]
STAGE1_PROMPTS["JOSEON_HWANGAP_V1"] = STAGE1_PROMPTS["JOSEON_ROYAL_PORTRAIT_V2"]
STAGE2_PROMPTS["JOSEON_HWANGAP_V1"] = STAGE2_PROMPTS["JOSEON_ROYAL_PORTRAIT_V2"]

# 의상에 머리장식이 포함된 프리셋. 1단계 프롬프트에 존재 사실만 덧붙인다.
_HEADWEAR_CLAUSE = " They are also wearing the headwear from the second photo on their head."

# 전체 장면 프롬프트(PROMPTS)의 의상 구절. 의상 이미지에 머리쓰개가 없는 프리셋은 이 구절을
# _wear_clause()가 "옷은 image 3, 모자는 글로"로 바꿔 쓴다.
_WEAR_IMAGE3 = "wearing the garments and headwear from image 3"

# 머리쓰개를 글로 지정하는 길(headwear=)은 남겨 두되 현재 쓰는 의상은 없다. 2026-11-05 실험
# (outputs/costume_v2, 남자 얼굴 5명): 의상 이미지에서 사모를 빼고 글로 적으면 — 생김새 묘사 2종,
# 이름만("a samo") — 15장 전부 갓(챙 넓은 모자)으로 그려졌다. 반대로 사모가 들어 있는 의상 이미지는
# 9/9 사모로 나왔다. 머리쓰개는 글이 아니라 image 3에 넣어야 한다.


@dataclass(frozen=True)
class _CostumeSpec:
    image: str
    # 의상 이미지(image 3)에 머리쓰개가 들어 있는가. False면 headwear 문구를 쓰지 않거나
    # headwear(글)로 대신한다.
    has_headwear: bool = True
    # 이미지에 없는 머리쓰개를 글로 지정할 때. has_headwear=False와 함께 쓴다.
    headwear: str | None = None

    def __post_init__(self) -> None:
        assert not (self.has_headwear and self.headwear), self.image


# 의상 이미지는 3:4 세로다(§2.3). 성별 구분 없이 누구나 고를 수 있다.
_COSTUMES: dict[CostumeId, _CostumeSpec] = {
    # 의례 의상 6종: 2026-11-05 사용자 제공 전신 이미지. 원본은 투명 배경 RGBA(assets/src/)이고
    # 운영 파일은 흰색 위에 합성해 1072×1440으로 맞춘 것 — 생성기가 .convert("RGB")로 읽어 투명이
    # 검정이 되기 때문. 얼굴 자리는 흰 구멍. 10-27 시안은 assets/archive/. 전부 머리쓰개를 포함한다
    # (초례·환갑 남은 사모): 합성 프롬프트의 "headwear from image 3"가 입력 사진의 머리·모자를 덮을
    # 것이 있어야 하고(outputs/accessories 실험), 사모는 글로 지정하면 갓이 된다(위 주석).
    CostumeId.DOL_MALE: _CostumeSpec("costume_dol_male.png"),
    CostumeId.DOL_FEMALE: _CostumeSpec("costume_dol_female.png"),
    CostumeId.CHORYE_MALE: _CostumeSpec("costume_chorye_male.png"),
    CostumeId.CHORYE_FEMALE: _CostumeSpec("costume_chorye_female.png"),
    CostumeId.HWANGAP_MALE: _CostumeSpec("costume_hwangap_male.png"),
    CostumeId.HWANGAP_FEMALE: _CostumeSpec("costume_hwangap_female.png"),
}


def _wear_clause(costume_id: CostumeId) -> str:
    """전체 장면 프롬프트의 의상 구절. 머리쓰개를 글로 지정한 의상은 그 문구로 바꾼다."""
    spec = _COSTUMES[costume_id]
    if spec.headwear:
        return f"wearing the garments from image 3 and, on their head, {spec.headwear}"
    return _WEAR_IMAGE3


@dataclass(frozen=True)
class _BackgroundSpec:
    image: str
    # 인물이 장면 어디에 서는지. 배경마다 바닥이 달라서 한 문구로 쓰면 돌길이 없는
    # 배경에 돌길을 그려 넣는다.
    placement: str


# 배경 이미지는 3:4 세로다(§2.3).
_BACKGROUNDS: dict[BackgroundId, _BackgroundSpec] = {
    # 의례 배경 3종(모델 생성, 1072×1440).
    #
    # 배치 문구에 상(table)을 넣으면 안 된다. "상 뒤에 선다"로 썼더니 모델이 상을 다 담으려고
    # 카메라를 물려 24장 중 22장이 전신 원경이 됐다(얼굴 폭 125px, 궁궐 프리셋의 1/3).
    # "병풍 앞에 선다"로 상 언급을 빼자 허리 위 구도로 돌아왔다(163~569px, 6/6).
    # "상이 허리 높이에 오게"는 시드에 따라 입력 인물이 한 명 더 그려지는 등 불안정했다
    # (outputs/ceremony_placement/README.md).
    #
    # 돌잔치는 예외로 상을 둔다: 아기가 돌상 뒤에 앉는 것이 전통 구도이고, 아기 프롬프트
    # (JOSEON_DOL_CHILD_V1)와 함께 쓰면 상이 프레임 아래쪽에 들어오면서도 얼굴이 285~366px로
    # 충분히 크게 나왔다.
    #
    # 2026-10-20 사용자 제공 자산 기준 바닥: 돌잔치 = 마루(나무), 초례·환갑 = 돗자리(woven mat).
    # 바닥을 적어 두면 모델이 발밑에 돌길 같은 것을 지어내지 않는다.
    BackgroundId.DOL: _BackgroundSpec(
        "background_dol.png",
        "seated at the first-birthday table in image 1, facing the camera, the table top in "
        "front of them at chest height"),
    # 초례: 변형 4종 비교(outputs/chorye_prompt) 후 사용자가 "초례상에 서서" 문구를 골랐다.
    # 바닥·병풍만 적던 문구는 인물이 상 앞에 서서 상을 가렸고, 상을 적자 상 뒤에 서서
    # 기러기·초가 앞에 놓인다.
    # 2026-10-23: 돌잔치처럼 상판 높이를 적는다(서 있을 때 허리 높이). 인물이 상에 붙어 허리 위 구도가 된다.
    BackgroundId.CHORYE: _BackgroundSpec(
        "background_chorye.png",
        "standing at the wedding table in image 1, facing the camera, the table top in front of "
        "them at waist height"),
    # 환갑: 상 뒤에 자연스럽게 앉는다(2026-10-23 사용자 요청). 처음엔 초례처럼 "상 앞에 선다"로 했으나
    # 3차 자산의 고임상이 가슴 높이까지 올라와 서 있어도 앉은 것처럼 보였다. 전통 환갑상 구도(주인공이
    # 상 뒤에 앉음)와도 맞으므로 앉은 자세로 확정. 바닥은 돗자리.
    # 2026-10-23: 상판 높이를 가슴으로(돌잔치와 동일). 얼굴이 더 크게 나온다(selfie 환갑 남 108→138px).
    BackgroundId.HWANGAP: _BackgroundSpec(
        "background_hwangap.png",
        "seated on the woven mat behind the banquet table in image 1, facing the camera, the "
        "table top in front of them at chest height"),
}

# 배경의 배치 문구를 특정 의상에서만 바꿀 때 쓴다(배경, 의상) → 문구.
# 환갑 남: "on the woven mat"를 뺐다. 이 문구가 있으면 사모에 갓 챙이 더 자주 섞였다(같은 본문으로
# 3/8 → 5/8, 2026-11-24). 환갑 여와 다른 의상은 배경의 기본 문구를 그대로 쓴다.
_PLACEMENT_OVERRIDES: dict[tuple[BackgroundId, CostumeId], str] = {
    (BackgroundId.HWANGAP, CostumeId.HWANGAP_MALE): (
        "seated behind the banquet table in image 1, facing the camera, the table top in front "
        "of them at chest height"),
}

# _COSTUME_PROMPTS에 없는 의상이 쓰는 기본 본문 프롬프트. 지금은 모든 의상이 _COSTUME_PROMPTS에
# 있어 쓰이지 않는다(포 의상 2종이 쓰던 것). 1·2단계 프롬프트의 원본이라 정의는 남겨 둔다.
_PROMPT_ID = "JOSEON_ROYAL_PORTRAIT_V3"


# 화풍(style_id). 2026-10-29 사용자가 준 화풍 프롬프트 3종을 옮긴 것이다. 원문은 환갑 남성
# 프리셋 한 장을 기준으로 쓰여 있어서, 프리셋마다 달라야 하는 문구(60세·자주색 포·고임상)는
# 뺐다 — 그 부분은 각 프리셋의 본문 프롬프트와 {placement}가 이미 맡는다. 원문의 INPUTS·SCENE
# LOCK 단락도 같은 이유로 넣지 않았다.
#
# 결합 방식: 본문 프롬프트의 "This is a photograph of …" 문장 앞에 화풍 문단을 끼운다. 그래야
# 얼굴 고정 문장이 여전히 맨 뒤에 온다(뒤 문장이 세다). 사진이 아닌 화풍에서는 그 문장의
# "photograph"를 "picture"로 바꿔 화풍 지시와 모순되지 않게 한다. 1단계(의상 입히기) 프롬프트는
# 화풍을 타지 않는다 — 배경 없는 중간 산출물이고 2단계에서 화풍을 입힌다.
#
# 주의: 화풍 문단은 본문보다 길어서 얼굴 닮음을 끌어내릴 수 있다(위 V2 주석: 조명·그림자 지시를
# 넣으면 얼굴이 덜 닮는다). L40S 실험(2026-10-29)에서도 장면 전체를 그림으로 바꾸면 얼굴이
# 일반 얼굴로 바뀌었다. 문안은 실험 결과에 따라 여기서만 고치면 된다. clause를 빈 문자열로
# 두면 본문 프롬프트 그대로다.
#
# ID 이름은 API 명세서 v0.4 표 1-10을 그대로 쓴다(REALISTIC·ORIENTAL_PAINTING·ANIMATION).
# 명세가 "ID 값은 지금 정한 대로 유지한다"고 백엔드에 약속했으므로 여기서 이름을 바꾸면 안 된다.
# (2026-11-03: 임시 이름 PHOTOREAL_V1·KOREAN_INK_COLOR_V1·KOREAN_2D_ANIMATION_V1로 올라가
# 백엔드 접수가 전부 404 UNKNOWN_STYLE로 실패한 일이 있었다.)
_STYLE_MARKER = "This is a photograph of"


@dataclass(frozen=True)
class _StyleSpec:
    clause: str
    photographic: bool = False   # False면 "photograph" → "picture"


DEFAULT_STYLE_ID = "REALISTIC"

# 실사 문단에는 "embroidery threads"(자수 실)를 쓰지 않는다. 이 표현이 있으면 무늬 없는 옷에 자수가 그려졌다:
# 환갑 남(남색 단령)의 어깨에 의상 이미지에 없는 금색 자수가 16장 중 5~7장 생겼고, 표현을 빼자 16장 중 0장이
# 됐다(2026-11-25, H200, outputs/prompt_fix_2026-11-25 의 A1·A2).
STYLES: dict[str, _StyleSpec] = {
    "REALISTIC": _StyleSpec(photographic=True, clause=(
        "Photorealistic professional studio photography. Lifelike skin pores and fine "
        "wrinkles, silk sheen with believable fabric behavior, natural "
        "cast shadows and consistent warm indoor light. Front-facing normal-lens perspective, "
        "balanced exposure and realistic depth, detailed props and wooden textures. Preserve "
        "background photographic realism; do not repaint or redesign any object. No "
        "illustration, brushwork, cel shading, CGI, overly smooth plastic skin, or caricature.")),
    "ORIENTAL_PAINTING": _StyleSpec(clause=(
        "Convert the ENTIRE finished scene into a unified traditional Korean ink-and-color "
        "painting (sumuk-damchae) on lightly textured hanji paper. Fine hand-controlled "
        "charcoal-ink contour lines, subtle variation in ink pressure, gentle matte washes, "
        "restrained layered mineral pigments and small handmade brush irregularities. Stable "
        "style palette: deep indigo, muted jade, faded vermilion, warm ochre, ivory and "
        "charcoal, while retaining the original costume colors and the recognizable colors of "
        "the scene. Natural facial anatomy, simplified but identifiable features, no "
        "idealization. Same brush density, outline thickness, paper grain and muted pigment "
        "saturation on FACE, CLOTHES, PROPS, FURNITURE and BACKGROUND. Keep the figure, "
        "furniture and props geometrically consistent with image 1. No photography, no anime, "
        "no glossy digital gradients, no random watercolor splatters, no 3D or mixed media.")),
    "ANIMATION": _StyleSpec(clause=(
        "Render the ENTIRE finished scene in a unified high-quality hand-drawn 2D historical "
        "animation style. Clean smooth dark-brown/charcoal contour lines of consistent "
        "fine-to-medium width, restrained 2-3 tone cel shading, simple planar shadows, matte "
        "flat color fills, warm soft highlights and detailed but controlled textile patterns. "
        "Stable style palette: deep navy, warm wood brown, cream ivory, muted jade, soft "
        "vermilion and antique gold; retain the source garment colors and the bright colors of "
        "the scene. Respect the person's natural facial proportions; gentle natural expression, "
        "no enlarged eyes. Apply identical line quality and shading logic to FACE, CLOTHES, "
        "PROPS, FURNITURE and BACKGROUND. Keep the exact source camera angle and scene "
        "geometry. No photorealistic skin, no painterly watercolor, no 3D CGI, no chibi, no "
        "oversized eyes, no style mixing.")),
}

# 명세 v0.4 표 1-10에서 "준비 중"으로 적힌 화풍을 API에서 404 UNKNOWN_STYLE로 막는 집합
# (명세 1.5절 "준비 중인 화풍 포함"). 2026-11-03 결정: 서비스 연동 개발이 먼저라 세 화풍을
# 모두 열어 둔다(비어 있음). 동양화·애니메이션은 얼굴 닮음을 계속 고도화 중이라 결과가 바뀔 수
# 있다. 다시 막으려면 여기에 ID를 넣는다. 실험 스크립트·테스트는 resolve(..., allow_pending=True)
# 또는 get_preset()으로 막힌 화풍도 쓸 수 있다.
PENDING_STYLE_IDS: frozenset[str] = frozenset()
assert PENDING_STYLE_IDS <= STYLES.keys() and DEFAULT_STYLE_ID not in PENDING_STYLE_IDS

# 화풍 문단을 끼울 자리가 모든 본문·2단계 프롬프트에 정확히 하나 있어야 한다. 기동 때 잡는다.
for _pid, _text in [*PROMPTS.items(), *STAGE2_PROMPTS.items()]:
    assert _text.count(_STYLE_MARKER) == 1, f"{_pid}: '{_STYLE_MARKER}' 문장이 1개여야 한다"


# 실사가 아닌 화풍은 두 번에 나눠 만든다(2026-11-25 사용자 제안: "실사에서 화풍만 바꾸는" 방식).
#   1) 같은 배경·의상을 실사 프롬프트로 한 장 만든다(Preset.photo_prompt).
#   2) 그 한 장만 모델에 넣고 화풍 문단 + 아래 문장으로 다시 그린다(Preset.restyle_prompt).
# 화풍 문단을 본문에 끼워 한 번에 그리면 동양화에서 얼굴이 비거나 눈이 없었고(초례 남 8장 중 2~8장, 문구 변형
# 8종 모두), 애니메이션에서는 머리쓰개가 갓으로 바뀌거나 빠졌다. 두 번에 나누자 동양화 16장 모두 얼굴이 나왔다
# (H200, outputs/prompt_fix_2026-11-25). 시간은 H200에서 건당 약 10초 → 약 14초.
# 지킬 것을 나열할 때 물건 이름을 적지 않는다. "glasses"를 넣었더니 16장 전부에 안경이 그려졌다.
_RESTYLE_KEEP = (" Keep the person, their face, headwear, garments, pose and every object exactly as they "
                 "are in image 1; change only the rendering style.")


def _apply_style(text: str, style_id: str) -> str:
    style = STYLES[style_id]
    marker = _STYLE_MARKER if style.photographic else "This is a picture of"
    prefix = f"{style.clause} " if style.clause else ""
    return text.replace(_STYLE_MARKER, prefix + marker)


@dataclass(frozen=True)
class Preset:
    """한 번의 생성에 쓰는 배경·의상·화풍 조합. 요청의 세 ID를 서버 자산·프롬프트로 푼 것."""

    costume_id: CostumeId
    background_id: BackgroundId
    costume_path: Path
    background_path: Path
    prompt_id: str
    style_id: str = DEFAULT_STYLE_ID

    @property
    def _placement(self) -> str:
        return _PLACEMENT_OVERRIDES.get((self.background_id, self.costume_id),
                                        _BACKGROUNDS[self.background_id].placement)

    @property
    def prompt(self) -> str:
        """승인된 전체 장면 프롬프트(가이드 §5)에 의상 구절·화풍 문단을 끼운 것."""
        text = PROMPTS[self.prompt_id]
        assert _WEAR_IMAGE3 in text, self.prompt_id
        text = text.replace(_WEAR_IMAGE3, _wear_clause(self.costume_id))
        return _apply_style(text.format(placement=self._placement), self.style_id)

    @property
    def photo_prompt(self) -> str:
        """같은 배경·의상의 실사 프롬프트. 실사가 아닌 화풍을 두 번에 나눠 만들 때의 1단계."""
        return replace(self, style_id=DEFAULT_STYLE_ID).prompt

    @property
    def restyle_prompt(self) -> str | None:
        """완성된 실사 한 장(image 1)의 화풍만 바꾸는 프롬프트. 실사 화풍이면 None."""
        style = STYLES[self.style_id]
        if style.photographic:
            return None
        return style.clause + _RESTYLE_KEEP

    @property
    def scene_prompt(self) -> str:
        """2단계(배경에 넣기)용 프롬프트. 화풍은 여기서 입힌다."""
        return _apply_style(STAGE2_PROMPTS[self.prompt_id].format(placement=self._placement),
                            self.style_id)

    @property
    def costume_prompt(self) -> str:
        """1단계(의상 입히기)용 프롬프트."""
        base = STAGE1_PROMPTS[self.prompt_id]
        spec = _COSTUMES[self.costume_id]
        if spec.has_headwear:
            return base + _HEADWEAR_CLAUSE
        if spec.headwear:
            return base + f" They are also wearing {spec.headwear} on their head."
        return base


class UnknownBackgroundError(LookupError):
    """승인 목록에 없는 background_id."""


class UnknownCostumeError(LookupError):
    """승인 목록에 없는 costume_id."""


class UnknownStyleError(LookupError):
    """승인 목록에 없는 style_id."""


class UnknownPresetError(LookupError):
    """구 preset_id 별칭 목록에 없는 값(스크립트 전용 경로)."""


# 본문 프롬프트는 의상이 정한다. 돌복은 관람객을 돌 아기로, 환갑 의상은 60세로 그리는
# 프롬프트가 필요하고, 그 지시는 의상(연령대가 드러나는 옷)에 묶여 있기 때문이다. 배경은
# {placement} 문구만 바꾼다(_BACKGROUNDS).
#
# 환갑 남은 60세 지시를 쓰지 않는다(2026-11-24 사용자 결정: "나이 지시 빼고 사모 제대로 나오게").
# 나이 지시가 셀수록 의상 이미지의 사모 대신 갓(챙 넓은 모자)이 그려졌다. 8077 API, 시드 2024,
# 얼굴 4장 + 좌우 반전 4장에서 사모가 의상 이미지대로 나온 장수(outputs/hwangap_male_fix):
#   JOSEON_HWANGAP_V1 그대로 1/8 → "elder"·"grey hair" 제거 3/8 → 거기서 돗자리 문구도 제거 5/8
#   → 나이를 얼굴 문장에만 6/8(60대로 보이지 않음) → 나이 지시 없음 7/8.
# 환갑 여는 가체가 그대로 나와 60세 본문(JOSEON_HWANGAP_V1)을 유지한다.
#
# 환갑 남도 초례 남과 같은 본문(끝에 머리쓰개 문장)을 쓴다(2026-11-25). 문장이 없을 때 H200에서 16장 중 1장이
# 갓 챙으로 나왔고, 넣자 16장 모두 사모였다. 안경도 4장 모두 유지됐다(outputs/prompt_fix_2026-11-25 의 A0·A2).
_COSTUME_PROMPTS: dict[CostumeId, str] = {
    CostumeId.DOL_MALE: "JOSEON_DOL_CHILD_V2",
    CostumeId.DOL_FEMALE: "JOSEON_DOL_CHILD_V2",
    CostumeId.CHORYE_MALE: "JOSEON_CEREMONY_MALE_V1",
    CostumeId.CHORYE_FEMALE: "JOSEON_CEREMONY_V1",
    CostumeId.HWANGAP_MALE: "JOSEON_CEREMONY_MALE_V1",
    CostumeId.HWANGAP_FEMALE: "JOSEON_HWANGAP_V1",
}


def resolve(background_id: str, costume_id: str, style_id: str, *,
            allow_pending: bool = False) -> Preset:
    """API 명세서 v0.4 IMG-001의 세 ID를 Preset으로 푼다.

    검사 순서는 명세 1.5절대로 background → costume → style이며, 처음 틀린 것 하나만
    예외로 올린다. 세 값은 독립이라 어떤 조합이든 유효하다(명세 2.2절). 준비 중 화풍
    (PENDING_STYLE_IDS)은 API 경로에서는 거절하고, allow_pending=True(스크립트·테스트)일
    때만 푼다.
    """
    try:
        background = BackgroundId(background_id)
    except ValueError:
        raise UnknownBackgroundError(background_id) from None
    try:
        costume = CostumeId(costume_id)
    except ValueError:
        raise UnknownCostumeError(costume_id) from None
    if style_id not in STYLES or (style_id in PENDING_STYLE_IDS and not allow_pending):
        raise UnknownStyleError(style_id)

    assets = get_settings().assets_dir
    return Preset(
        costume_id=costume,
        background_id=background,
        costume_path=assets / _COSTUMES[costume].image,
        background_path=assets / _BACKGROUNDS[background].image,
        prompt_id=_COSTUME_PROMPTS.get(costume, _PROMPT_ID),
        style_id=style_id,
    )


# 구 preset_id(명세 v0.3까지) → (배경, 의상). API는 더 이상 받지 않고(422), 실험
# 스크립트와 테스트가 짧은 이름으로 조합을 고를 때만 쓴다. 명세 v0.4 표 1-11 중 의례 6종
# (JOSEON_MALE/FEMALE_001~004는 해당 배경·의상과 함께 제거).
LEGACY_PRESETS: dict[str, tuple[BackgroundId, CostumeId]] = {
    "DOL_MALE": (BackgroundId.DOL, CostumeId.DOL_MALE),
    "DOL_FEMALE": (BackgroundId.DOL, CostumeId.DOL_FEMALE),
    "CHORYE_MALE": (BackgroundId.CHORYE, CostumeId.CHORYE_MALE),
    "CHORYE_FEMALE": (BackgroundId.CHORYE, CostumeId.CHORYE_FEMALE),
    "HWANGAP_MALE": (BackgroundId.HWANGAP, CostumeId.HWANGAP_MALE),
    "HWANGAP_FEMALE": (BackgroundId.HWANGAP, CostumeId.HWANGAP_FEMALE),
}


def get_preset(preset_id: str, style_id: str = DEFAULT_STYLE_ID, *,
               allow_pending: bool = True) -> Preset:
    """구 preset_id 별칭으로 조합을 고른다. 스크립트·테스트 전용이며 API 경로는 resolve().

    스크립트 전용이라 준비 중 화풍도 기본으로 허용한다(실험용).
    """
    try:
        background, costume = LEGACY_PRESETS[preset_id]
    except KeyError as exc:
        raise UnknownPresetError(preset_id) from exc
    return resolve(background.value, costume.value, style_id, allow_pending=allow_pending)


def list_presets() -> list[str]:
    """구 preset_id 별칭 목록(스크립트의 --preset 선택지)."""
    return sorted(LEGACY_PRESETS)


def list_backgrounds() -> list[str]:
    return [b.value for b in BackgroundId]


def list_costumes() -> list[str]:
    return [c.value for c in CostumeId]


def list_styles() -> list[str]:
    """정의된 화풍 전부(준비 중 포함). 스크립트의 --style 선택지."""
    return list(STYLES)


def list_registered_styles() -> list[str]:
    """API가 받는 화풍만(명세 v0.4 표 1-10의 '제공 중')."""
    return [s for s in STYLES if s not in PENDING_STYLE_IDS]


def verify_assets() -> list[str]:
    """등록된 배경·의상 자산 파일이 실제로 있는지 확인. 없는 경로 목록을 돌려준다.

    기동 시 한 번 확인해서 자산 누락을 런타임이 아니라 부팅 때 잡는다.
    """
    assets = get_settings().assets_dir
    paths = [assets / spec.image for spec in _COSTUMES.values()]
    paths += [assets / spec.image for spec in _BACKGROUNDS.values()]
    return sorted({str(path) for path in paths if not path.exists()})

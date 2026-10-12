# 조선시대의 나의 모습 — 이미지 합성 AI 서버

관람객 얼굴 사진 1장과 승인된 의상·배경 프리셋으로 조선시대 인물 합성 이미지를 만드는 FastAPI 비동기 작업 서버.
문화 체험 전시용으로 개발 중이며, 이 저장소에는 정리가 끝난 서버 코드와 설계 문서만 담았다.

| 경로 | 내용 |
|---|---|
| [`joseon-ai/`](../joseon-ai) | API 서버, 테스트, 프리셋 자산. **상세 설명은 [`joseon-ai/README.md`](../joseon-ai/README.md)** |
| [`joseon_ai_implementation_guide.md`](../joseon_ai_implementation_guide.md) | 요구사항·프리셋 규격·API 계약 설계 초안 |
| [`face_swap.py`](../face_swap.py), [`composite.py`](../composite.py) | 생성 2·3단계(얼굴 합성, 배경 합성) 알고리즘. `joseon-ai`가 이 폴더에서 직접 불러온다 |

## 생성 파이프라인

```
1단계 (모델)  [얼굴, 의상] → 무채색 배경에 의상 입은 인물   FLUX.2-klein-9B
2단계 (코드)  원본 얼굴을 직접 합성                        face_swap.py
3단계 (코드)  배경 제거 후 배경 프리셋에 합성               composite.py
```

## 빠르게 실행

```bash
cd joseon-ai
pip install -r requirements.txt
python -m pytest -q                                              # GPU 불필요
JOSEON_STUB_GENERATOR=1 uvicorn app.main:app --port 8077         # 더미 생성기로 개발 서버
```

실제 생성(1단계 모델)에는 `torch`, `diffusers`, `transformers`, `accelerate`가,
2·3단계에는 `mediapipe`, `rembg`가 추가로 필요하다.

얼굴 사진이 필요한 테스트(`tests/fixtures/selfie.jpg`)는 개인정보라 저장소에 넣지 않았다.
파일이 없으면 해당 테스트는 자동으로 건너뛴다. 정면 셀카 한 장을 같은 경로에 두면 전부 실행된다.

## 현황

API, 작업 상태·취소, 입력 품질 검사, 3단계 생성 파이프라인은 구현됐다. 정체성 유사도는 임시 대리 지표이고,
안전성 검사는 자리표시자이며, 임계값은 초안이다. 남은 작업은 `joseon-ai/README.md`의 "아직 안 된 것"과 "다음 단계"에 있다.

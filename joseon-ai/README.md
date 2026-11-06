# 조선시대의 나의 모습 — 이미지 합성 AI 서버

`joseon_ai_implementation_guide.md`(설계 초안)를 따라 구현한 FastAPI 비동기 작업 API.

얼굴 사진 1장과 승인된 `background_id`·`costume_id`·`style_id`를 받아, 서버가
보관한 의상·배경 자산과 고정 프롬프트로 조선시대 인물 합성 이미지를 생성한다.

## 빠르게 실행

```bash
cd /home/kevin/culture/synthetic/joseon-ai

# 테스트 (GPU 불필요)
../.venv/bin/python -m pytest -q

# 개발 서버 (더미 생성기)
JOSEON_STUB_GENERATOR=1 ../.venv/bin/python -m uvicorn app.main:app --port 8077
curl -s http://127.0.0.1:8077/health
```

의존성은 상위 `synthetic/.venv`를 그대로 쓴다. 독립 배포 시 `requirements.txt` 참고.

백엔드 연동은 [API 연동 문서](docs/API_연동.md)를 따른다. 인증·요청·응답·상태표와
실제 GPU 서버 실행 방법, `scripts/smoke_api.py`를 이용한 HTTP 호출 예제가 있다.
실행 중인 서버의 `/docs`에서 API 키를 입력해 테스트하거나 `/openapi.json`을 받는다.

## 구현 범위

| 가이드 항목 | 상태 |
|---|---|
| §4.1 REST API 4종 (생성·조회·취소·헬스) | 구현 |
| §4.2 작업 상태 10종 | 구현 |
| §3.1 입력 품질 검사 | 구현 (임계값 미확정) |
| §3.1 출력 품질 검사 | 구현 (정체성 지표는 **대리 지표**) |
| §3.1 안전성 검사 | **자리표시자** — 호출 지점만 구현 |
| §4.3 취소·폐기 | 구현 |
| §2.1 등록 ID(배경·의상·화풍) 전용, 자유 프롬프트 차단 | 구현 |
| §8 인증·본문 제한·이미지 미저장 | 구현 |
| 생성 모델 추론 | **연결 완료** (Qwen-Image-Edit-2509, 근거리 장면 생성) |

## 구조

```
app/
├─ main.py                  FastAPI entry, lifespan에서 worker 기동/정리
├─ api/routes.py            생성·조회·취소·헬스
├─ schemas.py               요청/응답, JobStatus·ReasonCode enum
├─ config.py                임계값·시간제한 (전부 환경변수)
├─ services/
│  ├─ input_quality.py      얼굴 수·크기·흐림·포즈 (OpenCV, CPU)
│  ├─ preset_registry.py    background_id·costume_id·style_id → 자산·프롬프트
│  ├─ generator.py          추론 wrapper (Stub / Diffusion)
│  └─ output_quality.py     얼굴 검출·정체성·안전성
├─ workers/gpu_worker.py    별도 스레드, 생성 타임아웃 감시
├─ queue.py                 작업 상태·대기열·취소·TTL
└─ security.py              API Key, 본문 크기 제한
```

## 설계 판단과 근거

### 등록된 ID만 받는다

가이드 §2.1의 권장안이다. 클라이언트가 의상·배경 이미지나 프롬프트를 치환할 수
없어야 통제형 조건에 부합한다. `GenerationRequest`에 `extra="forbid"`를 걸어
`prompt` 같은 임의 필드를 보내면 422로 거절한다.

API 명세서 v0.4부터 요청은 `background_id`·`costume_id`·`style_id` 세 값을 따로
고른다(모두 필수, 모든 조합 유효). v0.3까지는 의상 × 배경 조합 하나를 `preset_id`
(`JOSEON_MALE_001` 등)로 받았고, 그 ID는 `LEGACY_PRESETS`에 스크립트용 별칭으로만
남아 API는 받지 않는다. 본문 프롬프트는 의상이 정하고(돌복 → 아기, 환갑 → 60세),
인물 배치 문구는 배경이 정한다. MALE/FEMALE은 의상 계열 이름일 뿐 관람객 성별 제한이
아니라서, 프롬프트도 성별 표현 없이 "the person / their"로 쓴다.

화풍 ID는 명세서 v0.4 표 1-10의 `REALISTIC`·`ORIENTAL_PAINTING`·`ANIMATION` 그대로다.
세 화풍 모두 API에서 받는다(2026-11-03). 동양화·애니메이션은 얼굴 닮음을 고도화 중이라
결과가 바뀔 수 있다. 막아야 할 화풍은 `preset_registry.PENDING_STYLE_IDS`에 넣으면 404
`UNKNOWN_STYLE`이 되고, 실험 스크립트는 `--style`로 막힌 화풍도 쓸 수 있다.

### 인증은 꺼 두고 운영한다

API 명세서 v0.1에서 인증을 빼기로 했다. `JOSEON_API_KEYS`를 비워 두면 인증이
꺼지며, 이때 서버는 내부망에서만 열어야 한다. 인증 코드는 남아 있으므로 키만
설정하면 다시 켜진다. 키가 비어 있으면 OpenAPI(`/openapi.json`, `/docs`)에서도
`X-API-Key`와 401을 숨긴다.

### 입력 미달이면 GPU를 쓰지 않는다

§3.1 요구사항. 입력 검사는 OpenCV만 쓰는 CPU 경로이고, 불합격이면 큐에 넣지 않고
`INPUT_REJECTED` 작업만 기록한다. 이 경로는 `test_input_rejected_does_not_queue`로
검증한다.

HTTP 코드는 **200**을 쓴다. 입력 미달은 서버 오류가 아니라 정상적인 판정 결과이고
서비스가 재촬영 화면으로 분기해야 하기 때문이다. 가이드에서 "추가 확정 필요"로
남긴 부분이라 협의 시 바뀔 수 있다.

### 취소는 "요청"이지 즉시 중단이 아니다

§4.3 그대로 구현했다.

- 대기 중 → 큐에서 제거하고 즉시 `CANCELLED`
- 실행 중 → `CANCEL_REQUESTED`로 두고, 생성이 끝난 직후(안전한 지점)에 결과를
  저장하지 않고 `CANCELLED`로 전이
- 상태 전이는 전부 단일 Lock 안에서만 하므로 `SUCCEEDED`와 경합하지 않는다
- 취소된 작업은 조회 경로에서도 한 번 더 막는다 (`result_withheld`)

### 결과 이미지는 기본적으로 한 번만 준다

§9 "결과 보유" 항목. `JOSEON_DISCARD_AFTER_FETCH=1`(기본)이면 첫 조회 후 바이트를
폐기한다. 그와 별개로 `JOSEON_RESULT_TTL_SEC`가 지나면 폐기한다. 상태와 사유는
남으므로 서비스가 다시 조회해도 분기는 가능하다.

### 결과 미달 이미지는 반환하지 않는다

§4.1 "안전 기본안". 원 요구사항에는 '판정과 함께 반환'이라 쓰여 있으나 안전성 미달
이미지를 내보낼 위험이 있어 기본값을 미반환으로 뒀다. 발주 측과 합의되면
`JOSEON_RETURN_REJECTED=1`로 켠다. 단 안전성 미달(`UNSAFE_OUTPUT`)은 이 설정과
무관하게 항상 반환하지 않는다.

### 개인정보 버퍼 폐기

§8-5. 입력 얼굴 이미지는 `Job`이 처리 중에만 들고 있고, 작업이 어떤 상태로 끝나든
`_release()`에서 떨군다. 디스크에 쓰지 않는다. 로그에는 `job_id`·상태·사유·수치만
남기고 이미지 바이트나 임베딩은 남기지 않는다.

## 생성 파이프라인

`app/services/pipeline.py`. 기본 `compose` 모드는 [배경, 얼굴, 의상] 세 장을
모델에 함께 넣어 장면 전체를 생성한다. 생성된 얼굴을 그대로 사용하며,
원본 얼굴을 덧씌우는 후처리는 수행하지 않는다.

`JOSEON_MODE=composite`에서는 의상을 입은 인물을 생성한 뒤, 배경을 제거하고
배경 프리셋에 코드로 합성한다. 이 경로도 얼굴 교체를 수행하지 않는다.

### 구현 메모

- 모델은 `Qwen-Image-Edit-2509`이며 첫 호출에서 적재한다.
- 배경 코드 합성은 상위 폴더 `composite.py`의 저수준 함수를 사용하고,
  파일을 거치지 않고 메모리에서 처리한다(§8-5).
- `composite` 모드의 `person_height` 기본값은 **0.88**이다.

### 실제 생성 확인

```bash
CUDA_VISIBLE_DEVICES=0 ../.venv/bin/python scripts/smoke_generate.py \
  --face tests/fixtures/selfie.jpg --background PALACE_COURTYARD \
  --costume NAVY_ROBE_GAT --style REALISTIC \
  --out /tmp/out.png --debug-dir /tmp/debug
```

`--debug-dir`를 주면 의상 생성 → 배경 코드 합성 경로를 실행하고,
의상 생성 중간 결과(`step1_costume.png`)를 저장한다. 기본 `compose` 결과를
확인하려면 `--debug-dir` 없이 실행한다.
모델 적재와 생성에 수 분이 걸리므로 pytest에는 넣지 않았다 — 자동 테스트는 GPU 없이
`StubGenerator`로 돈다.

## 아직 안 된 것

**정체성 유사도가 대리 지표다.** 전용 얼굴 임베딩 모델은 상업용 라이선스 확인이
필요하고(§8-8) 모델 선정이 아직이라, 히스토그램 상관 + 픽셀 상관을 섞은 임시
지표를 쓴다. 조명·각도에 민감하고 다른 사람도 높게 나올 수 있어 **실제 판정 근거로
쓸 수 없다.** `output_quality.identity_similarity`만 교체하면 된다.

**안전성 검사가 비어 있다.** `check_safety`가 항상 True를 돌려준다. NSFW 분류기
등을 연결해야 한다. 상태 코드와 호출 경로는 미리 만들어 뒀다.

**임계값이 전부 초안이다.** §9에서 데이터로 확정하기로 한 값들이다. 전부 환경변수로
빼뒀으므로 코드 수정 없이 조정·실험할 수 있다.

## 프리셋 자산

| costume_id | 의상 | 파일 |
|---|---|---|
| `NAVY_ROBE_GAT` | 남색 포 + 갓 | `assets/costume_male.png` |
| `RED_ROBE_GACHE` | 붉은 포 + 가체·떨잠 | `assets/costume_female.png` |
| `DOL_MALE` / `DOL_FEMALE` | 돌복 | `assets/costume_dol_*.png` |
| `CHORYE_MALE` / `CHORYE_FEMALE` | 초례 신랑·신부 | `assets/costume_chorye_*.png` |
| `HWANGAP_MALE` / `HWANGAP_FEMALE` | 환갑 | `assets/costume_hwangap_*.png` |

의례 의상 6종은 2026-11-05 사용자 제공 전신 이미지다. 원본(투명 배경 RGBA)은 `assets/src/`, 운영 파일은 흰색 위에 합성해 1072×1440으로 맞춘 것, 이전 시안은 `assets/archive/`. 초례·환갑 남 의상에는 사모가 들어 있어야 한다 — 글로 지정하면 갓으로 그려진다(`preset_registry` 주석).

| background_id | 배경 | 파일 | 출처 |
|---|---|---|---|
| `PALACE_COURTYARD` | 궁궐 앞마당 | `assets/background_palace.png` | 기존 배경 |
| `PALACE_GATE` | 궁궐 정문 | `assets/background_palace_gate.png` | `data/place/catle.jpg` 3:4 크롭 |
| `THRONE_HALL` | 정전 어좌 앞 | `assets/background_throne_hall.png` | `data/place/catle_in.jpg` 3:4 크롭 |
| `HANOK_ALLEY` | 기와 골목 | `assets/background_hanok_alley.png` | `data/place/town_2.jpg` 3:4 크롭 |
| `DOL` / `CHORYE` / `HWANGAP` | 돌잔치·초례청·환갑잔치 | `assets/background_{dol,chorye,hwangap}.png` | 2026-10-20 사용자 제공 자산 |

모든 자산은 3:4로 §2.3의 비율 요구를 만족하며 테스트가 비율을 검사한다.

**궁궐 앞마당 외 배경 3종은 임시본이다.** 출처·라이선스가 확인되지 않았고 가로
사진을 잘라 해상도가 낮다(249×333~320×427). 초가 마을(`data/place/town_1.jpg`)은
문구·크롭·시드를 바꿔도 매번 배경이 흰색으로 날아가 제외했다
(`outputs/review/68_village_비교.png`). 운영 전에 상업 이용이 가능한 고해상도
이미지로 같은 파일명에 교체해야 한다.

**운영 승격 전 §6 체크리스트로 검수해야 한다.** 특히 신발 포함 여부, 머리장식이
같은 이미지 안에 있는지, 검정 부품이 배경과 대비되는지, 복식 고증 오류가 없는지는
사람이 확인해야 할 항목이다.

## 폐쇄망 설치

인터넷 없는 서버에는 번들(약 37GB: 모델·패키지 휠·독립 실행형 파이썬·코드) 하나로 설치한다.
번들 만들기는 `deploy/offline/make_bundle.sh <번들 폴더>`(13번 서버), 대상 서버에서는 `scripts/install.sh` →
`joseon-ai.env` 편집 → `run.sh`(또는 systemd) → `check.sh`. 절차·요구사항·검증 기록은 [deploy/offline/README.md](deploy/offline/README.md).

## 환경변수

| 변수 | 기본값 | 의미 |
|---|---|---|
| `JOSEON_STUB_GENERATOR` | `0` | 1이면 더미 생성기 |
| `JOSEON_API_KEYS` | (없음) | 쉼표 구분. 비면 **인증 꺼짐**(개발 전용) |
| `JOSEON_ASSETS_DIR` | `assets/` | 프리셋 자산 경로 |
| `JOSEON_MIN_FACE_RATIO` | `0.12` | 얼굴 최소 크기(짧은 변 대비) |
| `JOSEON_MIN_BLUR_VARIANCE` | `60` | 얼굴 영역 라플라시안 분산 하한. 얼굴 짧은 변을 256px로 맞춘 뒤 재므로 해상도와 무관(2026-11-05 재보정: 선명한 사진 73~1046, 블러 8~48. 그 전 60은 원본 해상도 기준이라 숫자만 같음) |
| `JOSEON_MIN_SECONDARY_FACE_RATIO` | `0.25` | 가장 큰 얼굴 폭 대비 이보다 좁은 검출 박스는 얼굴 수에 세지 않음(배경 인물·오검출) |
| `JOSEON_MAX_YAW_DEG` / `JOSEON_MAX_ROLL_DEG` | `25` / `20` | 포즈 허용치 |
| `JOSEON_REQUIRE_EYES` | `1` | 두 눈이 검출되지 않으면 거부(`EYES_NOT_DETECTED`). 0이면 포즈 판정만 건너뜀 |
| `JOSEON_MIN_IMAGE_SIDE` | `480` | 입력 최소 해상도 |
| `JOSEON_MIN_IDENTITY` | `0.35` | 정체성 유사도 하한 |
| `JOSEON_MIN_OUTPUT_SIDE` | `768` | 결과 최소 해상도 |
| `JOSEON_RETURN_REJECTED` | `0` | 결과 미달 이미지 반환 여부 |
| `JOSEON_WORKER_CONCURRENCY` | `1` | 동시 추론 수 (GPU 1장이면 1) |
| `JOSEON_MAX_QUEUE_SIZE` | `32` | 대기열 상한 |
| `JOSEON_QUEUE_TIMEOUT_SEC` | `180` | 대기 제한 |
| `JOSEON_GENERATION_TIMEOUT_SEC` | `300` | 생성 제한 |
| `JOSEON_RESULT_TTL_SEC` | `600` | 결과 보관 시간 |
| `JOSEON_DISCARD_AFTER_FETCH` | `1` | 일회성 조회 |
| `JOSEON_MAX_REQUEST_BYTES` | `12582912` (12 MiB) | Base64 포함 본문 상한 |
| `JOSEON_MODEL_ID` | `Qwen/Qwen-Image-Edit-2509` | 결과 메타데이터의 모델 ID |
| `JOSEON_QUANT` | `Q6_K` | 트랜스포머 가중치. GGUF 등급(`Q6_K` 등)은 `unsloth/Qwen-Image-Edit-2509-GGUF` 양자화본, `bf16`은 양자화 없는 원본(40.9GB, 48GB GPU 전용) |
| `JOSEON_GGUF_REPO` / `JOSEON_GGUF_FILE` | `unsloth/Qwen-Image-Edit-2509-GGUF` / `qwen-image-edit-2509-{quant}.gguf` | GGUF 양자화본 출처. 같은 구조의 다른 모델(FireRed-Image-Edit-1.1 등)을 양자화본으로 돌릴 때 바꾼다 |
| `JOSEON_LIGHTNING_REPO` / `JOSEON_LIGHTNING_FILE` | `lightx2v/Qwen-Image-Lightning` / `Qwen-Image-Edit-2509/…-{steps}steps-V1.0-bf16.safetensors` | Lightning LoRA 출처. 모델을 2511 등으로 바꾸면 그 모델용 LoRA로 함께 바꾼다 |
| `JOSEON_TRANSFORMER_FILE` | 없음 | `JOSEON_QUANT=bf16`일 때 ComfyUI 형식 단일 safetensors 경로. 지정하면 HF에서 다시 받지 않음 |
| `JOSEON_MODE` | `compose` | 장면 생성. `composite`는 의상 생성 후 배경 코드 합성 |
| `JOSEON_STAGE0` | `0` | 입력 사진의 모자·선글라스·이어폰을 편집 모델로 먼저 지움(Stage 0, 약 +23~33초). 운영은 액세서리 없는 사진만 받으므로 기본 끔 |
| `JOSEON_STEPS` | `4` | 추론 스텝 |
| `JOSEON_SEED` | `2024` | 시드 고정(재현용) |
| `JOSEON_PERSON_HEIGHT` | `0.88` | 인물 키(배경 높이 대비) |
| `JOSEON_GROUND_Y` | `0.97` | 발이 닿는 세로 위치 |
| `JOSEON_COLOR_MATCH` | `0.35` | 배경 밝기에 맞추는 정도 |
| `JOSEON_SHADOW_ANGLE` | `120` | 그림자 방향(도) |
| `JOSEON_SYNTHETIC_DIR` | 상위 폴더 | 모델 로더·배경 합성 모듈 임포트 경로 |

## 다음 단계 (가이드 §10)

1. 프리셋 §6 체크리스트 수동 검수
2. ~~모델 PoC → `DiffusionGenerator` 연결~~ **완료.** 남은 것은 동시 처리 시 VRAM·지연시간 측정
3. 입력 임계값을 실제 촬영 데이터로 확정
4. 얼굴 임베딩 모델 선정(라이선스 포함) → 정체성 지표 교체
5. 안전성 분류기 연결
6. 다중 worker 필요 시 `JobStore`를 Redis 구현으로 교체
7. 부하 테스트 (§7 동시 10/20/50명)
8. OpenAPI 인계 — `/openapi.json`에서 바로 추출 가능

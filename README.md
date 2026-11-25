# 조선시대의 나의 모습 — 이미지 합성 AI 서버 (문정원)

[`docs/joseon_ai_implementation_guide.md`](docs/joseon_ai_implementation_guide.md)(설계 초안)를 따라 구현한 FastAPI 비동기 작업 API.
문화 체험 전시용으로 개발 중이다.

얼굴 사진 1장과 승인된 `background_id`·`costume_id`·`style_id`를 받아, 서버가
보관한 의상·배경 자산과 고정 프롬프트로 조선시대 인물 합성 이미지를 생성한다.

## 빠르게 실행

모든 명령은 프로젝트 루트에서 실행한다.

```bash
cd /home/kevin/culture/synthetic

# 테스트 (GPU 불필요)
.venv/bin/python -m pytest -q

# 개발 서버 (더미 생성기)
JOSEON_STUB_GENERATOR=1 .venv/bin/python -m uvicorn src.inference.generation_api:api --port 8077
curl -s http://127.0.0.1:8077/health

# 운영 서버 (실제 GPU 추론) — 24GB GPU 한 장. 생성할 때마다 모델을 GPU로 옮긴다(건당 약 55초)
# 13번 서버 8077은 이 구성이며 GPU 한 장만 쓴다. 2026-11-23부터 GPU 2번이다(11-19~23은 1번).
# 대기 중에는 GPU를 1GB 미만만 잡고 생성할 때 약 23GB를 쓴다. 그래서 다른 사용자의 작업이 같은 GPU에
# 올라오면 메모리 부족으로 2초 만에 GENERATION_FAILED가 된다(11-23, GPU 1번에서 발생해 2번으로 옮김).
CUDA_VISIBLE_DEVICES=2 JOSEON_MODE=compose \
  .venv/bin/python -m uvicorn src.inference.generation_api:api --host 0.0.0.0 --port 8077 --workers 1

# 운영 서버 — 모델 상주. 24GB GPU 두 장에 나눠 올려 두고 내리지 않는다(건당 약 38초).
# 두 장을 계속 점유한다(8077은 2026-11-18 하루만 이 구성). 첫 장(2번)에 트랜스포머, 둘째 장(1번)에 텍스트 인코더·VAE
CUDA_VISIBLE_DEVICES=2,1 JOSEON_MODE=compose JOSEON_CPU_OFFLOAD=0 \
  JOSEON_TEXT_ENCODER_DEVICE=cuda:1 JOSEON_VAE_DEVICE=cuda:1 \
  .venv/bin/python -m uvicorn src.inference.generation_api:api --host 0.0.0.0 --port 8077 --workers 1
```

의존성은 루트의 `.venv`를 쓴다. 독립 배포 시 `requirements.txt` 참고.

얼굴 합성에 쓰는 사진은 `assets/faces/`의 4장(`won`·`kevin`·`ben`·`jini`)이다. 개인정보라 저장소에
넣지 않았다. 테스트는 `kevin.jpg`(기본 얼굴)와 `ben.jpg`(안경)를 쓰며, 파일이 없으면 해당 테스트는
자동으로 건너뛴다.

백엔드 연동은 [API 연동 문서](docs/API_연동.md)를 따른다. 인증·요청·응답·상태표와
실제 GPU 서버 실행 방법, `src/inference/smoke_api.py`를 이용한 HTTP 호출 예제가 있다.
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
src/
├─ config/
│  └─ settings.py           임계값·시간제한 (전부 JOSEON_ 환경변수)
├─ inference/               API 서버와 추론 경로 (운영 코드)
│  ├─ generation_api.py     FastAPI entry(`api`), lifespan에서 worker 기동/정리
│  ├─ routes.py             생성·조회·취소·헬스
│  ├─ schemas.py            요청/응답, JobStatus·ReasonCode enum
│  ├─ security.py           API Key, 본문 크기 제한
│  ├─ queue.py              작업 상태·대기열·취소·TTL
│  ├─ gpu_worker.py         별도 스레드, 생성 타임아웃 감시
│  ├─ input_quality.py      얼굴 검출(YuNet)·얼굴 수·크기·흐림·포즈 (OpenCV, CPU)
│  ├─ preset_registry.py    background_id·costume_id·style_id → 자산·프롬프트
│  ├─ generator.py          추론 wrapper (Stub / Diffusion)
│  ├─ pipeline.py           Qwen-Image-Edit 적재·생성 (compose / twopass / composite)
│  ├─ output_quality.py     얼굴 검출·정체성·안전성
│  ├─ smoke_generate.py     API 없이 generator만 직접 호출하는 실제 추론 확인
│  └─ smoke_api.py          실행 중인 API에 접수 → 폴링 → 저장하는 연동 예제
├─ utils/
│  └─ composite.py          배경 제거·코드 합성 헬퍼 (composite 모드에서 사용)
└─ experiments/             고도화 실험 (운영 코드가 임포트하지 않음, 번들 제외)
   ├─ prompt_harness.py     프롬프트 변형 × 얼굴 × 프리셋 × 시드 비교
   ├─ face_crop_probe.py    얼굴 크롭 스케일 실측
   ├─ accessories_probe.py  액세서리 입력 비교 시트
   ├─ condition_probe.py    시드 × 의상 구절 변형 비교
   ├─ batch_probe.py        배치 생성의 시간·VRAM·단건 대비 차이 측정
   ├─ face_detect_probe.py  얼굴 검출기 비교(Haar vs YuNet, 흐림·어두움·기울임 변형)
   └─ face_swap.py          원본 얼굴 직접 합성(현재 운영 경로에서는 쓰지 않음)
assets/                     프리셋 자산 (배경·의상), models/ 는 얼굴 검출 모델, faces/ 는 합성용 얼굴 4장 (git 제외)
docs/                       API 명세서·연동 문서·모델/파이프라인 설명·설계 초안
tests/                      pytest (GPU 없이 StubGenerator로 실행)
deploy/                     L40S 환경 파일, 폐쇄망 설치 번들 스크립트
outputs/                    실험·검수 결과 (git 제외)
```

실험 스크립트 실행 방법과 규칙은 [src/experiments/README.md](src/experiments/README.md) 참고.

## 설계 판단과 근거

### 등록된 ID만 받는다

가이드 §2.1의 권장안이다. 클라이언트가 의상·배경 이미지나 프롬프트를 치환할 수
없어야 통제형 조건에 부합한다. `GenerationRequest`에 `extra="forbid"`를 걸어
`prompt` 같은 임의 필드를 보내면 422로 거절한다.

API 명세서 v0.4부터 요청은 `background_id`·`costume_id`·`style_id` 세 값을 따로
고른다(모두 필수, 모든 조합 유효). v0.3까지는 의상 × 배경 조합 하나를 `preset_id`
(`CHORYE_MALE` 등)로 받았고, 그 ID는 `LEGACY_PRESETS`에 스크립트용 별칭으로만
남아 API는 받지 않는다. 본문 프롬프트는 의상이 정하고(돌복 → 아기, 환갑 → 60세),
인물 배치 문구는 배경이 정한다. MALE/FEMALE은 의상 계열 이름일 뿐 관람객 성별 제한이
아니라서, 프롬프트도 성별 표현 없이 "the person / their"로 쓴다.

화풍 ID는 명세서 v0.4 표 1-10의 `REALISTIC`·`ORIENTAL_PAINTING`·`ANIMATION` 그대로다.
세 화풍 모두 API에서 받는다(2026-11-03). 동양화·애니메이션은 얼굴 닮음을 고도화 중이라
결과가 바뀔 수 있다. 막아야 할 화풍은 `preset_registry.PENDING_STYLE_IDS`에 넣으면 404
`UNKNOWN_STYLE`이 되고, 실험 스크립트는 `--style`로 막힌 화풍도 쓸 수 있다.

동양화·애니메이션은 두 번에 나눠 만든다(2026-11-25). 같은 배경·의상을 실사로 먼저 그리고, 그 한 장의
화풍만 바꾼다. 화풍 문단을 본문에 끼워 한 번에 그리면 동양화에서 얼굴이 비고 애니메이션에서 머리쓰개가
갓으로 바뀌거나 빠졌다. 시간은 H200에서 건당 약 10초 → 약 14초다. `JOSEON_RESTYLE=0`이면 예전처럼
한 번에 그린다. 실험 기록은 `outputs/prompt_fix_2026-11-25/`와 `preset_registry.py`의 주석에 있다.

### 인증은 꺼 두고 운영한다

API 명세서 v0.1에서 인증을 빼기로 했다. `JOSEON_API_KEYS`를 비워 두면 인증이
꺼지며, 이때 서버는 내부망에서만 열어야 한다. 인증 코드는 남아 있으므로 키만
설정하면 다시 켜진다. 키가 비어 있으면 OpenAPI(`/openapi.json`, `/docs`)에서도
`X-API-Key`와 401을 숨긴다.

### 얼굴 검출은 YuNet을 쓴다

2026-11-16에 Haar cascade에서 YuNet(`assets/models/face_detection_yunet_2023mar.onnx`, opencv_zoo,
MIT 라이선스 — 같은 폴더의 LICENSE 참고)으로 바꿨다. OpenCV에 들어 있는 `cv2.FaceDetectorYN`으로
돌리므로 패키지 추가가 없고 GPU를 쓰지 않는다(모델 227KB, RAM 약 18MB, 입력 사진 한 장 검출 약
50ms). Haar는 어두운 사진·기울어진 얼굴을 놓치고, 흐린 사진과 생성 결과에서 가짜 얼굴을 함께 잡았다
(생성 결과 12장 중 6장에서 "가장 큰 얼굴"이 배경의 가짜 얼굴이어서 출력 검사가 엉뚱한 곳을 봤다).
흐림·어두움·기울임 변형 96건 중 Haar는 78건, YuNet은 95건에서 얼굴을 찾았다
(`src/experiments/face_detect_probe.py`). 박스는 Haar와 같은 관례(이마~턱 정사각형)로 환산해
돌려주므로 흐림 기준·크롭 범위는 그대로다. 눈 가림·포즈 판정은 여전히 Haar 눈 분류기를 쓴다.
`JOSEON_FACE_DETECTOR=haar`로 예전 검출기로 돌릴 수 있다.

상업 이용이 가능한 모델만 쓴다. InstantID 등 InsightFace 계열 얼굴 모델은 비상업 연구용으로
공개돼 있어 쓰지 않는다.

### 입력 미달이면 GPU를 쓰지 않는다

§3.1 요구사항. 입력 검사는 OpenCV만 쓰는 CPU 경로이고, 불합격이면 큐에 넣지 않고
`INPUT_REJECTED` 작업만 기록한다. 이 경로는 `test_input_rejected_does_not_queue`로
검증한다.

HTTP 코드는 **200**을 쓴다. 입력 미달은 서버 오류가 아니라 정상적인 판정 결과이고
서비스가 재촬영 화면으로 분기해야 하기 때문이다. 가이드에서 "추가 확정 필요"로
남긴 부분이라 협의 시 바뀔 수 있다.

### 취소는 대기 중이든 생성 중이든 즉시 확정한다

2026-11-16부터 DELETE가 오면 확인을 기다리지 않고 바로 `CANCELLED`가 된다(그 전에는 생성 중인
작업을 `CANCEL_REQUESTED`로 두고 생성이 끝난 뒤에 취소로 넘겼다).

- 대기 중 → 큐에서 제거하고 즉시 `CANCELLED`
- 생성 중 → 즉시 `CANCELLED`. 돌고 있던 생성은 트랜스포머 블록 경계에서 예외로 빠져나온다
  (2026-11-18부터. 그 전에는 스텝 경계에서만 확인해 최대 한 스텝, 약 9초를 더 돌았다).
  취소 뒤 GPU가 풀리는 시간은 아래 "모델을 GPU에 계속 올려 둔다" 절의 실측 참고
- 배치로 함께 생성 중이던 작업 중 일부만 취소되면 나머지를 위해 생성은 계속하고, 취소된 건의
  결과만 버린다. 전부 취소되면 생성을 멈춘다
- `CANCEL_REQUESTED` 상태는 더 이상 나오지 않는다(값은 스키마에 남아 있다)
- 상태 전이는 전부 단일 Lock 안에서만 하므로 `SUCCEEDED`와 경합하지 않는다. 취소 뒤에 도착한
  결과는 저장하지 않는다
- 취소된 작업은 조회 경로에서도 한 번 더 막는다 (`result_withheld`)

### 대기 중인 작업은 묶어서 한 번에 생성한다 (배치)

`JOSEON_BATCH_SIZE`(기본 1)를 2 이상으로 주면 worker가 대기 중인 작업을 그 수만큼 한꺼번에 꺼내
모델 한 번 호출로 생성한다. 기다리는 사람이 없으면 한 건짜리로 바로 시작하므로 혼자 쓸 때 느려지지
않는다. diffusers의 `QwenImageEditPlusPipeline`은 배치 2 이상을 거절하므로 그 본문을 요청별 입력이
다른 경우에 맞게 옮긴 `pipeline._edit_batch`를 쓴다. 묶을 수 있는 것은 출력 크기와 입력 이미지
비율이 같은 건들인데, 운영에서는 배경·얼굴 크롭·의상이 모두 3:4라 전부 묶인다. 배치 생성이 메모리
부족 등으로 실패하면 그 묶음을 한 건씩 다시 만든다. 생성 시간 제한(`JOSEON_GENERATION_TIMEOUT_SEC`)은
배치 한 번 전체에 적용된다.

실측(2026-11-17, RTX 3090 Ti 24GB, `src/experiments/batch_probe.py`):

- 한 건을 배치 경로로 돌린 결과는 단건 결과와 픽셀 단위로 같다(차이 0). 옮겨 쓴 경로는 원본과 동일하게 동작한다.
- 운영 모델(Q6_K)은 단건 생성의 VRAM 최대 할당이 19.96GB라 배치 2가 메모리 부족(CUDA OOM)으로 실패한다.
  서버에서는 실패한 시도만큼(약 30초) 늦어진 뒤 한 건씩 처리로 넘어간다. **24GB GPU에서는
  `JOSEON_BATCH_SIZE=1`로 둔다.**
- 배치 2 이상은 작은 양자화본(`JOSEON_QUANT=Q3_K_M`)으로 쟀다. 묶음 결과는 정상 이미지이고 단건과는
  구도만 조금 다르다(픽셀 평균 차이 6~23).

| 조건(Q3_K_M, CPU 오프로드 켬) | 배치 1회 | 건당 | 단건 대비 | 스텝 1회 |
|---|---|---|---|---|
| 단건 | 51초 | 51.0초 | 1.00배 | 8.6초 |
| 배치 2, 프리셋 섞임 | 107초 | 53.7초 | 0.95배 | 22.4초 |
| 배치 4, 프리셋 섞임 | 197초 | 49.2초 | 1.04배 | 44.0초 |
| 배치 4, 같은 프리셋 | 151초 | 37.7초 | 1.36배 | 32.4초 |

- 단건 51초는 스텝 계산 4×8.6초, 트랜스포머를 GPU로 옮기는 시간 약 9초, 나머지(텍스트 인코딩·VAE) 약 8초다.
- 묶어도 스텝 계산량은 건수만큼 늘어난다(한 건으로 이미 GPU가 꽉 찬다). 배치로 아끼는 것은 모델을
  옮기는 시간뿐이라 같은 프리셋끼리 묶어도 1.36배가 한계다.
- 프리셋이 섞이면 프롬프트 길이가 달라 마스크를 쓰게 되고, 이때 스텝이 건당 8.6초 → 11초로 느려져
  이득이 사라진다.
- 모델을 GPU에 계속 두면(아래 절) 옮기는 시간이 단건에서도 없어지므로 배치의 이득은 더 줄어든다.
  운영 모델의 배치 수치는 VRAM이 큰 GPU에서 재야 한다(`src/experiments/remote/`).

### 모델을 GPU에 계속 올려 둔다 (상주)

기본(CPU 오프로드)은 24GB 한 장에 맞추려고 텍스트 인코더·트랜스포머·VAE를 쓸 때만 GPU로 옮긴다.
건당 약 54초 중 16초가 이 옮기는 시간이고, 취소해도 옮기는 중에는 끊을 수 없다.
`JOSEON_CPU_OFFLOAD=0`이면 모듈을 GPU에 올려 두고 내리지 않는다.

- 한 장에 전부 올리려면 VRAM 40GB 이상이 필요하다(서비스 서버). 이때는 `JOSEON_CPU_OFFLOAD=0`만 준다.
- 24GB 두 장이면 `JOSEON_TEXT_ENCODER_DEVICE=cuda:1 JOSEON_VAE_DEVICE=cuda:1`로 나눈다. 트랜스포머는
  항상 `cuda:0`(`CUDA_VISIBLE_DEVICES`의 첫 장)이다. VAE를 트랜스포머와 같은 장에 두면 복호화에서
  메모리 부족이 난다(2026-11-18 확인).
- 상주 모드의 생성은 장치를 직접 지정하는 `pipeline._edit_batch`로 한다. 장치를 나누면 diffusers
  원본 호출이 텍스트 인코더 쪽 장치에서 계산하려 들기 때문이다. CFG(`guidance > 1`)는 지원하지 않는다.
- RAM 사용은 약 46GB에서 3GB대로 줄어든다(모델 사본을 RAM에 둘 필요가 없다).

실측(13번 서버 8077에 실제 요청, `src/experiments/api_probe.py`, RTX 3090 Ti). 결과는
`outputs/api_probe/{before,resident,gpu1_single}/`:

| | 오프로드, 스텝 단위 취소(GPU 2번 한 장, 11-18) | 상주(GPU 2번 + 1번, 11-18) | **오프로드, 블록 단위 취소(GPU 1번 한 장, 11-19 — 현재 8077)** |
|---|---|---|---|
| 건당 생성(6건 평균) | 53.9초 | 37.7초 | 56.5초 |
| 4건 동시 접수 시 완료 시각 | 53 · 105 · 158 · 210초 | 38 · 76 · 114 · 152초 | 56 · 110 · 164 · 219초 |
| 취소 뒤 다음 작업 시작까지(1초 시점에 취소) | 24.6초 | 0.2초 | 17.6초 |
| 〃 (5초 시점) | 19.9초 | 0.1초 | 13.6초 |
| 〃 (12초 시점) | 13.4초 | 0.1초 | 6.4초 |
| 〃 (25초 시점) | 8.6초 | 0.1초 | 4.2초 |
| 〃 (35초 시점) | 7.4초 | 0.1초 | 4.1초 |
| GPU 메모리 최대 | 2번 23.0GB | 2번 22.7GB · 1번 23.9GB | 1번 23.3GB (2번 사용 안 함) |
| 대기 중 GPU 메모리 | — | 2번·1번 모두 점유 | 1번 0.2~1.2GB |
| 서버 기동(모델 적재) | 약 40초 | 약 60~80초 | 142초 |

- 오프로드에서도 블록 단위 확인으로 취소 뒤 지연이 3~7초 줄었다(첫 열 → 셋째 열). 남은 4~18초는
  모듈을 GPU로 옮기거나 내리는 시간이라 취소로 끊을 수 없다. 없애려면 상주 구성이어야 한다.
- 같은 요청의 결과 이미지는 오프로드 두 측정이 완전히 같고(픽셀 차이 0), 상주와는 사실상 같다
  (픽셀 평균 차이 0.03, 최대 3/255).
- 취소 뒤에 시작한 다음 작업의 생성 시간은 평소와 같았다(37.9초). 취소가 모델 상태를 망가뜨리지 않는다.
- 상주 구성은 GPU 1번을 계속 점유한다(대기 중에도 16.8GB). 두 장 모두 여유가 1GB 안팎이라
  같은 GPU에 다른 작업을 올리면 생성이 실패한다.
- 생성이 메모리 부족으로 실패하면 캐시를 비우고 사유만 남긴다. 예외를 그대로 이어 붙이면 traceback이
  GPU 텐서를 붙잡아 이후 요청이 전부 실패한다(같은 날 확인하고 고쳤다).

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
`_release()`에서 떨군다. 디스크에 쓰지 않는다.

로그도 남기지 않는다. 앱은 요청·거절·오류를 기록하지 않고, uvicorn 액세스 로그와 생성 진행
막대도 꺼져 있다. 표준 출력에는 uvicorn의 기동·종료 안내만 나온다. 거절·실패 사유는 응답의
`status`·`reason_code`와 `/health`로 확인한다.

## 생성 파이프라인

`src/inference/pipeline.py`. 기본 `compose` 모드는 [배경, 얼굴, 의상] 세 장을
모델에 함께 넣어 장면 전체를 생성한다. 생성된 얼굴을 그대로 사용하며,
원본 얼굴을 덧씌우는 후처리는 수행하지 않는다.

`JOSEON_MODE=composite`에서는 의상을 입은 인물을 생성한 뒤, 배경을 제거하고
배경 프리셋에 코드로 합성한다. 이 경로도 얼굴 교체를 수행하지 않는다.

### 구현 메모

- 모델은 `Qwen-Image-Edit-2509`이며 첫 호출에서 적재한다.
- 배경 코드 합성은 `src/utils/composite.py`의 저수준 함수를 사용하고,
  파일을 거치지 않고 메모리에서 처리한다(§8-5).
- `composite` 모드의 `person_height` 기본값은 **0.88**이다.

### 실제 생성 확인

```bash
CUDA_VISIBLE_DEVICES=0 .venv/bin/python -m src.inference.smoke_generate \
  --face assets/faces/kevin.jpg --background CHORYE \
  --costume CHORYE_MALE --style REALISTIC \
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
| `DOL_MALE` / `DOL_FEMALE` | 돌복 | `assets/costume_dol_*.png` |
| `CHORYE_MALE` / `CHORYE_FEMALE` | 초례 신랑·신부 | `assets/costume_chorye_*.png` |
| `HWANGAP_MALE` / `HWANGAP_FEMALE` | 환갑 | `assets/costume_hwangap_*.png` |

의례 의상 6종은 2026-11-05 사용자 제공 전신 이미지다. 원본(투명 배경 RGBA)은 `assets/src/`, 운영 파일은 흰색 위에 합성해 1072×1440으로 맞춘 것, 이전 시안은 `assets/archive/`. 초례·환갑 남 의상에는 사모가 들어 있어야 한다 — 글로 지정하면 갓으로 그려진다(`preset_registry` 주석).

| background_id | 배경 | 파일 | 출처 |
|---|---|---|---|
| `DOL` / `CHORYE` / `HWANGAP` | 돌잔치·초례청·환갑잔치 | `assets/background_{dol,chorye,hwangap}.png` | 2026-10-20 사용자 제공 자산 |

모든 자산은 3:4로 §2.3의 비율 요구를 만족하며 테스트가 비율을 검사한다.

**궁궐·골목 배경 4종과 포 의상 2종은 2026-11-16 제거했다.** `PALACE_COURTYARD`·`PALACE_GATE`·
`THRONE_HALL`·`HANOK_ALLEY`, `NAVY_ROBE_GAT`·`RED_ROBE_GACHE`는 자산 파일과 함께 등록 목록에서 빠져
이 ID로 요청하면 404(`UNKNOWN_BACKGROUND`/`UNKNOWN_COSTUME`)가 된다. API 명세서 v0.4(API-I4)
표 1-8·1-9·1-11과 요청 예시에는 아직 남아 있으므로 명세서 개정 때 함께 고쳐야 한다.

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
| `JOSEON_FACE_DETECTOR` | `yunet` | 얼굴 검출기. `haar`면 2026-11-16 이전 방식 |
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
| `JOSEON_BATCH_SIZE` | `1` | 모델 한 번 호출로 묶어 생성할 최대 작업 수. VRAM에 맞춰 정한다 |
| `JOSEON_BATCH_WAIT_SEC` | `0` | 첫 작업을 꺼낸 뒤 배치를 더 채우려고 기다리는 시간(초). 0이면 그 순간 대기 중인 것만 묶음 |
| `JOSEON_MAX_QUEUE_SIZE` | `32` | 대기열 상한 |
| `JOSEON_QUEUE_TIMEOUT_SEC` | `180` | 대기 제한 |
| `JOSEON_GENERATION_TIMEOUT_SEC` | `300` | 생성 제한 |
| `JOSEON_RESULT_TTL_SEC` | `600` | 결과 보관 시간 |
| `JOSEON_DISCARD_AFTER_FETCH` | `1` | 일회성 조회 |
| `JOSEON_MAX_REQUEST_BYTES` | `12582912` (12 MiB) | Base64 포함 본문 상한 |
| `JOSEON_MODEL_ID` | `Qwen/Qwen-Image-Edit-2509` | 결과 메타데이터의 모델 ID |
| `JOSEON_QUANT` | `Q6_K` | 트랜스포머 가중치. GGUF 등급(`Q6_K` 등)은 `unsloth/Qwen-Image-Edit-2509-GGUF` 양자화본, `bf16`은 양자화 없는 원본(40.9GB, 48GB GPU 전용) |
| `JOSEON_CPU_OFFLOAD` | `1` | 모델을 쓸 때만 GPU로 옮기는 CPU 오프로드. 24GB GPU 한 장에서는 켜 둔다. `0`이면 모델을 GPU에 계속 둔다(한 장이면 VRAM 40GB 이상, 24GB는 아래 두 값으로 두 장에 나눔) |
| `JOSEON_TEXT_ENCODER_DEVICE` | `cuda:0` | 상주 모드에서 텍스트 인코더를 둘 장치. 트랜스포머는 항상 `cuda:0` |
| `JOSEON_VAE_DEVICE` | `cuda:0` | 상주 모드에서 VAE를 둘 장치. 24GB 두 장 구성에서는 텍스트 인코더와 같은 장에 둔다 |
| `JOSEON_GGUF_REPO` / `JOSEON_GGUF_FILE` | `unsloth/Qwen-Image-Edit-2509-GGUF` / `qwen-image-edit-2509-{quant}.gguf` | GGUF 양자화본 출처. 같은 구조의 다른 모델(FireRed-Image-Edit-1.1 등)을 양자화본으로 돌릴 때 바꾼다 |
| `JOSEON_LIGHTNING_REPO` / `JOSEON_LIGHTNING_FILE` | `lightx2v/Qwen-Image-Lightning` / `Qwen-Image-Edit-2509/…-{steps}steps-V1.0-bf16.safetensors` | Lightning LoRA 출처. 모델을 2511 등으로 바꾸면 그 모델용 LoRA로 함께 바꾼다 |
| `JOSEON_TRANSFORMER_FILE` | 없음 | `JOSEON_QUANT=bf16`일 때 ComfyUI 형식 단일 safetensors 경로. 지정하면 HF에서 다시 받지 않음 |
| `JOSEON_MODE` | `compose` | 장면 생성. `composite`는 의상 생성 후 배경 코드 합성 |
| `JOSEON_RESTYLE` | `1` | 실사가 아닌 화풍을 실사로 그린 뒤 화풍만 바꿔 만든다. `0`이면 한 번에 그린다 |
| `JOSEON_STEPS` | `4` | 추론 스텝 |
| `JOSEON_SEED` | `2024` | 시드 고정(재현용) |
| `JOSEON_PERSON_HEIGHT` | `0.88` | 인물 키(배경 높이 대비) |
| `JOSEON_GROUND_Y` | `0.97` | 발이 닿는 세로 위치 |
| `JOSEON_COLOR_MATCH` | `0.35` | 배경 밝기에 맞추는 정도 |
| `JOSEON_SHADOW_ANGLE` | `120` | 그림자 방향(도) |

## 다음 단계 (가이드 §10)

1. 프리셋 §6 체크리스트 수동 검수
2. ~~모델 PoC → `DiffusionGenerator` 연결~~ **완료.** 남은 것은 동시 처리 시 VRAM·지연시간 측정
3. 입력 임계값을 실제 촬영 데이터로 확정
4. 얼굴 임베딩 모델 선정(라이선스 포함) → 정체성 지표 교체
5. 안전성 분류기 연결
6. 다중 worker 필요 시 `JobStore`를 Redis 구현으로 교체
7. 부하 테스트 (§7 동시 10/20/50명)
8. OpenAPI 인계 — `/openapi.json`에서 바로 추출 가능

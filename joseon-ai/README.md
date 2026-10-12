# 조선시대의 나의 모습 — 이미지 합성 AI 서버

`joseon_ai_implementation_guide.md`(설계 초안)를 따라 구현한 FastAPI 비동기 작업 API.

얼굴 사진 1장과 승인된 `preset_id`를 받아, 서버가 보관한 의상·배경 프리셋과 고정
프롬프트로 조선시대 인물 합성 이미지를 생성한다.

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

## 구현 범위

| 가이드 항목 | 상태 |
|---|---|
| §4.1 REST API 4종 (생성·조회·취소·헬스) | 구현 |
| §4.2 작업 상태 10종 | 구현 |
| §3.1 입력 품질 검사 | 구현 (임계값 미확정) |
| §3.1 출력 품질 검사 | 구현 (정체성 지표는 **대리 지표**) |
| §3.1 안전성 검사 | **자리표시자** — 호출 지점만 구현 |
| §4.3 취소·폐기 | 구현 |
| §2.1 preset_id 전용, 자유 프롬프트 차단 | 구현 |
| §8 인증·본문 제한·이미지 미저장 | 구현 |
| 생성 모델 추론 | **연결 완료** (FLUX.2-klein-9B 3단계) |

## 구조

```
app/
├─ main.py                  FastAPI entry, lifespan에서 worker 기동/정리
├─ api/routes.py            생성·조회·취소·헬스
├─ schemas.py               요청/응답, JobStatus·ReasonCode enum
├─ config.py                임계값·시간제한 (전부 환경변수)
├─ services/
│  ├─ input_quality.py      얼굴 수·크기·흐림·포즈 (OpenCV, CPU)
│  ├─ preset_registry.py    승인된 preset_id → 의상·배경·프롬프트
│  ├─ generator.py          추론 wrapper (Stub / Diffusion)
│  └─ output_quality.py     얼굴 검출·정체성·안전성
├─ workers/gpu_worker.py    별도 스레드, 생성 타임아웃 감시
├─ queue.py                 작업 상태·대기열·취소·TTL
└─ security.py              API Key, 본문 크기 제한
```

## 설계 판단과 근거

### preset_id만 받는다

가이드 §2.1의 권장안이다. 클라이언트가 의상·배경 이미지나 프롬프트를 치환할 수
없어야 통제형 조건에 부합한다. `GenerationRequest`에 `extra="forbid"`를 걸어
`prompt` 같은 임의 필드를 보내면 422로 거절한다.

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

`app/services/pipeline.py`. 한 번에 세 장을 모델에 주지 않고 세 단계로 나눈다.

```
1단계 (모델)  [얼굴, 의상] → 무채색 배경에 의상 입은 인물    약 150초
2단계 (코드)  원본 얼굴을 직접 합성                         약 1.3초
3단계 (코드)  배경 제거 후 배경 프리셋에 합성                약 2.1초
```

### 왜 나눴나

한 번에 [얼굴 + 의상 + 배경]을 주면 모델이 요청하지 않은 영역까지 다시 그리면서
매번 뭔가를 망가뜨렸다. 상위 폴더에서 수백 회 생성하며 확인한 내용이다.

- 배경을 그대로 두라고 해도 바닥을 재구성해 발밑에 회색 판이 생김
- 인물이 화면의 1/3로 줄어 배경 위에 떠 보임
- 배경을 함께 넣으면 모자(갓·익선관)가 흔들렸고, 프롬프트로 막을수록 나빠짐
- 얼굴을 보존하라고 해도 이목구비가 조금씩 달라짐

그래서 **보존이 중요한 것은 모델에서 빼고 코드가 픽셀로 처리**한다. 정체성과 배경이
100% 보존되고, 배경이 몇 종이든 모델 호출은 조합당 1회뿐이다.

### 구현 메모

- 모델: `FLUX.2-klein-9B`, bf16, `enable_model_cpu_offload`. 첫 호출에서 한 번만
  적재한다(스레드 안전).
- 2·3단계 알고리즘은 상위 폴더 `face_swap.py` / `composite.py`에서 **저수준 함수만
  임포트**해 메모리에서 조립한다. 파일을 거치지 않으므로 §8-5를 만족하고, 알고리즘을
  복제하지 않아 양쪽이 갈라지지 않는다.
- 얼굴 검출에 실패하면 2단계를 **건너뛰고 1단계 결과를 그대로 쓴다.** 얼굴 교체는
  품질 향상이지 생성 성공 조건이 아니며, 여기서 중단하면 멀쩡한 결과를 버리게 된다.
  정체성 미달은 출력 품질 검사가 따로 판정한다.
- `person_height` 기본값은 **0.88**이다. 배경 프리셋이 3:4 세로라 상위 폴더에서
  쓰던 0.78(가로형 기준)은 인물이 작아 보인다. 0.95는 머리가 처마에 닿는다.

### 실제 생성 확인

```bash
CUDA_VISIBLE_DEVICES=0 ../.venv/bin/python scripts/smoke_generate.py \
  --face tests/fixtures/selfie.jpg --preset JOSEON_MALE_001 \
  --out /tmp/out.png --debug-dir /tmp/debug
```

`--debug-dir`를 주면 1·2단계 중간 결과를 저장해 어느 단계에서 틀어졌는지 본다.
모델 적재와 생성에 수 분이 걸리므로 pytest에는 넣지 않았다 — 테스트 34개는 GPU 없이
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

| preset_id | 의상 | 배경 |
|---|---|---|
| `JOSEON_MALE_001` | `assets/costume_male.png` | `assets/background_palace.png` |
| `JOSEON_FEMALE_001` | `assets/costume_female.png` | `assets/background_palace.png` |

`data/man.png`, `data/woman.png`, `data/background.png`를 복사한 것이다. 셋 다
1086×1448(3:4)로 §2.3의 비율 요구를 만족한다. 테스트가 비율을 검사한다.

**운영 승격 전 §6 체크리스트로 검수해야 한다.** 특히 신발 포함 여부, 머리장식이
같은 이미지 안에 있는지, 검정 부품이 배경과 대비되는지, 복식 고증 오류가 없는지는
사람이 확인해야 할 항목이다.

## 환경변수

| 변수 | 기본값 | 의미 |
|---|---|---|
| `JOSEON_STUB_GENERATOR` | `0` | 1이면 더미 생성기 |
| `JOSEON_API_KEYS` | (없음) | 쉼표 구분. 비면 **인증 꺼짐**(개발 전용) |
| `JOSEON_ASSETS_DIR` | `assets/` | 프리셋 자산 경로 |
| `JOSEON_MIN_FACE_RATIO` | `0.12` | 얼굴 최소 크기(짧은 변 대비) |
| `JOSEON_MIN_BLUR_VARIANCE` | `60` | 라플라시안 분산 하한 |
| `JOSEON_MAX_YAW_DEG` / `JOSEON_MAX_ROLL_DEG` | `25` / `20` | 포즈 허용치 |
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
| `JOSEON_MAX_REQUEST_BYTES` | `12MB` | 본문 상한 |
| `JOSEON_MODEL_ID` | `FLUX.2-klein-9B` | 1단계 생성 모델 |
| `JOSEON_STEPS` | `30` | 추론 스텝 |
| `JOSEON_SEED` | `2024` | 시드 고정(재현용) |
| `JOSEON_PERSON_HEIGHT` | `0.88` | 인물 키(배경 높이 대비) |
| `JOSEON_GROUND_Y` | `0.97` | 발이 닿는 세로 위치 |
| `JOSEON_COLOR_MATCH` | `0.35` | 배경 밝기에 맞추는 정도 |
| `JOSEON_SHADOW_ANGLE` | `120` | 그림자 방향(도) |
| `JOSEON_SYNTHETIC_DIR` | 상위 폴더 | 2·3단계 알고리즘 임포트 경로 |

## 다음 단계 (가이드 §10)

1. 프리셋 §6 체크리스트 수동 검수
2. ~~모델 PoC → `DiffusionGenerator` 연결~~ **완료.** 남은 것은 동시 처리 시 VRAM·지연시간 측정
3. 입력 임계값을 실제 촬영 데이터로 확정
4. 얼굴 임베딩 모델 선정(라이선스 포함) → 정체성 지표 교체
5. 안전성 분류기 연결
6. 다중 worker 필요 시 `JobStore`를 Redis 구현으로 교체
7. 부하 테스트 (§7 동시 10/20/50명)
8. OpenAPI 인계 — `/openapi.json`에서 바로 추출 가능

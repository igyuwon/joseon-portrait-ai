# 백엔드 연동 API

서비스 백엔드와 합의한 **API 명세서 v0.1(IMG-API-001)** 과 같은 동작이다. 백엔드가
사진과 프리셋 ID를 보내면 AI 서버가 작업 ID를 발급한다. 백엔드는 약 2초 간격으로
결과를 조회한다.

## 실행

프로젝트 디렉터리에서 실행한다. 명세서 v0.1은 인증 없이 연동하므로
`JOSEON_API_KEYS`를 설정하지 않는다. 이때는 서버를 내부망에서만 열어야 한다.

```bash
CUDA_VISIBLE_DEVICES=2 JOSEON_STUB_GENERATOR=0 JOSEON_MODE=compose \
  ../.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8077 --workers 1
```

GPU 번호는 사용 환경에 맞게 선택한다. 더미 서버는 `JOSEON_STUB_GENERATOR=1`로
실행한다. 큐와 결과는 메모리 기반이므로 **프로세스는 1개**로 운영하며 재시작하면
작업이 사라진다. `/health`는 프로세스와 큐 상태를 확인하며 모델 사전 로딩을 보장하지
않는다. 최초 생성 요청에서 모델을 적재한다.

- Swagger UI: `/docs`
- OpenAPI: `/openapi.json`

## 엔드포인트

| 메서드·경로 | 요청 | 정상 응답 |
|---|---|---|
| `POST /api/v1/generations` | JSON 생성 요청 | 202 접수 또는 200 입력 거절 |
| `GET /api/v1/generations/{job_id}` | 작업 ID | 200 상태·품질 검사·결과 |
| `DELETE /api/v1/generations/{job_id}` | 작업 ID | 202 취소 접수 |
| `GET /health` | 없음 | 200 `status`, `queued`, `running` |

생성 요청은 `Content-Type: application/json`이다. 인증 헤더는 없다. 나중에 인증을
다시 쓰기로 하면 서버에 `JOSEON_API_KEYS`를 설정하고 백엔드가 `X-API-Key` 헤더를
보내면 된다(코드 수정 불필요). HTTP 오류는 `{"detail":"사유"}`이며 422의 `detail`은 검증 오류 배열이다.

## 생성 요청·응답

| 필드 | 타입 | 필수 | 값 |
|---|---|---|---|
| `exhibit_id` | string | O | 서비스가 정하는 전시 ID, 1~64자 |
| `experience_type` | string | O | `JOSEON_PORTRAIT` 등 체험 구분, 1~64자 |
| `preset_id` | string | O | 아래 프리셋 목록 중 하나 |
| `face_image.mime_type` | string | O | `image/jpeg` / `image/png` |
| `face_image.data_base64` | string | O | 접두사 없는 Base64 |

```json
{
  "exhibit_id": "EXHIBIT_001",
  "experience_type": "JOSEON_PORTRAIT",
  "preset_id": "JOSEON_MALE_001",
  "face_image": {
    "mime_type": "image/jpeg",
    "data_base64": "<실제 이미지의 Base64로 대체>"
  }
}
```

| `preset_id` | 의상 | 배경 |
|---|---|---|
| `JOSEON_MALE_001` | 남색 포 + 갓 | 궁궐 앞마당 |
| `JOSEON_MALE_002` | 남색 포 + 갓 | 궁궐 정문 |
| `JOSEON_MALE_003` | 남색 포 + 갓 | 정전 내부 어좌 앞 |
| `JOSEON_MALE_004` | 남색 포 + 갓 | 기와집 골목 |
| `JOSEON_FEMALE_001` | 붉은 포 + 가체·떨잠 | 궁궐 앞마당 |
| `JOSEON_FEMALE_002` | 붉은 포 + 가체·떨잠 | 궁궐 정문 |
| `JOSEON_FEMALE_003` | 붉은 포 + 가체·떨잠 | 정전 내부 어좌 앞 |
| `JOSEON_FEMALE_004` | 붉은 포 + 가체·떨잠 | 기와집 골목 |

MALE/FEMALE은 의상 계열 이름이며 관람객 성별 제한이 아니다. 누구나 어느 프리셋이든
고를 수 있다. 의상·배경 이미지와 프롬프트는 `preset_id`로 서버가 결정한다.
등록되지 않은 `preset_id`는 404 `UNKNOWN_PRESET`, 필수 필드 누락·`prompt` 등
허용하지 않는 필드는 422로 거절한다. 본문은 Base64를 포함해 기본 12 MiB 이하여야 한다. 입력 사진의 짧은 변은
기본 480px 이상이어야 하며 얼굴 수·크기·흐림·포즈 검사도 통과해야 한다.

서버는 생성 직전에 입력 사진을 얼굴 중심으로 잘라 쓴다. 전신·반신 사진을 보내도
되고, 옷이 크게 찍혀 있어도 의상 프리셋이 유지된다. 백엔드에서 미리 자를 필요는
없다(근거는 `docs/모델_및_파이프라인.md` §4).

접수 성공(202):

```json
{"job_id":"job_0123456789ab","status":"QUEUED","reason_code":null}
```

입력 거절(200):

```json
{"job_id":"job_0123456789ab","status":"INPUT_REJECTED","reason_code":"FACE_NOT_DETECTED"}
```

## 조회 응답

```json
{
  "job_id": "job_0123456789ab",
  "status": "SUCCEEDED",
  "reason_code": null,
  "input_quality": {"passed": true, "reason_code": null, "metrics": {}},
  "output_quality": {
    "passed": true, "reason_code": null, "metrics": {}, "safety_passed": true
  },
  "result": {"mime_type": "image/png", "data_base64": "<생성된 PNG의 Base64>"}
}
```

`metrics`에는 실제 측정값이 들어간다. 생성 전에는 `output_quality`와 `result`가
`null`이다. 입력 검사·출력 검사 정보도 상태에 따라 `null`일 수 있다.
현재 정체성 점수는 대리 지표이며 안전성 검사는 자리표시자이므로
`safety_passed`를 실제 안전성 모델의 판정으로 해석하지 않는다.

| 상태 | 백엔드 처리 |
|---|---|
| `QUEUED`, `RUNNING` | 로딩 유지, 조회 계속 |
| `SUCCEEDED` | 결과 수신 후 조회 종료 |
| `INPUT_REJECTED` | 사유에 따른 재촬영 안내 |
| `OUTPUT_REJECTED` | 품질 미달 안내, 조회 종료 |
| `GENERATION_FAILED` | 생성 실패 안내, 조회 종료 |
| `QUEUE_TIMEOUT`, `GENERATION_TIMEOUT` | 시간 초과 안내, 조회 종료 |
| `CANCEL_REQUESTED` | 결과 노출 중단, 취소 완료 확인 |
| `CANCELLED` | 조회 종료 |

`reason_code`는 입력 검사에서는 `FACE_NOT_DETECTED`, `MULTIPLE_FACES`,
`IMAGE_BLURRY`, `FACE_TOO_SMALL`, `INVALID_FACE_POSE`, `INVALID_IMAGE`,
`IMAGE_TOO_SMALL`, `UNSUPPORTED_MIME`이고, 출력 검사에서는
`IDENTITY_MISMATCH`, `OUTPUT_QUALITY_LOW`, `UNSAFE_OUTPUT`이다.
생성 실패는 `GENERATION_ERROR`, 시간 초과·취소는 해당 상태와 동일한 코드다.

**기본 결과 반환은 1회다.** 성공 응답을 받은 백엔드는 즉시 PNG로 디코딩해 보관·전달한다.
다음 조회는 `SUCCEEDED`여도 `result: null`이다. 여러 소비자가 직접 조회하지 말고
서비스 백엔드에서 결과를 받아 프론트엔드에 전달한다.
`JOSEON_DISCARD_AFTER_FETCH=0`이면 TTL 동안 반복 수신할 수 있다.
조회 여부와 무관하게 완료 후 기본 600초가 지나면 결과 바이트를 주기적으로 폐기한다.

## 취소·오류

DELETE는 `{"job_id":"...","status":"CANCELLED"}` 또는 `CANCEL_REQUESTED`를
202로 반환한다. 실행 중인 GPU 연산은 즉시 중단되지 않고 완료 시 결과를 버린다.

| HTTP 코드 | 의미 |
|---|---|
| 400 | 잘못된 Content-Length |
| 401 | 인증키 누락·불일치 (`JOSEON_API_KEYS`를 설정한 경우만) |
| 404 | `UNKNOWN_PRESET`(생성) 또는 `job not found`(조회·취소) |
| 409 | 이미 종료된 작업 취소 |
| 413 | 본문 크기 초과 |
| 422 | 필수 필드 누락, 잘못된 Base64, 허용하지 않는 필드 |
| 429 | `QUEUE_FULL` |

생성 POST를 다시 보내면 새 작업이 만들어진다. 현재 멱등키는 지원하지 않는다.
조회 실패와 생성 실패를 구분하고, 일시적인 조회 오류 때문에 POST를 다시 보내지 않는다.

## 실행 가능한 연동 예제

```bash
../.venv/bin/python scripts/smoke_api.py \
  --base-url http://127.0.0.1:8077 \
  --face tests/fixtures/selfie.jpg --preset JOSEON_MALE_001 \
  --out outputs/review/api_result.png
```

실제 HTTP로 접수·폴링 후 PNG와 품질 검사 JSON을 저장한다. 출력 파일이 있으면
덮어쓰지 않는다. 기본 최대 대기 시간은 600초이며 초과하면 취소를 요청한다.
서버 기본 큐 대기 제한은 180초, 생성 제한은 300초다.

## 검증 결과 (2026-10-12)

- 자동 테스트 57개 통과: 인증, 요청 검증, 큐 포화·시간 초과, 취소, 동시 결과 조회,
  일회성·반복 수신, 결과 TTL, OpenAPI 응답 명세 포함.
- 실제 GPU API 연동: 인증 → POST → GET 폴링 → 입력·출력 검사 통과 → PNG 수신 성공.
  `JOSEON_MALE_001`, 4스텝, 시드 2024로 접수부터 수신까지 86.89초 소요.
- 결과: `outputs/review/50_API_근거리_남.png` (1072×1440).
  기준 `44_신규_남.png`와 픽셀이 동일하고, 두 번째 조회는 `result: null`임을 확인.
- 검증용 서버는 테스트 종료 후 중지했다. 서버 간 연동에는 위 실행 명령을 사용한다.

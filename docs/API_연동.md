# 백엔드 연동 API

서비스 백엔드와 합의한 **API 명세서 v0.4(API-I4)** 와 같은 동작이다. 백엔드가
사진과 배경·의상·화풍 ID를 보내면 AI 서버가 작업 ID를 발급한다. 백엔드는 약 2초 간격으로
결과를 조회한다.

## 실행

프로젝트 디렉터리에서 실행한다. 명세서 v0.1은 인증 없이 연동하므로
`JOSEON_API_KEYS`를 설정하지 않는다. 이때는 서버를 내부망에서만 열어야 한다.

```bash
CUDA_VISIBLE_DEVICES=2 JOSEON_STUB_GENERATOR=0 JOSEON_MODE=compose \
  .venv/bin/python -m uvicorn src.inference.generation_api:api --host 0.0.0.0 --port 8077 --workers 1
```

GPU 번호는 사용 환경에 맞게 선택한다. 더미 서버는 `JOSEON_STUB_GENERATOR=1`로
실행한다. 큐와 결과는 메모리 기반이므로 **프로세스는 1개**로 운영하며 재시작하면
작업이 사라진다. 모델은 **기동 시** 적재하며, 적재가 끝날 때까지 `/health`는 503 `loading`을
돌려준다(캐시가 있으면 1~2분, 없으면 다운로드 34GB).

- Swagger UI: `/docs`
- OpenAPI: `/openapi.json`

## 엔드포인트

| 메서드·경로 | 요청 | 정상 응답 |
|---|---|---|
| `POST /api/v1/generations` | JSON 생성 요청 | 202 접수 또는 200 입력 거절 |
| `GET /api/v1/generations/{job_id}` | 작업 ID | 200 상태·품질 검사·결과 |
| `DELETE /api/v1/generations/{job_id}` | 작업 ID | 202 취소 접수 |
| `GET /health` | 없음 | 200 `ok` / 503 `loading`·`error`, `model_loaded`, `queued`, `running` |
| `GET /api/v1/system/metrics` | 없음 | 200 VM 자원 지표(CPU·메모리·디스크·GPU·서버 프로세스) |

생성 요청은 `Content-Type: application/json`이다. 인증 헤더는 없다. 나중에 인증을
다시 쓰기로 하면 서버에 `JOSEON_API_KEYS`를 설정하고 백엔드가 `X-API-Key` 헤더를
보내면 된다(코드 수정 불필요). 키가 비어 있을 때는 OpenAPI 문서에도 `X-API-Key`·401이
나타나지 않는다. HTTP 오류는 `{"detail":"사유"}`이며 422의 `detail`은 검증 오류 배열이다.

## 생성 요청·응답

API 명세서 v0.4 IMG-001. 사용자 사진 1장과 배경·의상·화풍 ID 세 개를 보낸다. 세 ID는
모두 필수이고 서로 독립이라 어떤 조합이든 유효하다. v0.3까지의 `preset_id`는 받지
않는다(보내면 422).

| 필드 | 타입 | 필수 | 값 |
|---|---|---|---|
| `face_image.mime_type` | string | O | `image/jpeg` / `image/png` |
| `face_image.data_base64` | string | O | 접두사 없는 Base64 |
| `background_id` | string | O | 아래 배경 목록 중 하나 |
| `costume_id` | string | O | 아래 의상 목록 중 하나 |
| `style_id` | string | O | 아래 화풍 목록 중 하나 |

```json
{
  "face_image": {
    "mime_type": "image/jpeg",
    "data_base64": "<실제 이미지의 Base64로 대체>"
  },
  "background_id": "CHORYE",
  "costume_id": "CHORYE_MALE",
  "style_id": "REALISTIC"
}
```

| `background_id` | 배경 |
|---|---|
| `DOL` | 돌잔치(돌상·병풍) |
| `CHORYE` | 초례청(초례상·기러기) |
| `HWANGAP` | 환갑잔치(고임상·십장생 병풍) |

| `costume_id` | 의상 |
|---|---|
| `DOL_MALE` | 남아 돌복 + 복건. 관람객을 돌을 맞은 아기로 그린다 |
| `DOL_FEMALE` | 여아 돌복 + 조바위. 관람객을 돌을 맞은 아기로 그린다 |
| `CHORYE_MALE` | 신랑 단령·흉배 + 사모 |
| `CHORYE_FEMALE` | 신부 활옷 + 화관 |
| `HWANGAP_MALE` | 환갑 남성 도포 + 갓. 관람객을 60세 모습으로 그린다 |
| `HWANGAP_FEMALE` | 환갑 여성 원삼 + 족두리. 관람객을 60세 모습으로 그린다 |

MALE/FEMALE은 의상 계열 이름이며 관람객 성별 제한이 아니다. 누구나 어느 값이든
고를 수 있다. 의상·배경 이미지와 프롬프트는 ID로 서버가 결정하며, 본문 프롬프트는
의상이(돌복·환갑·초례·기본), 인물 배치 문구는 배경이 정한다. 의례 배경·의상은 같은
의례끼리 조합할 때를 기준으로 검수했고, 다른 조합도 접수는 되지만 결과 품질은 검수 전이다.

| `style_id` | 화풍 | 상태 |
|---|---|---|
| `REALISTIC` | 실사. 스튜디오 인물 사진 | 제공 중(검수 완료) |
| `ORIENTAL_PAINTING` | 동양화. 한지 위 수묵담채화 | 접수됨. 얼굴 닮음 고도화 중이라 결과가 바뀔 수 있음 |
| `ANIMATION` | 애니메이션. 손으로 그린 2D | 접수됨. 얼굴 닮음 고도화 중이라 결과가 바뀔 수 있음 |

화풍 ID는 명세서 v0.4 표 1-10의 값 그대로이며 바꾸지 않는다. 화풍은 장면 전체(얼굴·의상·
배경)에 같은 양식으로 적용된다. 2026-11-03부터 세 화풍을 모두 접수한다(서비스 연동 개발
우선). 특정 화풍을 다시 막아야 하면 `PENDING_STYLE_IDS`에 넣으면 404 `UNKNOWN_STYLE`이
된다. 등록되지 않은 값은 배경 → 의상 →
화풍 순서로 검사해 처음 틀린 것 하나를 404 `UNKNOWN_BACKGROUND` / `UNKNOWN_COSTUME` /
`UNKNOWN_STYLE`로 알린다. 필수 필드 누락·`preset_id`·`prompt` 등 허용하지 않는 필드는
422로 거절한다. 본문은 Base64를 포함해 기본 12 MiB 이하여야 한다. 입력 사진의 짧은 변은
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
| `CANCEL_REQUESTED` | (2026-11-16부터 발생하지 않음. 취소는 즉시 `CANCELLED`) |
| `CANCELLED` | 조회 종료 |

### reason_code 값

작업이 정상 완료되지 않았을 때 사유를 담는다. `QUEUED`, `RUNNING`, `SUCCEEDED`이면
`null`이다. 판정 기준값은 운영 데이터를 보고 조정하는 초안이며, 기준값이 바뀌어도
코드 값은 바뀌지 않는다.

**입력품질 거절** (`status = INPUT_REJECTED`, 생성 접수 HTTP 200)

검사는 아래 순서로 하며 처음 걸린 사유 하나만 반환한다.

| 순서 | reason_code | 판정 조건 (기본값) | 서비스 처리 | 설정 |
|---|---|---|---|---|
| 1 | `UNSUPPORTED_MIME` | mime_type이 image/jpeg, image/png가 아님 | 요청 오류, 백엔드 확인 (재촬영 아님) | — |
| 2 | `INVALID_IMAGE` | 이미지 디코딩 실패 또는 총 픽셀 4,000만 초과 | 요청 오류, 백엔드 확인 (재촬영 아님) | `JOSEON_MAX_IMAGE_PIXELS` |
| 3 | `IMAGE_TOO_SMALL` | 이미지 짧은 변 480px 미만 | 재촬영 (해상도) | `JOSEON_MIN_IMAGE_SIDE` |
| 4 | `FACE_NOT_DETECTED` | 얼굴 미검출 | 재촬영: 얼굴이 보이게 | — |
| 5 | `MULTIPLE_FACES` | 얼굴 2개 이상(가장 큰 얼굴 폭의 25% 미만인 박스는 세지 않음) | 재촬영: 한 명만 | `JOSEON_MAX_FACES`, `JOSEON_MIN_SECONDARY_FACE_RATIO` |
| 6 | `FACE_TOO_SMALL` | 얼굴 크기가 이미지 짧은 변의 12% 미만 | 재촬영: 더 가까이 | `JOSEON_MIN_FACE_RATIO` |
| 7 | `IMAGE_BLURRY` | 얼굴 영역 선명도 기준 미달(얼굴을 256px로 맞춘 뒤 재므로 사진 해상도와 무관) | 재촬영: 흔들림 없이 | `JOSEON_MIN_BLUR_VARIANCE` |
| 8 | `EYES_NOT_DETECTED` | 두 눈이 검출되지 않음 (선글라스·손·머리카락 등으로 가려짐) | 재촬영: 눈이 보이게 | `JOSEON_REQUIRE_EYES` (0이면 검사 생략) |
| 9 | `INVALID_FACE_POSE` | 얼굴 좌우 회전 25° 또는 기울기 20° 초과 | 재촬영: 정면 응시 | `JOSEON_MAX_YAW_DEG`, `JOSEON_MAX_ROLL_DEG` |

**출력 판정** (`status = OUTPUT_REJECTED`)

| reason_code | 판정 조건 (기본값) | 서비스 처리 | 설정 |
|---|---|---|---|
| `OUTPUT_QUALITY_LOW` | 결과 짧은 변 768px 미만 또는 결과에서 얼굴 미검출 | 기본 결과물 전환 | `JOSEON_MIN_OUTPUT_SIDE`, `JOSEON_OUTPUT_REQUIRE_FACE` |
| `IDENTITY_MISMATCH` | 입력 얼굴과의 유사도 0.35 미만 (대리 지표) | 기본 결과물 전환 | `JOSEON_MIN_IDENTITY` |
| `UNSAFE_OUTPUT` | 안전성 검사 불합격. **현재 미구현이라 발생하지 않는 예약값** | 기본 결과물 전환 | — |

**생성 실패·시간 초과·취소**

| status | reason_code | 조건 (기본값) | 서비스 처리 | 설정 |
|---|---|---|---|---|
| `GENERATION_FAILED` | `GENERATION_ERROR` | 모델 실행 오류 | 기본 결과물 전환 | — |
| `QUEUE_TIMEOUT` | `QUEUE_TIMEOUT` | 대기열에서 180초 초과 | 기본 결과물 전환 | `JOSEON_QUEUE_TIMEOUT_SEC` |
| `GENERATION_TIMEOUT` | `GENERATION_TIMEOUT` | 생성 300초 초과 | 기본 결과물 전환 | `JOSEON_GENERATION_TIMEOUT_SEC` |
| `CANCELLED` | `CANCELLED` | 취소 완료 | 체험 종료 | — |

`UNKNOWN_BACKGROUND`·`UNKNOWN_COSTUME`·`UNKNOWN_STYLE`(404), `QUEUE_FULL`(429)은 작업이
만들어지지 않는 HTTP 오류의 `detail` 값이며 reason_code로는 나오지 않는다(「취소·오류」 참고).

**기본 결과 반환은 1회다.** 성공 응답을 받은 백엔드는 즉시 PNG로 디코딩해 보관·전달한다.
다음 조회는 `SUCCEEDED`여도 `result: null`이다. 여러 소비자가 직접 조회하지 말고
서비스 백엔드에서 결과를 받아 프론트엔드에 전달한다.
`JOSEON_DISCARD_AFTER_FETCH=0`이면 TTL 동안 반복 수신할 수 있다.
조회 여부와 무관하게 완료 후 기본 600초가 지나면 결과 바이트를 주기적으로 폐기한다.

## 취소·오류

DELETE는 `{"job_id":"...","status":"CANCELLED"}`를 202로 반환한다. 대기 중이든 생성 중이든
즉시 취소로 확정되며(2026-11-16 변경, 그 전에는 생성 중이면 `CANCEL_REQUESTED`), 이후 조회는
항상 `CANCELLED`이고 결과는 나오지 않는다. 생성 중이던 GPU 연산은 모델 블록 단위로
확인해 중단하고(2026-11-18부터) 대기 중인 다음 작업을 시작한다. 13번 8077(GPU 1번 한 장) 실측으로
취소 후 다음 작업 시작까지 4~18초다(모델을 GPU로 옮기는 동안은 끊을 수 없다).

| HTTP 코드 | 의미 |
|---|---|
| 400 | 잘못된 Content-Length |
| 401 | 인증키 누락·불일치 (`JOSEON_API_KEYS`를 설정한 경우만) |
| 404 | `UNKNOWN_BACKGROUND`·`UNKNOWN_COSTUME`·`UNKNOWN_STYLE`(생성) 또는 `job not found`(조회·취소) |
| 409 | 이미 종료된 작업 취소 |
| 413 | 본문 크기 초과 |
| 422 | 필수 필드 누락, 잘못된 Base64, 허용하지 않는 필드 |
| 429 | `QUEUE_FULL` |

생성 POST를 다시 보내면 새 작업이 만들어진다. 현재 멱등키는 지원하지 않는다.
조회 실패와 생성 실패를 구분하고, 일시적인 조회 오류 때문에 POST를 다시 보내지 않는다.

## 서버 상태 (`GET /health`)

```json
{"status": "ok", "model_loaded": true, "queued": 0, "running": 1, "detail": null}
```

| 필드 | 값 |
|---|---|
| `status` | `ok`(200) 모델 적재 완료, 접수 가능 / `loading`(503) 기동 직후 적재 중 / `error`(503) 적재 실패 |
| `model_loaded` | 적재 완료 여부 |
| `queued` | 대기 중인 작업 수 |
| `running` | 생성 중인 작업 수 (취소된 작업은 세지 않음) |
| `detail` | `error`일 때 사유, 그 외 `null` |

- 모델은 기동 시 적재한다(2026-10-20 서비스 요청). `loading` 동안 들어온 생성 접수는
  503 `{"detail":"MODEL_LOADING"}`으로 거절하므로, 백엔드는 `/health`가 `ok`가 된 뒤 요청을
  보낸다. 생성 시간 제한(300초)에 적재 시간이 들어가지 않는다.
- 연결 실패나 타임아웃이면 서버 이상으로 판단한다.
- 인증 없이 호출한다.

## VM 자원 지표 (`GET /api/v1/system/metrics`)

관리자 시스템 현황 화면용이다(2026-11-23 요청). 챗봇AI 서버(API-I3 표 1-53)와 필드 이름·타입·뜻이
같아서, 이 응답만 필드 이름이 camelCase다.

```json
{
  "measuredAt": "2026-11-23T08:26:46.978Z",
  "scope": "vm",
  "cpu": {"cores": 36, "usagePercent": 15.1, "loadAverage": [17.66, 17.98, 19.18]},
  "memory": {"totalBytes": 134726623232, "usedBytes": 79519428608,
             "availableBytes": 55207194624, "usedPercent": 59.0},
  "disks": [
    {"mount": "/", "fsType": "ext4", "totalBytes": 982820896768,
     "usedBytes": 826569895936, "freeBytes": 106250915840, "usedPercent": 88.6}
  ],
  "disk": {"path": "/home/kevin/culture/synthetic", "totalBytes": 982820896768,
           "freeBytes": 106250915840, "usedBytes": 826569895936, "usedPercent": 88.6},
  "gpus": [
    {"index": 2, "uuid": "GPU-9540e357-…", "name": "NVIDIA GeForce RTX 3090 Ti",
     "utilizationPercent": 0, "memoryTotalMiB": 24564, "memoryUsedMiB": 809,
     "memoryUsedPercent": 3.3, "temperatureC": 31, "powerW": 24.07,
     "migMode": false, "migDevices": []}
  ],
  "process": {"pid": 1844101, "rssBytes": 94085120, "uptimeSeconds": 86400}
}
```

위는 13번 서버에서 받은 값을 줄인 것이다(GPU 3장 중 1장, 디스크 2개 중 1개만 실었다).

| 항목 | 이 서버의 기준 |
|---|---|
| 범위 | VM 전체. `gpus`는 이 서버가 쓰는 GPU만이 아니라 VM에 보이는 전부다 |
| 구하지 못한 값 | `null`. 예: MIG를 켠 GPU의 `utilizationPercent`, nvidia-smi가 없을 때의 `gpus` |
| `cpu.usagePercent` | `/proc/stat`을 0.2초 간격으로 두 번 읽은 차이. 그래서 응답까지 약 0.3초 걸린다 |
| `memory.usedBytes` | 전체 − 사용 가능(`MemAvailable`) |
| `disks` | 블록 장치에 올라온 파일시스템과 루트(`/`). snap 루프 장치·tmpfs·NFS, 폴더가 아닌 마운트는 뺀다 |
| 디스크 사용량·점유율 | `df`와 같다. 점유율 = 사용량 ÷ (사용량 + 남은 용량) |
| `disk` | 서버 데이터 디렉터리가 있는 디스크. 이 서버는 이미지를 저장하지 않아 기본값은 설치 폴더이며 `JOSEON_DATA_DIR`로 바꾼다. 경로가 없으면 `null` |
| `migDevices` | MIG 인스턴스 목록. MIG 장치가 있는 서버에서는 아직 확인하지 못했다 |
| `process` | 이 API 서버 프로세스 |

- 모델 적재 중(`/health`가 `loading`)에도 200으로 응답한다.
- 인증은 생성 API와 같다. 지금은 키 없이 호출하고, `JOSEON_API_KEYS`를 설정하면 `X-API-Key`가 필요하다.

## 실행 가능한 연동 예제

```bash
.venv/bin/python -m src.inference.smoke_api \
  --base-url http://127.0.0.1:8077 \
  --face assets/faces/kevin.jpg --background CHORYE \
  --costume CHORYE_MALE --style REALISTIC \
  --out outputs/review/api_result.png
```

실제 HTTP로 접수·폴링 후 PNG와 품질 검사 JSON을 저장한다. 출력 파일이 있으면
덮어쓰지 않는다. 기본 최대 대기 시간은 600초이며 초과하면 취소를 요청한다.
서버 기본 큐 대기 제한은 180초, 생성 제한은 300초다.

## 검증 결과 (2026-10-12)

- 자동 테스트 57개 통과: 인증, 요청 검증, 큐 포화·시간 초과, 취소, 동시 결과 조회,
  일회성·반복 수신, 결과 TTL, OpenAPI 응답 명세 포함.
- 실제 GPU API 연동: 인증 → POST → GET 폴링 → 입력·출력 검사 통과 → PNG 수신 성공.
  `JOSEON_MALE_001`(PALACE_COURTYARD + NAVY_ROBE_GAT, 2026-11-16 제거된 프리셋), 4스텝, 시드 2024로 접수부터 수신까지 86.89초 소요.
- 결과: `outputs/review/50_API_근거리_남.png` (1072×1440).
  기준 `44_신규_남.png`와 픽셀이 동일하고, 두 번째 조회는 `result: null`임을 확인.
- 검증용 서버는 테스트 종료 후 중지했다. 서버 간 연동에는 위 실행 명령을 사용한다.

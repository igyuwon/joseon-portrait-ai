---
template: deepvisions-document-v1
title: 이미지생성 AI API 명세서
subtitle: 서비스 백엔드와 이미지생성 AI 서버 연동
date: "2026. 10. 14"
author: 딥비전스
version: v0.2
---

<!-- hwpx:ignore-start -->

## 문서 정보

| 항목 | 내용 |
|---|---|
| 문서ID | IMG-API-001 |
| 버전 | v0.2 |
| 상태 | 초안 |
| 작성 | 딥비전스 |
| 검토 / 승인 | - |
| 최종수정일 | 2026-10-14 |

## 변경 이력

| 버전 | 일자 | 변경 요약 | 근거 | 작성 | 검토/승인 |
|---|---|---|---|---|---|
| v0.1 | 2026-10-14 | 최초 작성 | - | 딥비전스 | - |
| v0.2 | 2026-10-14 | 요청 필드 exhibit_id·experience_type 삭제, 프리셋 목록·reason_code 값·/health status 값·결과 수신 규칙 정의 | 미정의 항목 요청, 연동 필드 정리 | 딥비전스 | - |
| v0.3 | 2026-10-15 | 입력품질 거절 사유 EYES_NOT_DETECTED 추가 (표 1-13 순서 8, INVALID_FACE_POSE는 9로) | 눈이 가려진 입력은 생성 결과가 본인으로 보이지 않음 (액세서리 실측) | 딥비전스 | - |
| v0.4 | 2026-10-20 | 기동 시 모델 적재. /health status 값 loading·error(HTTP 503)와 model_loaded·detail 필드 추가, 적재 중 IMG-001은 503 MODEL_LOADING | 서비스 요청: 첫 요청에 적재 시간이 얹혀 300초 초과, 재기동마다 예열 호출 불가 | 딥비전스 | - |

<!-- hwpx:ignore-end -->

# I. API 명세

## 1. 공통 규격

### 1.1. 연동 규칙

표제목: <표 1-1> 공통 규격 {#tbl-1-1 style=basic}

| 항목 | 규격 |
|---|---|
| 호출 주체 | 서비스 백엔드 |
| 제공 주체 | 자체 호스팅 이미지생성 AI 서버 |
| 통신 형식 | REST / JSON |
| 입력 이미지 | JPEG 또는 PNG, JSON 본문 내 Base64 |
| 출력 이미지 | PNG, JSON 본문 내 Base64 |
| 이미지 경로·URL | 요청·응답에 사용하지 않음 |
| 생성 조건 | preset_id |
| 의상·배경·프롬프트 | 서버의 검수된 프리셋으로 결정 |
| 자유문장 생성 조건 | 허용하지 않음 |
| Base64 표기 | data:image/...;base64, 접두사 제외 |

표제목: <표 1-2> 공통 헤더 {#tbl-1-2 style=basic}

| 헤더 | 값 | 적용 |
|---|---|---|
| Content-Type | application/json | 생성 요청 |

### 1.2. API 목록

표제목: <표 1-3> API 목록 {#tbl-1-3 style=emphasis}

| ID | API | 메서드 | 경로 |
|---|---|---|---|
| IMG-001 | 생성 접수 | POST | /api/v1/generations |
| IMG-002 | 상태·결과 조회 | GET | /api/v1/generations/{job_id} |
| IMG-003 | 생성 취소 | DELETE | /api/v1/generations/{job_id} |
| IMG-004 | 서버 상태 조회 | GET | /health |

## 2. IMG-001 생성 접수

### 2.1. 기본 정보

표제목: <표 1-4> IMG-001 기본 정보 {#tbl-1-4 style=basic}

| 항목 | 명세 |
|---|---|
| Method | POST |
| Path | /api/v1/generations |
| 기능 | 촬영 이미지와 프리셋을 이용한 얼굴합성 작업 접수 |
| Content-Type | application/json |
| Path / Query | 없음 |
| Request Body | JSON 객체 |
| 정상 접수 | HTTP 202 |
| 입력품질 거절 | HTTP 200, status = INPUT_REJECTED |

### 2.2. 요청 필드

표제목: <표 1-5> IMG-001 요청 필드 {#tbl-1-5 style=basic}

| 필드 | 타입 | 필수 | 규격 / 예시 |
|---|---|---|---|
| preset_id | string | O | 검수된 프리셋 ID, 2.3절 목록 / JOSEON_MALE_001 |
| face_image | object | O | 촬영 이미지 |
| face_image.mime_type | string | O | image/jpeg 또는 image/png |
| face_image.data_base64 | string | O | 이미지 Base64, 접두사 제외 |

위 필드 외의 필드를 보내면 HTTP 422로 거절한다. v0.1의 exhibit_id, experience_type도 보내지 않는다.

### 2.3. 프리셋 목록

표제목: <표 1-6> 프리셋 목록 {#tbl-1-6 style=basic}

| preset_id | 의상 | 배경 |
|---|---|---|
| JOSEON_MALE_001 | 남색 포 + 갓 | 궁궐 앞마당 |
| JOSEON_MALE_002 | 남색 포 + 갓 | 궁궐 정문 |
| JOSEON_MALE_003 | 남색 포 + 갓 | 정전 내부 어좌 앞 |
| JOSEON_MALE_004 | 남색 포 + 갓 | 기와집 골목 |
| JOSEON_FEMALE_001 | 붉은 포 + 가체·떨잠 | 궁궐 앞마당 |
| JOSEON_FEMALE_002 | 붉은 포 + 가체·떨잠 | 궁궐 정문 |
| JOSEON_FEMALE_003 | 붉은 포 + 가체·떨잠 | 정전 내부 어좌 앞 |
| JOSEON_FEMALE_004 | 붉은 포 + 가체·떨잠 | 기와집 골목 |

MALE / FEMALE은 의상 계열 구분이며 관람객 성별 제한이 아니다. 관람객은 성별과 무관하게 모든 프리셋을 선택할 수 있다.

### 2.4. 접수 응답 필드

표제목: <표 1-7> IMG-001 접수 응답 필드 {#tbl-1-7 style=basic}

| 필드 | 타입 | 설명 |
|---|---|---|
| job_id | string | 접수된 작업 ID, 조회·취소 시 사용 |
| status | string | 작업 상태 |
| reason_code | string 또는 null | 거절·실패 사유, 3.5절 |

### 2.5. HTTP 응답

표제목: <표 1-8> IMG-001 HTTP 응답 {#tbl-1-8 style=basic}

| HTTP | 조건 | 클라이언트 처리 |
|---|---|---|
| 202 | 생성 접수 | job_id로 상태 조회 |
| 200 | 입력품질 거절 | INPUT_REJECTED 확인, 사유에 따라 재촬영 안내 |
| 404 | 없는 프리셋 (detail = UNKNOWN_PRESET) | preset_id 확인 |
| 413 | 요청 용량 초과 | 입력 이미지 용량 조정 |
| 422 | 필수 필드 누락, 잘못된 Base64, 허용하지 않는 필드 | 요청 데이터 수정 |
| 429 | 대기열 포화 (detail = QUEUE_FULL) | 기본 결과물 제공 |
| 503 | 모델 적재 중 또는 적재 실패 (detail = MODEL_LOADING / MODEL_LOAD_FAILED) | /health가 ok가 될 때까지 재시도, 기본 결과물 전환 |

### 2.6. 요청·접수 응답 예시

**요청**

```json
{
  "preset_id": "JOSEON_MALE_001",
  "face_image": {
    "mime_type": "image/jpeg",
    "data_base64": "<JPEG_BASE64>"
  }
}
```

**응답: HTTP 202**

```json
{
  "job_id": "job_001",
  "status": "QUEUED",
  "reason_code": null
}
```

**응답: HTTP 200 (입력품질 거절)**

```json
{
  "job_id": "job_001",
  "status": "INPUT_REJECTED",
  "reason_code": "FACE_NOT_DETECTED"
}
```

## 3. IMG-002 상태·결과 조회

### 3.1. 기본 정보

표제목: <표 1-9> IMG-002 기본 정보 {#tbl-1-9 style=basic}

| 항목 | 명세 |
|---|---|
| Method | GET |
| Path | /api/v1/generations/{job_id} |
| 기능 | 작업 상태, 입력·출력 검사 결과, 생성 이미지 조회 |
| Query / Request Body | 없음 |
| 조회 응답 | HTTP 200; 처리 결과는 status로 판별 |

### 3.2. 요청 필드

표제목: <표 1-10> IMG-002 요청 필드 {#tbl-1-10 style=basic}

| 위치 | 필드 | 타입 | 필수 | 설명 |
|---|---|---|---|---|
| Path | job_id | string | O | 생성 접수 시 발급된 작업 ID |

### 3.3. 응답 필드

표제목: <표 1-11> IMG-002 응답 필드 {#tbl-1-11 style=basic variant=compact}

| 필드 | 타입 | 설명 |
|---|---|---|
| job_id | string | 작업 ID |
| status | string | 3.4절의 작업 상태 |
| reason_code | string 또는 null | 실패·거절 사유, 3.5절 |
| input_quality | object 또는 null | 입력품질 검사 결과 |
| input_quality.passed | boolean | 입력품질 충족 여부 |
| input_quality.reason_code | string 또는 null | 입력품질 판정 사유 |
| input_quality.metrics | object | 입력품질 측정 지표 |
| output_quality | object 또는 null | 출력 품질·안전성 검사 결과 |
| output_quality.passed | boolean | 출력 품질 충족 여부 |
| output_quality.reason_code | string 또는 null | 출력 판정 사유 |
| output_quality.metrics | object | 출력 품질 측정 지표 |
| output_quality.safety_passed | boolean | 안전성 충족 여부 |
| result | object 또는 null | 생성 이미지; 반환할 이미지가 없으면 null, 3.6절 |
| result.mime_type | string | image/png |
| result.data_base64 | string | 생성된 PNG의 Base64 |

### 3.4. 작업 상태

표제목: <표 1-12> IMG-002 상태별 처리 {#tbl-1-12 style=basic variant=compact}

| status | 의미 | 조회 처리 | 서비스 처리 |
|---|---|---|---|
| QUEUED | 대기 중 | 계속 | 로딩 표시 |
| RUNNING | 생성 중 | 계속 | 로딩 표시 |
| SUCCEEDED | 생성·검사 성공 | 종료 | 이미지 수신·전달 |
| INPUT_REJECTED | 입력 사진 부적합 | 종료 | 사유에 따라 재촬영 안내 |
| OUTPUT_REJECTED | 생성 결과 품질 미달 | 종료 | 기본 결과물 전환 |
| GENERATION_FAILED | 생성 오류 | 종료 | 기본 결과물 전환 |
| QUEUE_TIMEOUT | 대기 시간 초과 | 종료 | 기본 결과물 전환 |
| GENERATION_TIMEOUT | 생성 시간 초과 | 종료 | 기본 결과물 전환 |
| CANCEL_REQUESTED | 취소 처리 중 | 취소 완료까지 계속 | 결과 노출 중단 |
| CANCELLED | 취소 완료 | 종료 | 체험 종료 |

### 3.5. reason_code 값

reason_code는 작업이 정상 완료되지 않았을 때 사유를 담는다. QUEUED, RUNNING, SUCCEEDED이면 null이다. 판정 기준값은 운영 데이터를 보고 조정할 수 있는 초안이며, 기준값이 바뀌어도 reason_code 값은 바뀌지 않는다.

입력품질 검사는 아래 순서로 진행하며 처음 해당하는 사유 하나만 반환한다.

표제목: <표 1-13> 입력품질 거절 사유 (status = INPUT_REJECTED) {#tbl-1-13 style=basic variant=compact}

| 순서 | reason_code | 판정 조건 (기본값) | 서비스 처리 |
|---|---|---|---|
| 1 | UNSUPPORTED_MIME | mime_type이 image/jpeg, image/png가 아님 | 요청 오류, 백엔드 확인 (재촬영 아님) |
| 2 | INVALID_IMAGE | 이미지 디코딩 실패 또는 총 픽셀 4,000만 초과 | 요청 오류, 백엔드 확인 (재촬영 아님) |
| 3 | IMAGE_TOO_SMALL | 이미지 짧은 변 480px 미만 | 재촬영 안내 (해상도) |
| 4 | FACE_NOT_DETECTED | 얼굴 미검출 | 재촬영 안내: 얼굴이 보이게 |
| 5 | MULTIPLE_FACES | 얼굴 2개 이상 | 재촬영 안내: 한 명만 |
| 6 | FACE_TOO_SMALL | 얼굴 크기가 이미지 짧은 변의 12% 미만 | 재촬영 안내: 더 가까이 |
| 7 | IMAGE_BLURRY | 얼굴 영역 선명도 기준 미달 | 재촬영 안내: 흔들림 없이 |
| 8 | EYES_NOT_DETECTED | 두 눈이 검출되지 않음 (선글라스·손·머리카락 등으로 가려짐) | 재촬영 안내: 눈이 보이게 |
| 9 | INVALID_FACE_POSE | 얼굴 좌우 회전 25° 또는 기울기 20° 초과 | 재촬영 안내: 정면 응시 |

표제목: <표 1-14> 출력 판정 사유 (status = OUTPUT_REJECTED) {#tbl-1-14 style=basic}

| reason_code | 판정 조건 (기본값) | 서비스 처리 |
|---|---|---|
| OUTPUT_QUALITY_LOW | 결과 짧은 변 768px 미만 또는 결과에서 얼굴 미검출 | 기본 결과물 전환 |
| IDENTITY_MISMATCH | 입력 얼굴과의 유사도 기준 미달 | 기본 결과물 전환 |
| UNSAFE_OUTPUT | 안전성 검사 불합격 (현재 미구현, 예약값) | 기본 결과물 전환 |

표제목: <표 1-15> 생성 실패·시간 초과·취소 사유 {#tbl-1-15 style=basic}

| status | reason_code | 조건 (기본값) | 서비스 처리 |
|---|---|---|---|
| GENERATION_FAILED | GENERATION_ERROR | 모델 실행 오류 | 기본 결과물 전환 |
| QUEUE_TIMEOUT | QUEUE_TIMEOUT | 대기열에서 180초 초과 | 기본 결과물 전환 |
| GENERATION_TIMEOUT | GENERATION_TIMEOUT | 생성 300초 초과 | 기본 결과물 전환 |
| CANCELLED | CANCELLED | 취소 완료 | 체험 종료 |

UNKNOWN_PRESET(HTTP 404), QUEUE_FULL(HTTP 429)은 작업이 생성되지 않는 HTTP 오류의 detail 값이며 reason_code로 반환되지 않는다.

### 3.6. 결과 수신 규칙

표제목: <표 1-16> 결과 수신 규칙 {#tbl-1-16 style=basic}

| 항목 | 규칙 |
|---|---|
| 조회 간격 | 약 2초 |
| 결과 반환 횟수 | 1회. 처음 SUCCEEDED를 반환하는 조회에만 result를 포함하고 이후 조회는 status를 유지한 채 result = null |
| 결과 보관 시간 | 작업 완료 후 600초. 조회하지 않아도 이후 폐기 |
| 결과 수신 후 처리 | 서비스 백엔드가 즉시 PNG로 저장·전달하고 조회 종료 |
| OUTPUT_REJECTED 결과 | 이미지를 반환하지 않음 (result = null) |

### 3.7. HTTP 응답

표제목: <표 1-17> IMG-002 HTTP 응답 {#tbl-1-17 style=basic}

| HTTP | 조건 | 클라이언트 처리 |
|---|---|---|
| 200 | 작업 조회 성공 | status에 따라 처리 |
| 404 | 없는 작업 ID | job_id 확인, 해당 작업 조회 종료 |

### 3.8. 요청·응답 예시

**요청: GET /api/v1/generations/job_001**

**생성 중 응답: HTTP 200**

```json
{
  "job_id": "job_001",
  "status": "RUNNING",
  "reason_code": null,
  "input_quality": {
    "passed": true,
    "reason_code": null,
    "metrics": {}
  },
  "output_quality": null,
  "result": null
}
```

**성공 응답: HTTP 200**

```json
{
  "job_id": "job_001",
  "status": "SUCCEEDED",
  "reason_code": null,
  "input_quality": {
    "passed": true,
    "reason_code": null,
    "metrics": {}
  },
  "output_quality": {
    "passed": true,
    "reason_code": null,
    "metrics": {},
    "safety_passed": true
  },
  "result": {
    "mime_type": "image/png",
    "data_base64": "<PNG_BASE64>"
  }
}
```

## 4. IMG-003 생성 취소

### 4.1. 기본 정보

표제목: <표 1-18> IMG-003 기본 정보 {#tbl-1-18 style=basic}

| 항목 | 명세 |
|---|---|
| Method | DELETE |
| Path | /api/v1/generations/{job_id} |
| 기능 | 생성 작업 취소 |
| Query / Request Body | 없음 |
| 정상 응답 | HTTP 202 |
| 취소 상태 | CANCEL_REQUESTED 또는 CANCELLED |
| 완료 확인 | IMG-002에서 CANCELLED 확인 |

### 4.2. 요청 필드

표제목: <표 1-19> IMG-003 요청 필드 {#tbl-1-19 style=basic}

| 위치 | 필드 | 타입 | 필수 | 설명 |
|---|---|---|---|---|
| Path | job_id | string | O | 취소할 작업 ID |

### 4.3. 응답 상태

표제목: <표 1-20> IMG-003 응답 상태 {#tbl-1-20 style=basic}

| 상태값 | 의미 | 서비스 처리 |
|---|---|---|
| CANCEL_REQUESTED | 취소 처리 중 | 결과 노출 중단, 상태 조회로 취소 완료 확인 |
| CANCELLED | 취소 완료 | 조회 종료 |

### 4.4. HTTP 응답

표제목: <표 1-21> IMG-003 HTTP 응답 {#tbl-1-21 style=basic}

| HTTP | 조건 | 클라이언트 처리 |
|---|---|---|
| 202 | 취소 접수 또는 취소 완료 | 취소 상태 확인 |
| 404 | 없는 작업 ID | job_id 확인 |
| 409 | 이미 종료된 작업에 취소 요청 | 해당 작업 취소 요청 종료 |

### 4.5. 호출 예시

**요청: DELETE /api/v1/generations/job_001**

표제목: <표 1-22> IMG-003 응답 예시 {#tbl-1-22 style=basic}

| HTTP | 응답 상태값 |
|---|---|
| 202 | CANCEL_REQUESTED |
| 202 | CANCELLED |

## 5. IMG-004 서버 상태 조회

### 5.1. 기본 정보

표제목: <표 1-23> IMG-004 기본 정보 {#tbl-1-23 style=basic}

| 항목 | 명세 |
|---|---|
| Method | GET |
| Path | /health |
| 기능 | 서버 상태 및 대기·실행 작업 수 조회 |
| Path / Query / Request Body | 없음 |
| 응답 | HTTP 200; status, queued, running |

### 5.2. 응답 필드

표제목: <표 1-24> IMG-004 응답 필드 {#tbl-1-24 style=basic}

| 필드 | 타입 | 설명 |
|---|---|---|
| status | string | 서버 상태, 5.3절 |
| model_loaded | boolean | 생성 모델 적재 완료 여부 |
| queued | integer | 대기 중인 작업 수 |
| running | integer | 실행 중인 작업 수 (취소 처리 중 포함) |
| detail | string 또는 null | status = error일 때 적재 실패 사유 |

### 5.3. status 값

표제목: <표 1-25> IMG-004 status 값 {#tbl-1-25 style=basic}

| status | HTTP | 의미 | 서비스 처리 |
|---|---|---|---|
| ok | 200 | 모델 적재 완료, 요청 접수 가능 | 정상 |
| loading | 503 | 기동 직후 모델 적재 중 | 요청을 보내지 않고 재시도 (적재는 캐시가 있으면 1~2분) |
| error | 503 | 모델 적재 실패, detail에 사유 | 서버 이상으로 판단, 기본 결과물 제공, 운영 담당 호출 |
| (응답 없음) | - | 연결 실패 또는 응답 시간 초과 | 서버 이상으로 판단, 기본 결과물 제공 |

생성 모델은 서버 기동 시 적재한다(첫 요청에서 적재하지 않음). 적재가 끝나기 전에는 status = ok를 돌려주지 않으며, 그 사이 들어온 생성 접수(IMG-001)는 HTTP 503, detail = MODEL_LOADING으로 거절한다. 따라서 생성 시간 제한(300초)에 모델 적재 시간이 포함되는 일은 없다.

### 5.4. 호출 예시

**요청: GET /health**

**응답: HTTP 200**

```json
{
  "status": "ok",
  "queued": 0,
  "running": 1
}
```

## 6. 예시 표기

### 6.1. 예시 데이터

표제목: <표 1-26> 예시 표기 규칙 {#tbl-1-26 style=basic}

| 표기 | 의미 |
|---|---|
| JOSEON_MALE_001 | 프리셋 ID 예시; 2.3절의 등록된 값 사용 |
| job_001 | 작업 ID 예시; 실제 발급된 값 사용 |
| <JPEG_BASE64>, <PNG_BASE64> | 실제 이미지의 Base64로 대체 |
| metrics: {} | 예시에서 측정 지표 생략; 고정 빈 객체를 의미하지 않음 |
| null 검사 객체 | 예시 시점에 해당 검사 결과 없음 |

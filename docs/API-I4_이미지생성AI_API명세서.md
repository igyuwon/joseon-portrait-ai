---
template: deepvisions-document-v1
title: 이미지생성 AI API 명세서
subtitle: 서비스 백엔드와 이미지생성 AI 서버 연동
date: "2026. 11. 19"
author: 딥비전스
version: v0.5
---

<!-- hwpx:ignore-start -->

## 문서 정보

| 항목 | 내용 |
|---|---|
| 문서ID | API-I4 |
| 버전 | v0.5 |
| 상태 | 초안 |
| 작성 | 딥비전스 |
| 검토 / 승인 | - |
| 최종수정일 | 2026-11-19 |

## 변경 이력

| 버전 | 일자 | 변경 요약 | 근거 | 작성 | 검토/승인 |
|---|---|---|---|---|---|
| v0.1 | 2026-10-14 | 최초 작성 | - | 딥비전스 | - |
| v0.2 | 2026-10-15 | 사유 코드·기본 판정 조건과 서버 상태값 및 해석 범위 반영, ISS-22 해결 | API 연동 자료 | 딥비전스 | - |
| v0.3 | 2026-10-20 | 인증 방침, 등록 프리셋 목록, 결과 1회 반환·재조회 응답, 이미지 폐기 시점·로그 범위, 사유 코드 EYES_NOT_DETECTED 추가, HTTP 400·503 추가, 오류 본문 형식·detail 값, Base64 오류 구분, null 표기·metrics 규격, 운영 설정값(시간 제한·본문 상한·대기열) 명시. 기동 시 모델 적재와 /health 준비 상태(loading·error) 반영 | 이슈 #25 확인 요청 14건 답변, 서비스 요청(기동 시 적재) | 딥비전스 | - |
| v0.4 | 2026-10-29 | 생성 요청 입력을 preset_id에서 배경·의상·화풍 개별 선택(background_id·costume_id·style_id)으로 변경. 화풍 style_id 3종(실사·동양화·애니메이션) 정의, 의례 배경·의상 등록, 404 detail 값 UNKNOWN_BACKGROUND·UNKNOWN_COSTUME·UNKNOWN_STYLE로 교체, 구 preset_id 대응표 추가 | 서비스 입력 변경(사용자 사진·배경·의상·화풍) | 딥비전스 | - |
| v0.5 | 2026-11-19 | 취소를 즉시 확정으로 변경: 대기 중·생성 중 모두 IMG-003 응답이 CANCELLED이며 CANCEL_REQUESTED는 발생하지 않음. 등록 선택값을 현재 서버와 맞춤(궁궐·골목 배경 4종과 포 의상 2종 제거, style_id를 REALISTIC·ORIENTAL_PAINTING·ANIMATION으로 정정, 의상 설명 갱신, 구 preset_id 대응표 정리). 입력 검사 기준(얼굴 수 세는 법, 선명도 측정 방식), metrics 키 min_side, OpenAPI 인증 표기, /health 집계, 생성·취소·모델 적재 소요 시간, 출력 크기를 현재 동작으로 갱신 | 서버 변경(2026-11-05 의상 자산 교체·입력 검사 보정, 2026-11-16 선택값 정리·즉시 취소, 2026-11-18 생성 중 취소를 모델 블록 단위로 확인), 개발 서버 실측(2026-11-18~19) | 딥비전스 | - |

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
| 인증 | 없음. 내부망 접근으로 제한한다(1.3절) |
| 입력 이미지 | JPEG 또는 PNG, JSON 본문 내 Base64 |
| 출력 이미지 | PNG(1072×1440, 세로 3:4), JSON 본문 내 Base64 |
| 이미지 경로·URL | 요청·응답에 사용하지 않음 |
| 생성 조건 | background_id, costume_id, style_id (서버 등록값 중 선택) |
| 의상·배경 이미지, 프롬프트 | 서버가 보관한 검수 자산과 고정 프롬프트로 결정. 클라이언트는 ID만 보낸다 |
| 자유문장 생성 조건 | 허용하지 않음 |
| Base64 표기 | data:image/...;base64, 접두사 제외. 접두사가 붙으면 HTTP 422 |
| 요청 본문 상한 | 12,582,912바이트(12 MiB), Base64 포함 JSON 전체 기준. 원본 이미지 약 9 MB까지 |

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

### 1.3. 인증

운영 서버는 인증 없이 호출한다. 서비스 백엔드만 내부망에서 접근하며, 비전AI(API-I2)와 같은 방침이다.

인증은 서버 설정 JOSEON_API_KEYS로 켜는 선택 기능이며, 값이 비어 있으면 동작하지 않는다. 이때는 서버의 OpenAPI 문서(/openapi.json)에도 X-API-Key 헤더와 401 응답이 나타나지 않는다. 키를 설정해 인증을 켤 경우에만 다음이 적용된다: IMG-001~003에 요청 헤더 X-API-Key 필수(IMG-004는 키 없이 호출), 키 없음 → HTTP 401 detail "API key required", 키 불일치 → HTTP 401 detail "Invalid API key".

### 1.4. 오류 본문 형식

HTTP 오류 응답의 본문은 두 형식 중 하나다.

표제목: <표 1-4> 오류 본문 형식 {#tbl-1-4 style=basic}

| HTTP | 본문 | 설명 |
|---|---|---|
| 400, 401, 404, 409, 413, 429, 503 | {"detail": "<문자열>"} | detail 값은 1.5절 |
| 422 | {"detail": [{"type": "...", "loc": [...], "msg": "...", "input": ...}]} | FastAPI 요청 검증 오류 배열. input에는 잘못된 입력값이 되돌아온다 |

### 1.5. detail 값

표제목: <표 1-5> HTTP 오류 detail 값 {#tbl-1-5 style=basic variant=compact}

| HTTP | API | detail | 조건 |
|---|---|---|---|
| 400 | IMG-001 | Invalid Content-Length | Content-Length 헤더가 음이 아닌 정수가 아님. 헤더 없는 chunked 전송은 400이 아니며 수신 중 상한 초과 시 413 |
| 401 | IMG-001 ~ 003 | API key required / Invalid API key | 인증을 켠 경우에만(1.3절) |
| 404 | IMG-001 | UNKNOWN_BACKGROUND | 등록되지 않은 background_id |
| 404 | IMG-001 | UNKNOWN_COSTUME | 등록되지 않은 costume_id |
| 404 | IMG-001 | UNKNOWN_STYLE | 등록되지 않은 style_id |
| 404 | IMG-002, IMG-003 | job not found | 없는 job_id |
| 409 | IMG-003 | job already finished: <상태> | 이미 종료된 작업에 취소 요청. 예: job already finished: SUCCEEDED |
| 413 | IMG-001 | Request body exceeds <N> bytes | JSON 본문이 상한 초과(N = 12582912) |
| 413 | IMG-001 | face_image too large | 디코드한 이미지가 상한 초과(실제로는 본문 상한에 먼저 걸림) |
| 429 | IMG-001 | QUEUE_FULL | 대기열 포화(2.6절) |
| 503 | IMG-001 | MODEL_LOADING | 기동 직후 모델 적재 중(5.3절) |
| 503 | IMG-001 | MODEL_LOAD_FAILED | 모델 적재 실패(5.3절) |

404는 API로 구분한다. IMG-001의 404는 선택값 오류(배경·의상·화풍 중 처음 틀린 것 하나), IMG-002·IMG-003의 404는 작업 없음이며 detail 문자열도 다르다. 검사 순서는 background_id → costume_id → style_id다.

## 2. IMG-001 생성 접수

### 2.1. 기본 정보

표제목: <표 1-6> IMG-001 기본 정보 {#tbl-1-6 style=basic}

| 항목 | 명세 |
|---|---|
| Method | POST |
| Path | /api/v1/generations |
| 기능 | 촬영 이미지와 배경·의상·화풍 선택을 이용한 인물 합성 작업 접수 |
| Content-Type | application/json |
| Path / Query | 없음 |
| Request Body | JSON 객체 |
| 정상 접수 | HTTP 202 |
| 입력품질 거절 | HTTP 200, status = INPUT_REJECTED |

### 2.2. 요청 필드

표제목: <표 1-7> IMG-001 요청 필드 {#tbl-1-7 style=basic}

| 필드 | 타입 | 필수 | 규격 / 예시 |
|---|---|---|---|
| face_image | object | O | 사용자 촬영 이미지 |
| face_image.mime_type | string | O | image/jpeg 또는 image/png |
| face_image.data_base64 | string | O | 이미지 Base64, 접두사 제외 |
| background_id | string | O | 2.3절 표 1-8의 배경 ID |
| costume_id | string | O | 2.3절 표 1-9의 의상 ID |
| style_id | string | O | 2.3절 표 1-10의 화풍 ID |

세 ID 모두 길이 1~64(스키마 제약)이며 실제 유효값은 등록 목록뿐이다. 정의되지 않은 필드(preset_id, prompt 등)가 포함되면 HTTP 422로 거절한다.

배경·의상·화풍은 각각 독립적으로 고른다. 세 값의 모든 조합이 유효하며, 조합마다 별도 등록은 없다.

### 2.3. 등록된 선택값

배경·의상·화풍 목록은 서버 코드에 고정되어 있고 조회 API는 없다. 목록이 바뀌면 이 명세를 갱신해 알린다. 의상 ID의 MALE/FEMALE은 의상 계열 이름이며 관람객 성별 제한이 아니다. 누구나 어느 값이든 고를 수 있고 프롬프트도 성별을 단정하지 않는다. 구도는 배경마다 서버가 정하며(돌잔치·환갑잔치는 상차림 앞에 앉은 자세, 초례청은 상차림 앞에 선 자세) 요청으로 고르는 구도는 없다.

표제목: <표 1-8> 등록된 background_id {#tbl-1-8 style=basic variant=compact}

| background_id | 배경 |
|---|---|
| DOL | 돌잔치(돌상·병풍) |
| CHORYE | 초례청(초례상·병풍) |
| HWANGAP | 환갑잔치(고임상·병풍) |

표제목: <표 1-9> 등록된 costume_id {#tbl-1-9 style=basic variant=compact}

| costume_id | 의상 |
|---|---|
| DOL_MALE | 돌복(남): 색동 소매 저고리·남색 전복 + 복건 |
| DOL_FEMALE | 돌복(여): 노란 저고리·붉은 치마 + 꽃 장식 머리쓰개 |
| CHORYE_MALE | 신랑: 자주색 단령·학 흉배 + 사모 |
| CHORYE_FEMALE | 신부: 녹색 원삼(색동 소매·한삼)·붉은 치마 + 올림머리 장식·댕기 |
| HWANGAP_MALE | 환갑(남): 남색 단령·학 흉배 + 사모 |
| HWANGAP_FEMALE | 환갑(여): 금색 꽃무늬 예복·붉은 치마 + 떨잠 장식 올림머리 |

배경·의상은 같은 의례끼리 조합할 때를 기준으로 검수했다(예: DOL + DOL_MALE). 다른 조합도 접수는 되지만 결과 품질은 검수 전이다. 돌잔치 의상(DOL_*)은 관람객을 돌을 맞은 아기로, 환갑 의상(HWANGAP_*)은 60세 모습으로 그리는 프롬프트를 쓴다. 의상 이미지는 2026-11-05에 교체했고 ID는 그대로다.

v0.4까지 있던 궁궐·골목 배경 4종(PALACE_COURTYARD, PALACE_GATE, THRONE_HALL, HANOK_ALLEY)과 포 의상 2종(NAVY_ROBE_GAT, RED_ROBE_GACHE)은 2026-11-16에 서버에서 제거했다. 보내면 HTTP 404 UNKNOWN_BACKGROUND / UNKNOWN_COSTUME이다.

표제목: <표 1-10> 등록된 style_id {#tbl-1-10 style=basic variant=compact}

| style_id | 화풍 | 상태 |
|---|---|---|
| REALISTIC | 실사(사진) | 제공 중. 검수 완료 |
| ORIENTAL_PAINTING | 동양화(한지 위 수묵담채) | 제공 중. 프롬프트만 등록, 검수 데이터 없음 |
| ANIMATION | 애니메이션(손으로 그린 2D) | 제공 중. 프롬프트만 등록, 검수 데이터 없음 |

화풍은 서버가 보관한 화풍별 프롬프트로 장면 전체(얼굴·의상·배경)에 적용하며 클라이언트가 문구를 보내지 않는다. ID 값은 그대로 유지하며, 프롬프트 문안을 고쳐도 ID는 바뀌지 않는다. 동양화·애니메이션은 접수·생성은 되지만 검수 데이터가 없어 결과 품질이 확인되지 않았고, 문안을 조정하는 중이라 결과가 달라질 수 있다. 검수 전까지 서비스는 REALISTIC만 노출하는 것을 권장한다. 이 문서의 이전 판에 적혀 있던 PHOTOREAL_V1·KOREAN_INK_COLOR_V1·KOREAN_2D_ANIMATION_V1은 서버에 등록된 값이 아니며, 보내면 HTTP 404 UNKNOWN_STYLE이다.

**구 preset_id 대응**: v0.3까지의 preset_id는 아래와 같이 배경·의상 조합으로 치환한다. style_id는 모두 REALISTIC이다.

표제목: <표 1-11> 구 preset_id 대응표 {#tbl-1-11 style=basic variant=compact}

| 구 preset_id | background_id | costume_id |
|---|---|---|
| DOL_MALE / DOL_FEMALE | DOL | DOL_MALE / DOL_FEMALE |
| CHORYE_MALE / CHORYE_FEMALE | CHORYE | CHORYE_MALE / CHORYE_FEMALE |
| HWANGAP_MALE / HWANGAP_FEMALE | HWANGAP | HWANGAP_MALE / HWANGAP_FEMALE |
| JOSEON_MALE_001 ~ 004, JOSEON_FEMALE_001 ~ 004 | 없음(해당 배경 제거) | 없음(해당 의상 제거) |

### 2.4. 접수 응답 필드

표제목: <표 1-12> IMG-001 접수 응답 필드 {#tbl-1-12 style=basic}

| 필드 | 타입 | 설명 |
|---|---|---|
| job_id | string | 접수된 작업 ID, 조회·취소 시 사용 |
| status | string | 작업 상태 |
| reason_code | string 또는 null | 거절·실패 사유. 값이 없으면 필드가 빠지지 않고 null |

### 2.5. HTTP 응답

표제목: <표 1-13> IMG-001 HTTP 응답 {#tbl-1-13 style=basic}

| HTTP | 조건 | 클라이언트 처리 |
|---|---|---|
| 202 | 생성 접수 | job_id로 상태 조회 |
| 200 | 입력품질 거절 | INPUT_REJECTED 확인 후 3.7절의 사유별 처리 적용 |
| 400 | Content-Length 헤더 값 오류 | 요청 헤더 수정 |
| 404 | 등록되지 않은 배경·의상·화풍 ID | detail(UNKNOWN_BACKGROUND / UNKNOWN_COSTUME / UNKNOWN_STYLE)로 해당 필드 확인 |
| 413 | 요청 용량 초과(12 MiB) | 입력 이미지 용량 조정 |
| 422 | 필수 필드 누락, Base64로 풀 수 없는 문자열, 접두사 포함, 허용하지 않는 필드 | 요청 데이터 수정 |
| 429 | 대기열 포화 | 기본 결과물 제공 |
| 503 | 모델 적재 중 또는 적재 실패 | /health가 ok가 될 때까지 재시도 또는 기본 결과물 제공(5.3절) |

Base64 처리 구분: Base64로 풀 수 없는 문자열이나 data:...;base64, 접두사가 붙은 문자열은 422다. Base64는 풀리지만 이미지로 열 수 없거나 손상된 데이터는 200 INPUT_REJECTED / INVALID_IMAGE다. mime_type이 jpeg·png가 아니면 디코드 전에 200 INPUT_REJECTED / UNSUPPORTED_MIME다.

### 2.6. 대기열·동시 처리

표제목: <표 1-14> 대기열 운영값 {#tbl-1-14 style=basic}

| 항목 | 운영값 | 서버 설정 |
|---|---|---|
| 대기열 상한 | 32. 대기 중(QUEUED) 작업이 32개일 때 새 접수가 429 QUEUE_FULL. 실행 중 작업은 세지 않음 | JOSEON_MAX_QUEUE_SIZE |
| 동시 처리 수 | 1 (모델 1벌). 접수한 순서대로 한 건씩 생성 | JOSEON_WORKER_CONCURRENCY, JOSEON_BATCH_SIZE (둘 다 1) |

/health의 queued·running이 대기 중·생성 중 작업 수를 그대로 보여 준다. 접수 전에 queued를 보고 대기 안내를 내는 데 쓸 수 있다.

대기 중인 작업은 앞 작업이 끝나거나 취소되는 대로 시작한다. 4건을 동시에 접수하면 56·110·164·219초에 차례로 끝났다(개발 서버 실측, 3.7절). 대기 시간 제한이 180초이므로(3.7절), 건당 55초 기준으로 앞에 4건 이상(생성 중 1건 포함)이 있을 때 접수한 작업은 시작 전에 QUEUE_TIMEOUT으로 끝날 수 있다.

### 2.7. 요청·접수 응답 예시

**요청**

```json
{
  "face_image": {
    "mime_type": "image/jpeg",
    "data_base64": "<JPEG_BASE64>"
  },
  "background_id": "CHORYE",
  "costume_id": "CHORYE_MALE",
  "style_id": "REALISTIC"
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
  "job_id": "job_002",
  "status": "INPUT_REJECTED",
  "reason_code": "EYES_NOT_DETECTED"
}
```

## 3. IMG-002 상태·결과 조회

### 3.1. 기본 정보

표제목: <표 1-15> IMG-002 기본 정보 {#tbl-1-15 style=basic}

| 항목 | 명세 |
|---|---|
| Method | GET |
| Path | /api/v1/generations/{job_id} |
| 기능 | 작업 상태, 입력·출력 검사 결과, 생성 이미지 조회 |
| Query / Request Body | 없음 |
| 조회 응답 | HTTP 200; 처리 결과는 status로 판별 |
| 결과 반환 | 1회. 운영 고정(3.8절) |

### 3.2. 요청 필드

표제목: <표 1-16> IMG-002 요청 필드 {#tbl-1-16 style=basic}

| 위치 | 필드 | 타입 | 필수 | 설명 |
|---|---|---|---|---|
| Path | job_id | string | O | 생성 접수 시 발급된 작업 ID |

### 3.3. 응답 필드

값이 없는 필드는 빠지지 않고 null로 온다.

표제목: <표 1-17> IMG-002 응답 필드 {#tbl-1-17 style=basic variant=compact}

| 필드 | 타입 | 설명 |
|---|---|---|
| job_id | string | 작업 ID |
| status | string | 3.4절의 작업 상태 |
| reason_code | string 또는 null | 실패·거절 사유 |
| input_quality | object 또는 null | 입력품질 검사 결과 |
| input_quality.passed | boolean | 입력품질 충족 여부 |
| input_quality.reason_code | string 또는 null | 입력품질 판정 사유 |
| input_quality.metrics | object | 문자열 → 숫자 맵(3.9절) |
| output_quality | object 또는 null | 출력 품질·안전성 검사 결과 |
| output_quality.passed | boolean | 출력 품질 충족 여부 |
| output_quality.reason_code | string 또는 null | 출력 판정 사유 |
| output_quality.metrics | object | 문자열 → 숫자 맵(3.9절) |
| output_quality.safety_passed | boolean | 안전성 검사 결과 필드. 현재 검사는 미구현인 자리표시자이므로 실제 안전성 모델의 판정으로 해석하지 않음 |
| result | object 또는 null | 생성 이미지; 반환할 이미지가 없으면 null |
| result.mime_type | string | image/png |
| result.data_base64 | string | 생성된 PNG의 Base64 |

### 3.4. 작업 상태

표제목: <표 1-18> IMG-002 상태별 처리 {#tbl-1-18 style=basic variant=compact}

| status | 의미 | 조회 처리 | 서비스 처리 |
|---|---|---|---|
| QUEUED | 대기 중 | 계속 | 로딩 표시 |
| RUNNING | 생성 중 | 계속 | 로딩 표시 |
| SUCCEEDED | 생성·검사 성공 | 종료 | 이미지 수신·전달 |
| INPUT_REJECTED | 입력 사진 부적합 | 종료 | 3.7절의 사유별 처리 적용(요청 오류와 재촬영 구분) |
| OUTPUT_REJECTED | 생성 결과 품질 미달 | 종료 | 기본 결과물 전환 |
| GENERATION_FAILED | 생성 오류 | 종료 | 기본 결과물 전환 |
| QUEUE_TIMEOUT | 대기 시간 초과 | 종료 | 기본 결과물 전환 |
| GENERATION_TIMEOUT | 생성 시간 초과 | 종료 | 기본 결과물 전환 |
| CANCELLED | 취소됨 | 종료 | 결과 노출 금지(결과는 반환되지 않음) |

CANCEL_REQUESTED는 v0.5부터 발생하지 않는다. 취소 요청은 대기 중이든 생성 중이든 즉시 CANCELLED로 확정된다(4.4절). 서버의 OpenAPI 스키마 enum에는 이 값이 남아 있으므로, 이전 판에 맞춰 이 상태를 처리하던 코드는 그대로 두어도 된다.

### 3.5. HTTP 응답

표제목: <표 1-19> IMG-002 HTTP 응답 {#tbl-1-19 style=basic}

| HTTP | 조건 | 클라이언트 처리 |
|---|---|---|
| 200 | 작업 조회 성공 | status에 따라 처리 |
| 404 | 없는 작업 ID | job_id 확인, 해당 작업 조회 종료 |

OpenAPI 문서의 422는 경로 변수 검증용 자동 항목이며 실제로 발생하는 조건은 없다.

### 3.6. 요청·응답 예시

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

**성공 응답: HTTP 200 (첫 조회)**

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

**성공 작업 재조회 응답: HTTP 200 (결과 이미 반환됨)**

```json
{
  "job_id": "job_001",
  "status": "SUCCEEDED",
  "reason_code": null,
  "input_quality": { "passed": true, "reason_code": null, "metrics": {} },
  "output_quality": { "passed": true, "reason_code": null, "metrics": {}, "safety_passed": true },
  "result": null
}
```

### 3.7. 사유 코드

정상 대기(QUEUED)·생성 중(RUNNING)·성공(SUCCEEDED)이면 작업의 reason_code는 null이다. 입력·출력 검사 객체의 reason_code는 해당 검사 사유를 담는다. 취소 요청 응답(IMG-003)은 job_id와 status만 반환하며, 아래 취소 사유는 작업 조회(IMG-002)에 적용한다.

입력품질 검사는 다음 표의 순서대로 수행하고 처음 해당하는 사유 하나만 반환한다. 수치 조건은 서버의 기본 설정값이자 현재 운영값이며, 운영 데이터에 따라 조정하는 초안이다. 기준값이 바뀌어도 코드 값은 유지한다.

표제목: <표 1-20> 입력품질 거절 사유 {#tbl-1-20 style=basic variant=compact}

| 순서 | reason_code | 판정 조건(기본값) | 서비스 처리 | 서버 설정 |
|---|---|---|---|---|
| 1 | UNSUPPORTED_MIME | image/jpeg·image/png 이외 MIME | 요청 오류로 백엔드 확인; 재촬영 안내 대상 아님 | — |
| 2 | INVALID_IMAGE | Base64는 풀렸으나 이미지로 열 수 없음(손상 포함) 또는 총 픽셀 4,000만 초과 | 요청 오류로 백엔드 확인; 재촬영 안내 대상 아님 | JOSEON_MAX_IMAGE_PIXELS |
| 3 | IMAGE_TOO_SMALL | 이미지 짧은 변 480px 미만 | 해상도 확보 후 재촬영 안내 | JOSEON_MIN_IMAGE_SIDE |
| 4 | FACE_NOT_DETECTED | 얼굴 미검출 | 얼굴이 보이도록 재촬영 안내 | — |
| 5 | MULTIPLE_FACES | 얼굴 2개 이상. 가장 큰 얼굴 폭의 25% 미만인 검출은 세지 않음(배경 인물·오검출) | 한 명만 촬영하도록 안내 | JOSEON_MAX_FACES, JOSEON_MIN_SECONDARY_FACE_RATIO |
| 6 | FACE_TOO_SMALL | 얼굴 크기가 이미지 짧은 변의 12% 미만 | 더 가까이 재촬영 안내 | JOSEON_MIN_FACE_RATIO |
| 7 | IMAGE_BLURRY | 얼굴 영역 선명도(라플라시안 분산) 60 미만. 얼굴 영역을 짧은 변 256px로 맞춘 뒤 재므로 사진 해상도와 무관 | 흔들림 없이 재촬영 안내 | JOSEON_MIN_BLUR_VARIANCE |
| 8 | EYES_NOT_DETECTED | 두 눈이 검출되지 않음(선글라스·손·머리카락 등으로 가림) | 눈이 보이도록 재촬영 안내 | JOSEON_REQUIRE_EYES (0이면 검사 생략) |
| 9 | INVALID_FACE_POSE | 얼굴 좌우 회전 25° 또는 기울기 20° 초과 | 정면 응시 후 재촬영 안내 | JOSEON_MAX_YAW_DEG, JOSEON_MAX_ROLL_DEG |

눈이 가려진 입력은 생성 모델이 눈을 지어내 본인으로 보이지 않으므로 EYES_NOT_DETECTED로 생성 전에 거절한다. 안경을 쓴 정상 사진은 거절되지 않는다.

표제목: <표 1-21> 출력 판정 사유 {#tbl-1-21 style=basic variant=compact}

| reason_code | 판정 조건(기본값) | 서비스 처리 | 서버 설정 |
|---|---|---|---|
| OUTPUT_QUALITY_LOW | 결과 짧은 변 768px 미만 또는 얼굴 미검출 | 기본 결과물 전환 | JOSEON_MIN_OUTPUT_SIDE, JOSEON_OUTPUT_REQUIRE_FACE |
| IDENTITY_MISMATCH | 입력 얼굴과의 유사도 0.35 미만(대리 지표; 전용 임베딩 모델로 교체 예정, 교체돼도 코드 값은 유지) | 기본 결과물 전환 | JOSEON_MIN_IDENTITY |
| UNSAFE_OUTPUT | 안전성 검사 불합격에 사용할 예약값. 현재 검사는 미구현이므로 발생하지 않음 | 발생 시 기본 결과물 전환 | — |

표제목: <표 1-22> 생성 실패·시간 초과·취소 사유 {#tbl-1-22 style=basic variant=compact}

| status | reason_code | 조건(기본값) | 서비스 처리 | 서버 설정 |
|---|---|---|---|---|
| GENERATION_FAILED | GENERATION_ERROR | 모델 실행 오류 | 기본 결과물 전환 | — |
| QUEUE_TIMEOUT | QUEUE_TIMEOUT | 대기열에서 180초 초과 | 기본 결과물 전환 | JOSEON_QUEUE_TIMEOUT_SEC |
| GENERATION_TIMEOUT | GENERATION_TIMEOUT | 생성 300초 초과 | 기본 결과물 전환 | JOSEON_GENERATION_TIMEOUT_SEC |
| CANCELLED | CANCELLED | IMG-003으로 취소됨(대기 중·생성 중 모두 요청 즉시) | 결과 노출 금지, 조회 종료 | — |

생성 1장은 개발 서버(RTX 3090 Ti 1장) 실측으로 약 55초다(2026-11-19, 6건 평균 56.5초. GPU 1장에 모델을 번갈아 올리는 현재 구성). 모델을 GPU에 계속 올려 둘 수 있는 구성에서는 약 38초였다(2026-11-18, GPU 2장). 서버의 GPU와 구성에 따라 달라진다. 모델은 서버 기동 시 적재하므로(5.3절) 생성 시간 제한에 모델 적재 시간이 포함되는 일은 없다.

UNKNOWN_BACKGROUND·UNKNOWN_COSTUME·UNKNOWN_STYLE(HTTP 404)·QUEUE_FULL(HTTP 429)은 작업이 만들어지지 않는 HTTP 오류의 detail 값이며 reason_code가 아니다. 서버의 OpenAPI 스키마 ReasonCode enum에 이 값들이 보이는 것은 detail 상수를 재사용하기 때문이며, 200/202 응답의 reason_code에는 나타나지 않는다.

### 3.8. 결과 반환 규칙과 이미지 폐기

결과 이미지는 1회만 반환한다. 운영에서는 이 동작을 고정한다(서버 설정 JOSEON_DISCARD_AFTER_FETCH=1, 요청마다 바꿀 수 없음).

표제목: <표 1-23> 결과 반환·재조회 규칙 {#tbl-1-23 style=basic}

| 상황 | 응답 |
|---|---|
| 성공 작업 첫 조회 | status SUCCEEDED, result에 이미지 |
| 성공 작업 재조회 | status SUCCEEDED, reason_code null, result null (404가 아님) |
| 조회 없이 완료 후 600초 경과 | 결과 폐기. 이후 조회는 SUCCEEDED, result null |
| 실패·거절 작업 | status가 해당 값, reason_code 있음, result null |
| 취소된 작업 | status CANCELLED, reason_code CANCELLED, result null. 취소 뒤에는 결과가 반환되지 않는다 |

"이미 받아 간 결과"는 SUCCEEDED + result null, "실패"는 status가 다른 값 + reason_code로 구분한다.

이미지는 서버 메모리에서만 다루며 디스크에 저장하지 않는다.

표제목: <표 1-24> 이미지 폐기 시점 {#tbl-1-24 style=basic}

| 대상 | 폐기 시점 |
|---|---|
| 입력 얼굴 사진 | 입력품질 거절이면 저장하지 않음. 접수된 작업은 성공·실패·시간 초과·취소 어느 쪽이든 종료 처리 즉시 메모리에서 해제. 대기열 시간 초과도 그 시점. 생성 중에 취소·시간 초과된 작업은 진행 중이던 연산이 멈추는 대로 해제(4.4절) |
| 결과 PNG | 첫 조회 응답 직후. 조회가 없으면 완료 후 600초(JOSEON_RESULT_TTL_SEC). 취소된 작업은 저장하지 않음(생성 중 취소는 연산을 중단하므로 대개 결과가 만들어지지 않고, 만들어져도 버림). 생성 시간 초과 뒤 늦게 끝난 결과는 버림 |
| 작업 메타데이터(job_id·상태·수치 지표) | 서버 프로세스가 살아 있는 동안 메모리에 남음(이미지 없음). 재기동 시 소멸 |

관람객 이탈이나 백엔드 연결 끊김으로 조회되지 않은 결과는 600초에 지워진다. 아직 끝나지 않은 작업은 백엔드가 IMG-003을 보내면 즉시 취소되어 결과가 남지 않고, 생성 중이었다면 연산을 중단하고 다음 작업으로 넘어간다(4.4절). 이미 끝난 작업이면 409이며, 결과는 조회하거나 600초가 지나야 지워진다.

로그: 서버는 로그를 남기지 않는다. 액세스 로그(메서드·경로·상태 코드), 입력·출력 거절 사유, 작업 오류를 기록하지 않으며, 거절·실패 사유는 응답의 status·reason_code로만 확인한다. 서버 앞에 리버스 프록시를 두면 그쪽 액세스·본문 로깅을 꺼야 한다. 422 응답 본문에는 FastAPI 관례대로 잘못된 입력값이 되돌아가지만 서버에 남지는 않는다.

### 3.9. metrics 규격

input_quality.metrics와 output_quality.metrics는 문자열 키 → 숫자(float) 값 맵이다. 이미지 내용이나 문자열은 담지 않는다. 키는 늘 수 있으므로 백엔드는 특정 키에 의존하지 않고 숫자 맵으로만 다룬다.

표제목: <표 1-25> metrics 키(현재) {#tbl-1-25 style=basic variant=compact}

| 구분 | 키 | 설명 |
|---|---|---|
| 입력 | min_side | 이미지 짧은 변(px). IMAGE_TOO_SMALL로 거절된 경우에만 |
| 입력 | face_count | 검출된 얼굴 수(가장 큰 얼굴 폭의 25% 미만인 검출 제외) |
| 입력 | face_ratio | 얼굴 크기 / 이미지 짧은 변 |
| 입력 | blur_variance | 얼굴 영역 라플라시안 분산 |
| 입력 | eye_count | 검출된 눈 수(0 또는 2) |
| 입력 | roll_deg, yaw_deg | 기울기·좌우 회전(도). 눈이 검출된 경우에만 |
| 출력 | output_min_side | 결과 짧은 변(px) |
| 출력 | face_detected | 결과 얼굴 검출 여부(0/1) |
| 출력 | identity_similarity | 입력 얼굴 유사도(0~1, 대리 지표) |

거절 단계에 따라 입력 키는 앞쪽 일부만 있을 수 있다(예: FACE_NOT_DETECTED면 face_count만, IMAGE_TOO_SMALL이면 min_side만). UNSUPPORTED_MIME·INVALID_IMAGE는 빈 객체다.

## 4. IMG-003 생성 취소

### 4.1. 기본 정보

표제목: <표 1-26> IMG-003 기본 정보 {#tbl-1-26 style=basic}

| 항목 | 명세 |
|---|---|
| Method | DELETE |
| Path | /api/v1/generations/{job_id} |
| 기능 | 생성 작업 취소. 대기 중이든 생성 중이든 즉시 취소 |
| Query / Request Body | 없음 |
| 정상 응답 | HTTP 202 |
| Response Body | JSON 객체 |
| 취소 상태 | CANCELLED |
| 완료 확인 | 불필요. 응답 시점에 취소가 확정되어 있다 |

### 4.2. 요청 필드

표제목: <표 1-27> IMG-003 요청 필드 {#tbl-1-27 style=basic}

| 위치 | 필드 | 타입 | 필수 | 설명 |
|---|---|---|---|---|
| Path | job_id | string | O | 취소할 작업 ID |

### 4.3. 응답 필드

표제목: <표 1-28> IMG-003 응답 필드 {#tbl-1-28 style=basic}

| 필드 | 타입 | 설명 |
|---|---|---|
| job_id | string | 취소 요청한 작업 ID |
| status | string | 항상 CANCELLED(4.4절) |

### 4.4. 응답 상태

취소는 확인을 기다리지 않고 요청 즉시 확정된다. 취소 응답의 status는 항상 CANCELLED이고, 이후 IMG-002 조회도 항상 status CANCELLED / reason_code CANCELLED / result null이다. v0.4까지 생성 중 작업에 돌려주던 CANCEL_REQUESTED는 나오지 않는다. 서버의 OpenAPI 스키마가 작업 상태 10종을 허용하는 것은 enum 재사용 때문이다.

표제목: <표 1-29> IMG-003 응답 상태 {#tbl-1-29 style=basic}

| 요청 시점의 작업 상태 | 응답 | 서버 동작 | 서비스 처리 |
|---|---|---|---|
| 대기 중(QUEUED) | 202, CANCELLED | 대기열에서 빼고 생성을 시작하지 않음 | 조회 종료 |
| 생성 중(RUNNING) | 202, CANCELLED | 진행 중이던 생성 연산을 중단. 결과를 저장·반환하지 않음. 연산이 멈추면 대기 중인 다음 작업이 시작 | 조회 종료, 결과 노출 금지 |
| 이미 취소됨(CANCELLED) | 202, CANCELLED | 변화 없음(멱등) | 조회 종료 |
| 그 밖의 종료 상태 | 409 | 변화 없음. 이미 만들어진 결과는 3.8절 규칙대로 남음 | 4.5절 |

취소 응답은 생성 연산이 실제로 멈추기를 기다리지 않고 돌아온다(실측 0.01초 이내). 생성 중인 작업을 취소한 뒤 대기 중이던 다음 작업이 시작되기까지는 취소 시점에 따라 4~18초였고, 그 작업의 생성 시간은 평소와 같았다(개발 서버, GPU 1장에 모델을 번갈아 올리는 현재 구성, 2026-11-19 실측). 모델을 GPU로 올리거나 내리는 동안에는 연산을 끊을 수 없기 때문이다. 모델을 GPU에 계속 올려 둔 구성에서는 이 간격이 0.1~0.2초였다(2026-11-18 실측, GPU 2장).

취소와 생성 완료가 거의 동시에 일어나면 서버가 먼저 처리한 쪽으로 정해진다. 완료가 먼저면 취소 요청은 409이고 결과는 3.8절 규칙대로 남는다. 취소가 먼저면 CANCELLED이고 결과는 버려진다.

### 4.5. HTTP 응답

표제목: <표 1-30> IMG-003 HTTP 응답 {#tbl-1-30 style=basic}

| HTTP | 조건 | 클라이언트 처리 |
|---|---|---|
| 202 | 취소 확정 | 해당 작업 조회 종료 |
| 404 | 없는 작업 ID | job_id 확인 |
| 409 | 취소 외의 사유로 이미 종료된 작업(SUCCEEDED, INPUT_REJECTED, OUTPUT_REJECTED, GENERATION_FAILED, QUEUE_TIMEOUT, GENERATION_TIMEOUT)에 취소 요청. detail에 그 상태가 들어 있다(1.5절) | 해당 작업 취소 요청 종료 |

OpenAPI 문서의 422는 경로 변수 검증용 자동 항목이며 실제로 발생하는 조건은 없다.

### 4.6. 요청·응답 예시

**요청: DELETE /api/v1/generations/job_001**

**취소 응답: HTTP 202**

```json
{
  "job_id": "job_001",
  "status": "CANCELLED"
}
```

**취소 후 조회 응답(IMG-002): HTTP 200**

```json
{
  "job_id": "job_001",
  "status": "CANCELLED",
  "reason_code": "CANCELLED",
  "input_quality": {
    "passed": true,
    "reason_code": null,
    "metrics": {}
  },
  "output_quality": null,
  "result": null
}
```

**이미 끝난 작업에 취소 요청한 응답: HTTP 409**

```json
{
  "detail": "job already finished: SUCCEEDED"
}
```

## 5. IMG-004 서버 상태 조회

### 5.1. 기본 정보

표제목: <표 1-31> IMG-004 기본 정보 {#tbl-1-31 style=basic}

| 항목 | 명세 |
|---|---|
| Method | GET |
| Path | /health |
| 기능 | 서버 준비 상태 및 대기·실행 작업 수 조회 |
| Path / Query / Request Body | 없음 |
| 응답 | HTTP 200(ok) 또는 503(loading·error); status, model_loaded, queued, running, detail |

### 5.2. 응답 필드

표제목: <표 1-32> IMG-004 응답 필드 {#tbl-1-32 style=basic}

| 필드 | 타입 | 설명 |
|---|---|---|
| status | string | 5.3절의 서버 상태 |
| model_loaded | boolean | 생성 모델 적재 완료 여부 |
| queued | integer | 대기 중인 작업 수. 취소된 작업은 세지 않음 |
| running | integer | 생성 중인 작업 수(0 또는 1). 취소된 작업은 취소 즉시 빠진다 |
| detail | string 또는 null | status = error일 때 적재 실패 사유 |

### 5.3. 서버 상태와 모델 적재

생성 모델은 서버 기동 시 적재한다. 첫 생성 요청에서 적재하지 않는다. 적재가 끝나기 전에는 status = ok를 돌려주지 않으며, 그 사이 들어온 생성 접수(IMG-001)는 HTTP 503, detail = MODEL_LOADING으로 거절한다. 따라서 배포·재기동 직후에도 관람객 작업에 적재 시간이 얹히지 않고, 별도 예열 호출도 필요 없다.

표제목: <표 1-33> IMG-004 status 값 {#tbl-1-33 style=basic}

| status | HTTP | 의미 | 서비스 처리 |
|---|---|---|---|
| ok | 200 | 모델 적재 완료, 요청 접수 가능 | 정상 |
| loading | 503 | 기동 직후 모델 적재 중 | 생성 요청을 보내지 않고 재시도. 모델 파일이 서버에 있으면 약 40초~2분 30초(재부팅 직후처럼 디스크에서 처음 읽을 때는 2~6분), 없으면 다운로드(약 34 GB) 시간 |
| error | 503 | 모델 적재 실패. detail에 사유 | 서버 이상으로 판단, 기본 결과물 제공, 운영 담당 호출 |
| (응답 없음) | — | 연결 실패 또는 응답 시간 초과 | 서버 이상으로 판단, 기본 결과물 제공 |

### 5.4. 호출 예시

**요청: GET /health**

**응답: HTTP 200 (준비 완료)**

```json
{
  "status": "ok",
  "model_loaded": true,
  "queued": 0,
  "running": 1,
  "detail": null
}
```

**응답: HTTP 503 (적재 중)**

```json
{
  "status": "loading",
  "model_loaded": false,
  "queued": 0,
  "running": 0,
  "detail": null
}
```

## 6. 예시 표기

### 6.1. 예시 데이터

표제목: <표 1-34> 예시 표기 규칙 {#tbl-1-34 style=basic}

| 표기 | 의미 |
|---|---|
| CHORYE, CHORYE_MALE, REALISTIC | 배경·의상·화풍 ID 예시; 등록 목록(2.3절)의 값 사용 |
| job_001 | 작업 ID 예시; 실제 발급된 값 사용 |
| <JPEG_BASE64>, <PNG_BASE64> | 실제 이미지의 Base64로 대체 |
| metrics: {} | 예시에서 측정 지표 생략; 고정 빈 객체를 의미하지 않음(3.9절) |
| null 검사 객체 | 예시 시점에 해당 검사 결과 없음 |

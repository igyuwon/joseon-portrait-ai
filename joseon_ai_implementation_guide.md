# 조선시대의 나의 모습 — 이미지 합성 AI 구현 가이드

> 목적: VS Code에서 Python 기반 이미지 생성 AI 서버를 개발할 때 사용할 **요구사항·프리셋 규격·API 계약 초안·구현 체크리스트**.  
> 상태: **설계 초안 (Draft)** — 임계값, 모델, 처리시간, 인프라 제약, API 형식 등은 담당자 협의 후 확정.  
> 범위: 관람객의 동의가 완료된 **얼굴 사진 1장 + 의상 프리셋 1장 + 배경 프리셋 1장 + 사전 검수된 프롬프트**로 조선시대 인물 합성 이미지 생성.

## 1. 목표와 역할 분담

서비스 백엔드만 AI 서버를 호출하며, 모바일 웹이 AI 서버를 직접 호출하지 않는다.

```text
[모바일 웹] --촬영/동의--> [서비스 백엔드]
                                  |
                         REST/JSON (인증)
                                  v
                         [AI API 서버/FastAPI]
                                  |
            +---------------------+----------------------+
            |                     |                      |
      [입력품질 검사]       [작업 큐 / GPU Worker]   [작업 상태 관리]
            |                     |                      |
            +-----------> [이미지 합성 모델] ------------+
                                  |
                         [결과 품질/안전 검사]
                                  |
                         [결과 이미지 + 상태]
                                  |
                           [서비스 백엔드]
                                  |
                  성공: 합성 결과 / 입력미달: 재촬영
                  실패·지연·결과미달: 기본 결과물
```

**AI 개발팀 담당**: 얼굴 입력 검사, 승인된 프리셋 적용, 생성 추론, 결과 검사, REST API, 작업 큐/취소/폐기.  
**서비스 담당**: 촬영·동의·연령확인 UI, 화면 분기, 기본 결과물, 운영 이력.  
**공동 협의**: 동시처리량, GPU 분리, API 인증, 수치 기준, 보유기간·로그 정책.

## 2. 이미지 입력 사양

### 2.1 세 이미지 + 프롬프트

| 입력 | 용도 | 공급 주체 | 필수 조건 |
|---|---|---|---|
| 얼굴 사진 `face_image` | 동일인 정체성 유지 | 촬영 후 서비스 백엔드 | 동의 완료, 얼굴 1명, 품질 검사 통과 |
| 의상 프리셋 `costume_image` | 신체·복장·머리장식·신발 | AI팀 사전 제작·검수 | 성별/스타일별 승인 프리셋, 얼굴 없음 |
| 배경 프리셋 `background_image` | 조선시대 환경 | AI팀 사전 제작·검수 | 사람 없음, 중앙 인물 배치 공간 확보 |
| `prompt` | 합성 조건/연출 | AI팀 사전 검수 | 자유문장 입력 불가; 프리셋에 고정 |

**중요**: 논리적인 모델 입력은 3장+프롬프트지만, 프로덕션 API는 `preset_id`만 받아 서버 내부의 승인된 의상/배경/프롬프트를 찾아 적용하는 구조를 **권장**한다. 클라이언트가 의상·배경 이미지나 자유 프롬프트를 마음대로 치환할 수 없게 해야 G-01의 통제형 조건에 부합한다. 원 요구에서 '프리셋 조건을 입력받는다'는 문구가 있어 실제 전달 형태는 백엔드와 최종 합의 필요.

### 2.2 의상 프리셋 필수 제약

- **신발 포함**: 발끝이 잘리지 않는 전신 정면 구도.
- **모자/머리장식 부착**: 의상과 별도 파일이 아닌 **하나의 프리셋 이미지 안에 포함**.
- **어두운 부품 대비**: 검정 모자·신발·남색 옷의 윤곽이 배경에서 명확하게 구분되도록 밝은 단색/중립 배경 사용.
- **성별에 따른 구분**: `male` / `female` 프리셋을 따로 보유. 특정 인물이 아니라 의상 자체가 성별/스타일을 구분하도록 설계.
- **얼굴 없음**: 별도로 촬영할 관람객 얼굴을 삽입할 수 있도록 얼굴 영역을 비워 둘 것.
- **전신/정면/중앙 정렬**: 복장 전체와 머리장식이 프레임 안에 들어올 것.
- 장기적으로 배경제거용 **알파 마스크(PNG)** 와 얼굴 삽입 영역의 **마스크/랜드마크**를 별도 자산으로 갖추는 것을 권장. 현재 생성 이미지들은 밝은 배경의 시각적 프리셋으로, 투명 PNG 및 마스크가 자동으로 제공되는 것은 아님.

### 2.3 배경 프리셋 필수 제약

- **사람 없는 배경**만 허용 (실루엣, 군중, 얼굴, 인형도 검수 대상).
- **화면 중앙은 인물이 서 있을 수 있도록 비움**. 기둥, 나무, 가구 등이 중앙 인물과 겹치지 않게 구성.
- 인물 발이 닿을 **바닥 면**과 원근감을 확보.
- 의상과 맞는 조명 방향/카메라 화각/시점을 최대한 일치.
- 출력 비율과 여백은 고정(초기 샘플: **3:4 세로**). 최종 해상도 미정.

### 2.4 현재 제작된 테스트 프리셋

| 프리셋 ID(제안) | 파일 | 설명 |
|---|---|---|
| `JOSEON_MALE_001` | `assets/costume_male.png` | 남성: 갓, 짙은 남색/금색 복장, 신발 포함, 얼굴 비움 |
| `JOSEON_FEMALE_001` | `assets/costume_female.png` | 여성: 머리장식, 붉은색 궁중풍 한복, 신발 포함, 얼굴 비움 |
| `JOSEON_PALACE_001` | `assets/background_palace.png` | 궁궐 안뜰, 중앙 통로 비움, 인물 없음 |

> **주의**: 이미지들은 **스타일 검증용 시안**이다. 시대별 복식 고증·오류(예: 직위/신분별 복장), 사용 권리, 안전성 및 합성 성능 검수 후 운영 프리셋으로 승격해야 한다. 얼굴 구멍이 비어 있다는 사실만으로 자연스러운 합성이 보장되지는 않는다.

## 3. 모델 및 파이프라인 설계

```text
얼굴 이미지 디코드/메타데이터 검증
  -> 입력품질 검사: 얼굴 수, 최소 얼굴 크기, 흐림, 회전, 가림, 해상도
  -> preset_id 검증 및 내부 프리셋 2장 + 고정 prompt 조회
  -> 얼굴 정체성 정보 추출 (필요 시 임베딩/랜드마크)
  -> 의상/배경/얼굴 조건 기반 이미지 합성 추론
  -> 출력 검사: 얼굴 검출, 신원 유사도, 형태/손발 품질, 안전성
  -> 성공 시 결과 바이트 반환; 실패 시 세부 상태·사유 반환
  -> 요청별 이미지 버퍼·임시 파일·임베딩 폐기
```

모델 구성의 후보는 이미지 편집/합성 기반 모델(예: FLUX 계열) + 얼굴 정체성 보존 기법이다. **어떤 모델이 3장 이미지와 프롬프트를 한 번에 안정적으로 처리하는지는 PoC로 검증해야 한다.** 필수 검증 지표: 정체성 보존, 의상/신발/머리장식 보존, 배경 일관성, GPU VRAM, 지연시간. 단순 얼굴 붙여넣기와 생성 기반 재합성은 결과가 다르므로 목표 품질을 먼저 정할 것.

### 3.1 품질 검사 후보

| 단계 | 검사 항목 | 실패 코드 예시 | 기준 |
|---|---|---|---|
| 입력 | 얼굴 없음 | `FACE_NOT_DETECTED` | 미정 |
| 입력 | 얼굴 2명 이상 | `MULTIPLE_FACES` | 정확히 1명 권장 |
| 입력 | 흐림 | `IMAGE_BLURRY` | 미정 |
| 입력 | 얼굴 크기 작음 | `FACE_TOO_SMALL` | 미정 |
| 입력 | 얼굴 회전 과다 | `INVALID_FACE_POSE` | 미정 |
| 입력 | 이미지 디코드 실패 | `INVALID_IMAGE` | 파싱 실패 |
| 출력 | 얼굴 정체성 미달 | `IDENTITY_MISMATCH` | 미정 |
| 출력 | 구조·품질 미달 | `OUTPUT_QUALITY_LOW` | 미정 |
| 출력 | 안전성 미달 | `UNSAFE_OUTPUT` | 미정 |

수치 기준을 임의로 서비스에 하드코딩하지 말고 환경설정으로 관리. 입력품질 불합격은 **생성 GPU 작업을 시작하지 않고 즉시 거부**한다.

## 4. REST API 계약 초안 (확정 전)

### 4.1 권장 비동기 작업 API

| Method | Path | 의미 |
|---|---|---|
| `POST` | `/api/v1/generations` | 검증 후 생성 작업 접수 |
| `GET` | `/api/v1/generations/{job_id}` | 대기·진행·완료·실패 상태 조회 |
| `DELETE` | `/api/v1/generations/{job_id}` | 취소 요청 및 미전달 결과 폐기 |
| `GET` | `/health` | API 프로세스 헬스체크 |

모든 예시는 **제안안**이며 서버 담당자 협의 시 URI/필드명/상태/인증을 확정할 것.

#### POST 요청 예시

```json
{
  "exhibit_id": "EXHIBIT_001",
  "experience_type": "JOSEON_PORTRAIT",
  "preset_id": "JOSEON_MALE_001",
  "face_image": {
    "mime_type": "image/jpeg",
    "data_base64": "<BASE64_IMAGE_DATA>"
  }
}
```

`preset_id`는 성별/의상/배경/고정 프롬프트의 승인된 조합을 서버에서 조회하는 키로 사용. 여러 배경 조합이 필요하면 승인된 조합 ID를 추가. 관람객 자유 프롬프트 필드는 제공하지 않음.

#### POST 수락 응답 예시

```json
{
  "job_id": "job_12345",
  "status": "QUEUED",
  "reason_code": null
}
```

입력 품질을 POST에서 동기 검사한 경우, 불합격이면 `INPUT_REJECTED` 결과를 반환하거나 API 오류 응답으로 처리할 수 있다. **HTTP 코드 ↔ 작업 상태 매핑은 추가 확정 필요.**

#### GET 성공 응답 예시

```json
{
  "job_id": "job_12345",
  "status": "SUCCEEDED",
  "reason_code": null,
  "input_quality": {"passed": true},
  "output_quality": {"passed": true, "safety_passed": true},
  "result": {
    "mime_type": "image/png",
    "data_base64": "<BASE64_GENERATED_IMAGE>"
  }
}
```

#### GET 실패 응답 예시

```json
{
  "job_id": "job_12345",
  "status": "OUTPUT_REJECTED",
  "reason_code": "IDENTITY_MISMATCH",
  "input_quality": {"passed": true},
  "output_quality": {"passed": false, "safety_passed": true},
  "result": null
}
```

**안전 기본안**: `OUTPUT_REJECTED` 이미지 자체는 서비스에 노출하지 않는다. 요구사항에는 '판정과 함께 반환'이라 쓰였으나 안전성 미달 이미지 반환 위험이 있으므로, **품질 미달·안전성 미달을 구별하고 이미지 반환 여부를 발주 측과 합의**할 것.

### 4.2 작업 상태와 화면 분기

| 상태 | 뜻 | 서비스 처리 |
|---|---|---|
| `QUEUED` | 대기 중 | 로딩 표시 |
| `RUNNING` | 생성 중 | 로딩 표시 |
| `SUCCEEDED` | 생성 및 판정 합격 | 합성 이미지 표시 |
| `INPUT_REJECTED` | 입력품질 미달 | 재촬영 |
| `GENERATION_FAILED` | 모델 실행 실패 | 기본 결과물 |
| `QUEUE_TIMEOUT` | 대기열 시간 초과 | 기본 결과물 |
| `GENERATION_TIMEOUT` | 생성 시간 초과 | 기본 결과물 |
| `OUTPUT_REJECTED` | 결과 품질/안전성 미달 | 기본 결과물 |
| `CANCEL_REQUESTED` | 취소 수락, 처리 중 | 결과 노출 금지 |
| `CANCELLED` | 취소 완료·데이터 폐기 | 결과 노출 금지 |

HTTP `200/202/400/401/404/409/413/429/500/503` 등은 별도 API 문서에 맵핑하고 `reason_code`를 기계적으로 파싱 가능하게 정의. 재시도는 **중복 생성 방지 키(idempotency key)**, 최대 재시도 횟수, 429/503 처리 정책까지 협의.

### 4.3 취소 및 폐기 주의사항

- `DELETE`는 **취소 요청**이지 반드시 GPU 연산을 즉시 중단했다는 보장은 아님.
- 큐에서 아직 시작하지 않은 작업은 즉시 제거. 실행 중 작업은 중단 가능 시 안전한 지점에서 중단, 그렇지 않으면 완료 즉시 결과 폐기.
- 취소 상태의 결과는 `GET`에서 **절대 반환하지 않음**.
- 중복·레이스 방지: `SUCCEEDED`와 `CANCEL_REQUESTED`가 경합하면 서버 상태 전이 정책을 정의.
- RAM, Redis, GPU 메모리, 임시 파일, 로그/트레이싱에 원본 이미지 또는 결과 이미지가 남지 않도록 점검.
- 취소 성공이 곧 물리적으로 모든 캐시가 0바이트라는 의미가 되지 않도록 폐기 완료의 정의를 문서화.
- `GET` 성공 결과를 한번 반환한 뒤의 TTL, 재조회 허용 여부, 결과 폐기 시점은 반드시 합의.

## 5. Python/FastAPI 권장 프로젝트 구조

```text
joseon-ai/
├─ app/
│  ├─ main.py                   # FastAPI entry
│  ├─ api/routes.py             # 생성/조회/취소 endpoints
│  ├─ schemas.py                # Pydantic 요청·응답 타입
│  ├─ config.py                 # 임계값, 시간제한, 제한량
│  ├─ services/
│  │  ├─ input_quality.py      # 얼굴 검출·블러 등
│  │  ├─ preset_registry.py    # 승인된 preset_id 조회
│  │  ├─ generator.py          # 모델 추론 wrapper
│  │  └─ output_quality.py     # 정체성·품질·안전성
│  ├─ workers/gpu_worker.py     # 별도 프로세스/서비스
│  ├─ queue.py                  # 작업 상태·대기열
│  └─ security.py               # 인증·요청 검증
├─ assets/
│  ├─ costume_male.png
│  ├─ costume_female.png
│  └─ background_palace.png
├─ tests/
│  ├─ test_input_quality.py
│  ├─ test_api_contract.py
│  ├─ test_cancellation.py
│  └─ test_generation_pipeline.py
├─ requirements.txt
└─ README.md
```

참고 라이브러리(후보): `fastapi`, `uvicorn`, `pydantic`, `Pillow`, `opencv-python-headless`, 얼굴 검출/임베딩 엔진, 이미지 생성 추론 프레임워크, `redis` 및 독립 GPU Worker. 구체 패키지/버전과 라이선스는 모델 선정 시 고정. 무거운 GPU 추론을 FastAPI 이벤트 루프에서 직접 실행하지 않는 편이 좋다.

### 고정 프리셋 등록 예시 (설계 예시)

```python
PRESETS = {
    "JOSEON_MALE_001": {
        "gender_style": "male",
        "costume_path": "assets/costume_male.png",
        "background_path": "assets/background_palace.png",
        "prompt_id": "JOSEON_ROYAL_PORTRAIT_V1",
    },
    "JOSEON_FEMALE_001": {
        "gender_style": "female",
        "costume_path": "assets/costume_female.png",
        "background_path": "assets/background_palace.png",
        "prompt_id": "JOSEON_ROYAL_PORTRAIT_V1",
    },
}
```

### 고정 합성 프롬프트 예시 (PoC용)

```text
Create a photorealistic full-body portrait of the person from the provided face photo,
wearing the exact approved Joseon-era costume reference including its headwear and shoes,
standing naturally at the open center of the provided empty palace courtyard background.
Preserve the person's facial identity and natural facial proportions.
Keep the outfit design, embroidery, colors, footwear and accessories consistent with the reference.
Match camera perspective, scale, lighting and contact shadows to the background.
One person only. No extra people, no extra limbs, no modern objects, no text.
```

이 프롬프트는 **개발 테스트용 제안**이다. 실제 모델에 따라 프롬프트 구조, 이미지 순서, conditioning, 마스크 등이 달라질 수 있음.

## 6. 프리셋 검수 체크리스트

### 의상

- [ ] 사람/얼굴/피부가 포함되지 않았는가?
- [ ] 머리장식/모자가 같은 이미지 안에 완전하게 포함됐는가?
- [ ] 신발 양쪽이 모두 보이며 잘리지 않았는가?
- [ ] 검은 모자·검은 신발 등이 배경과 충분히 대비되는가?
- [ ] 의상이 중앙 정렬된 정면 전신 구도인가?
- [ ] 얼굴 삽입 위치가 명확하고 머리장식과 겹침이 최소화되는가?
- [ ] 남성/여성 프리셋을 구별하고 버전을 관리하는가?
- [ ] 의상 색·문양·머리장식에 역사적/문화적 오류가 없는가?

### 배경

- [ ] 배경 안에 사람이 없는가?
- [ ] 화면 중앙 인물 위치에 방해물이 없는가?
- [ ] 발이 닿을 바닥이 자연스러운가?
- [ ] 카메라 시점과 광원이 의상 합성과 잘 맞는가?
- [ ] 인물 합성 후 원근·크기·그림자가 어색하지 않은가?

## 7. PoC / 성능 / 운영 테스트

| 테스트 | 확인 사항 |
|---|---|
| 입력 얼굴 없음 | 생성 미실행, `INPUT_REJECTED` 반환 |
| 얼굴 여러 명 | 원칙적으로 거부 |
| 흐릿한 입력 | 기준 미달 이유가 명확한가 |
| 정상 남성/여성 프리셋 | 의상·장식·신발 보존, 얼굴 일치 |
| 어려운 사진(각도/안경/조명) | 얼굴 유사도·실패율 확인 |
| 출력 품질 미달 | 이미지 미노출, `OUTPUT_REJECTED` |
| 안전성 미달 | 이미지 미노출, 사유 기록 |
| GPU 큐 초과 | `QUEUE_TIMEOUT`, 기본 결과물 전환 |
| 생성 시간 초과 | `GENERATION_TIMEOUT` |
| 대기 중 취소 | 실행 전 제거, 원본 폐기 |
| 실행 중 취소 | 중단 또는 종료 직후 결과 폐기 |
| 동시 10/20/50명 등 | 실제 목표값 결정 후 지연/VRAM/실패율 측정 |
| 프로세스 재시작 | 작업 유실·상태 불일치 방지 |
| 중복 요청 | 중복 생성·과금·메모리 증가 방지 |

평가지표 후보: `input_reject_rate`, `generation_success_rate`, `output_reject_rate`, `queue_wait_p50/p95`, `generation_latency_p50/p95`, `gpu_peak_vram`, `cancellation_completion_time`, `identity_similarity`. **수치 SLA와 합격 임계값은 모두 미정.**

## 8. 보안·개인정보·로그 원칙

1. 모바일→AI 서버 직접 접근 금지. 서비스 백엔드만 인증된 요청 발송.
2. HTTPS/TLS, API 인증 및 최소 권한 적용. 인증 수단(API Key/mTLS/OAuth 등)은 통합 설계에 따름.
3. 서버/리버스프록시의 요청 본문 로깅 비활성화. 얼굴 이미지·프롬프트/생성 결과 바이트, 얼굴 임베딩을 로그에 기록하지 않음.
4. 업로드 크기/픽셀 수/지원 MIME/디코딩 제한; Base64는 용량을 증가시키므로 요청 제한 확정.
5. 원본·결과를 디스크/오브젝트 스토리지에 영구 저장하지 않음. 불가피한 임시 버퍼·캐시의 범위, TTL, 폐기 방식 합의.
6. 요청 추적은 `request_id/job_id`, 상태, 사유, 시간, 모델·프리셋 버전, 처리량 지표 중심으로 수행하고 개인정보 결합을 최소화.
7. 모델 제공사로 이미지를 보내는 외부 API 사용 여부는 개인정보 정책과 폐쇄망/보안 요구를 확인한 후 결정.
8. 생성 모델 및 얼굴 분석 모델의 **상업용 라이선스** 확인.

## 9. 확정해야 하는 이슈 (회의 체크리스트)

| 이슈 | 제안/선택지 | 영향 |
|---|---|---|
| 입력품질 수치 | 얼굴 크기·블러·포즈 임계값 데이터셋 검증 | 재촬영 빈도 |
| 결과품질 수치 | 정체성 유사도/왜곡/안전성 기준 | 성공률, 기본 결과물 비율 |
| 프리셋 계약 | API에서 `preset_id`만 전달(권장) 또는 승인 이미지 본문 전달 | 보안, 버전, 요청 크기 |
| 응답 방식 | 작업 ID 기반 비동기 방식(권장) 또는 단일 동기 | 취소, 로딩 UI, 타임아웃 |
| 이미지 형식 | JSON Base64 우선 검토, 이미지 크기 제한 필요 | 네트워크/메모리 비용 |
| GPU 자원 | 전용 GPU 또는 Worker별 자원/큐 격리 | 비전AI 간섭, 처리량 |
| 동시 사용자 | 목표 동시 처리, 평균/최악 생성 시간 | GPU 대수·큐 길이 |
| 취소 프로토콜 | DELETE 상태 전이, 강제중단 가능성, 폐기 완료 정의 | 뒤로가기 대응 |
| 결과 보유 | 일회성 조회/TTL 및 재조회 정책 | 미저장 원칙·UX |
| 부적합 이미지 반환 | 결과 미달 시 이미지 미반환 권장 | 안전성·원 요구 해석 |
| 동의/연령정책 | 서비스 인증/동의 확인 책임 | 법무·개인정보 적합성 |

## 10. 실제 개발 순서

1. **프리셋 2종+배경 1종 검수**: 현재 샘플로 얼굴·의상·배경 합성 가능한지 수동 확인.
2. **모델 PoC**: 샘플 얼굴(적법한 테스트 데이터)로 정체성/복식 보존·추론 시간·VRAM 측정.
3. **입력품질 모듈**: 흐림·얼굴 수·크기·포즈 조건 구현, 기준값 실험.
4. **출력품질 모듈**: 유사도/구조/안전성 판정 구축.
5. **API**: OpenAPI(JSON) 스키마, 인증, 요청 검증, 상태·사유 일관성.
6. **GPU Worker/큐**: 용량 제한, 타임아웃, 취소, 반환 후/취소 후 폐기.
7. **통합 테스트**: 서비스 화면의 재촬영·기본 결과물 분기와 부하/장애 테스트.
8. **인계 산출물**: API 정의서(OpenAPI), 프리셋·모델 버전, 환경 변수 목록, 배포·운영 매뉴얼, 성능 시험 결과, 변경 이력.

---

## 11. 완료 정의 (Definition of Done)

- [ ] 승인된 ID 외 프리셋/자유 프롬프트 거부
- [ ] 세 이미지 조건으로 조선시대 전신 인물 합성 기능 확인
- [ ] 입력 미달 시 GPU 추론 시작하지 않음
- [ ] 성공·입력미달·큐초과·시간초과·생성실패·결과미달·취소 상태 구별
- [ ] 취소 이후 결과가 반환되지 않음
- [ ] 촬영·생성 이미지 영구 저장이 없고 로그에 이미지 내용이 없음
- [ ] GPU 자원 간섭·동시처리 목표 검증
- [ ] 서비스 백엔드 계약 테스트 및 OpenAPI 인계 완료

**이 문서는 바로 실행되는 프로그램이 아니라, 구현 작업을 위한 기준 문서다.** API와 모델 선택 및 수치 기준은 설계 단계에서 변경될 수 있다.

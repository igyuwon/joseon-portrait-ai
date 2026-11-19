# joseon-ai 폐쇄망(인터넷 없는 서버) 설치 안내

번들 하나(약 37GB)만 반입하면 인터넷 없이 설치·운영할 수 있다. 번들은 13번 서버에서
`deploy/offline/make_bundle.sh` 로 만든다. 이 문서는 **2차 번들(2026-11-10-v2)** 기준이다.

## 0. 번들 버전

1차와 2차는 각각 그것만으로 설치되는 전체 번들이다. 모델·패키지·코드는 같고 **기본 설정값 두 개만 다르다.**

| 항목 | 1차 `joseon-ai-offline-2026-11-06` | 2차 `joseon-ai-offline-2026-11-10-v2` |
|---|---|---|
| 모델 | Qwen-Image-Edit-2509 GGUF Q6_K + Lightning 4스텝 LoRA | 같음 |
| 패키지 | 휠 73개, CPython 3.12.16 | 같음 |
| 코드 | app/ = d422ba2 (아카이브 커밋 90ee995) | 같음 (아카이브 커밋 8d43000, app/·assets 내용 동일) |
| `JOSEON_STAGE0` 기본값 | 1 (모자·안경 제거 단계 켬, 13번 운영과 같음) | **0 (끔)** |
| `JOSEON_SEED` 기본값 | 2024 (13번 운영과 같음) | **1024** |
| 대상 서버 요구사항 | 2절 | 같음 |

두 값은 설치 뒤 `joseon-ai.env` 에서 언제든 바꿀 수 있으므로, 이미 설치한 1차를 2차와 같게 쓰려면 그 두 줄만 고치고 재시작하면 된다.
Stage 0 을 끄면 입력 사진의 안경·모자가 지워지지 않고 그대로 반영되며, 장당 생성 시간이 30초 이상 줄어든다.

## 1. 번들 구성

API 운영에 필요한 것만 들어 있다(테스트·문서·실험 스크립트·이전 의상 자산·RGBA 원본은 제외).

> **코드 구조 변경(2026-11-16).** 1·2차 번들의 코드 아카이브는 `app/` 구조(실행 모듈 `app.main:app`)다.
> 이후에 만드는 번들에는 `src/config`·`src/inference`·`src/utils`(실행 모듈 `src.inference.generation_api:api`)가
> 들어가고 `scripts/run.sh` 도 그에 맞게 바뀐다. `src/experiments`(고도화 실험)는 번들에 넣지 않는다.
> 아래 구성도·검증 기록의 `app/` 표기는 1·2차 번들 기준이다.
>
> **Stage 0 삭제(2026-11-16).** 입력 사진의 모자·안경 제거 단계는 코드에서 삭제했다. 이후 번들에는
> `JOSEON_STAGE0` 설정이 없고(적어도 무시된다) 항상 1·2차의 "Stage 0 끔"과 같은 동작이다.
> 아래 `JOSEON_STAGE0` 설명은 1·2차 번들에만 해당한다.
>
> **얼굴 검출 모델 추가(2026-11-16).** 이후 번들의 코드 아카이브에는 `assets/models/`(YuNet 얼굴 검출
> 모델 227KB와 MIT 라이선스 파일)가 함께 들어간다. 파이썬 패키지는 그대로다(OpenCV에 포함된 기능).

```
joseon-ai-offline-2026-11-10-v2/
├── README.md                 이 문서
├── SHA256SUMS                반입 후 무결성 확인용 (sha256sum -c SHA256SUMS)
├── app/      18MB            joseon-ai-<커밋>.tar.gz = app/ 코드 + 코드가 참조하는 assets 15장(배경 7·의상 8), COMMIT.txt, sample_face.jpg(점검용)
├── python/   65MB            CPython 3.12.16 독립 실행형(astral-sh/python-build-standalone) — 대상 서버에 파이썬이 없어도 됨
├── wheels/   2.8GB           런타임 패키지 휠 73개: torch 2.5.1+cu121(+torchvision), diffusers 0.41.0.dev0(git d30c748), transformers 5.16.1, accelerate, gguf, peft,
│                             fastapi, uvicorn, opencv-contrib-python-headless 4.11 등 + 의존성. requirements-install.txt 가 설치 목록
├── models/   34GB            Hugging Face 캐시 구조(hub/models--*/refs/main + snapshots/<커밋>/)
│   ├── Qwen/Qwen-Image-Edit-2509          text_encoder 16GB, vae, tokenizer, processor, scheduler (bf16 트랜스포머는 제외)
│   ├── unsloth/Qwen-Image-Edit-2509-GGUF  qwen-image-edit-2509-Q6_K.gguf 17GB (트랜스포머)
│   └── lightx2v/Qwen-Image-Lightning      Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors 0.8GB
└── scripts/                  install.sh · run.sh · check.sh · check_generate.py · joseon-ai.env.example · joseon-ai.service
```

모델·LoRA 라이선스: Qwen-Image-Edit-2509 Apache-2.0, GGUF 변환본 동일, Lightning LoRA Apache-2.0(상업 이용 가능).
Docker 로 배포하려면 저장소의 `deploy/offline/Dockerfile` 을 쓴다(번들에는 넣지 않음, 13번에서 빌드 미검증).

## 2. 대상 서버 요구사항

| 항목 | 요구 | 비고 |
|---|---|---|
| OS | Linux x86_64, glibc 2.28 이상 | Ubuntu 20.04+/RHEL·Rocky 8+. 휠이 manylinux_2_28 |
| GPU | NVIDIA 24GB 이상 1장 | 13번은 RTX 3090 Ti 24GB. L40S·A10 24G·4090도 가능 |
| 드라이버 | NVIDIA 드라이버 525 이상 | 휠이 CUDA 12.1 런타임을 포함하므로 CUDA 툴킷 설치는 불필요. `nvidia-smi` 가 떠야 함 |
| RAM | 64GB 이상 | 모델 적재 시 프로세스 메모리 약 21GB + 페이지 캐시 |
| 디스크 | 번들 37GB + 설치 34GB(모델 복사) | `MODELS=link` 로 설치하면 번들 폴더의 모델을 그대로 써서 34GB 절약 |
| 도구 | bash, tar, rsync, curl | 모두 기본 패키지 |
| 계정 | 일반 사용자로 충분 | systemd 등록만 sudo |

## 3. 반입

인터넷 되는 쪽(13번)에서:

```bash
cd /home/kevin/culture/폐쇄망_bundle
tar cf joseon-ai-offline-2026-11-10-v2.tar joseon-ai-offline-2026-11-10-v2      # 37GB, 압축해도 거의 안 줄므로 압축 생략
```

반입 매체로 옮긴 뒤 폐쇄망 서버에서:

```bash
tar xf joseon-ai-offline-2026-11-10-v2.tar -C /data
cd /data/joseon-ai-offline-2026-11-10-v2 && sha256sum -c SHA256SUMS | grep -v ': OK' || echo "무결성 OK"
```

## 4. 설치

```bash
cd /data/joseon-ai-offline-2026-11-10-v2
bash scripts/install.sh /opt/joseon-ai              # 모델까지 복사(34GB). 번들 폴더를 그대로 둘 거면: MODELS=link bash scripts/install.sh /opt/joseon-ai
```

설치 결과 `/opt/joseon-ai/` 에 `python/`(패키지 포함), `joseon-ai/`(코드), `models/`(HF 캐시), `joseon-ai.env`, `run.sh`, `check.sh`, `joseon-ai.service` 가 생긴다.
설치 중 "soundfile requires cffi" 같은 경고는 무시해도 된다(음성 패키지, 미사용).

## 5. 환경 설정

`/opt/joseon-ai/joseon-ai.env` 를 편집한다. **`JOSEON_API_KEYS` 는 반드시 바꿀 것**(비우면 인증이 꺼진다).

```
JOSEON_API_KEYS=<긴 무작위 문자열>     # 백엔드가 X-API-Key 헤더로 보낼 값. 쉼표로 여러 개
JOSEON_PORT=8077
CUDA_VISIBLE_DEVICES=0                 # 쓸 GPU 번호
JOSEON_STAGE0=0                        # 모자·안경 제거 단계. 2차 기본은 끔(1차·13번 운영은 1)
JOSEON_SEED=1024                       # 2차 기본(1차·13번 운영은 2024)
```

나머지 항목(흐림 기준, 대기열 크기 등)은 저장소 `README.md` "환경변수" 표와 같다. `run.sh` 가
`HF_HOME=/opt/joseon-ai/models HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1` 을 자동으로 붙이므로 Hugging Face 로 나가는 요청은 없다.

## 6. 실행

수동 실행(테스트):

```bash
/opt/joseon-ai/run.sh                 # 포그라운드. 첫 기동은 모델 적재에 2~6분(디스크 속도에 따라)
```

상시 운영(systemd):

```bash
sudo useradd -r -s /usr/sbin/nologin joseon && sudo chown -R joseon /opt/joseon-ai     # 전용 계정(선택)
sudo cp /opt/joseon-ai/joseon-ai.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now joseon-ai
systemctl status joseon-ai
```

## 7. 점검

```bash
/opt/joseon-ai/check.sh
```

`/health` 가 `"status":"ok"` 가 될 때까지 기다린 뒤 샘플 얼굴(`sample_face.jpg`)로 초례 신랑 1장을 생성해
`/opt/joseon-ai/joseon-ai/outputs/check_<시각>.png` 에 저장한다. 처음 1장은 60~110초(2차 기본 설정인 Stage 0 끔이면 약 70초). 백엔드 연동 규격은 `joseon-ai/docs/API_연동.md`.

## 8. 운영 중 참고

- 로그: 남기지 않는다. 서버는 요청·거절·오류를 기록하지 않고 액세스 로그도 꺼져 있다. systemd 유닛은 서버 출력(기동·종료 안내)을 버리므로 `journalctl` 에도 남지 않는다. 거절·실패 사유는 API 응답의 `status`·`reason_code`, 서버 상태는 `/health` 로 확인한다.
- 기동이 안 될 때: `sudo systemctl stop joseon-ai` 뒤 `/opt/joseon-ai/run.sh` 를 포그라운드로 실행해 화면에 나오는 오류를 본다. 화면 출력을 파일로 돌려 저장하지 않는다.
- 코드만 갱신할 때: 13번에서 `git archive` 로 만든 새 `app/joseon-ai-<커밋>.tar.gz` 만 반입해 `/opt/joseon-ai/joseon-ai/` 를 교체하고 재시작. 패키지·모델은 그대로. 단, 구조 변경(2026-11-16, `app/` → `src/`) 전 번들로 설치한 서버는 실행 모듈 경로가 달라졌으므로 새 `scripts/run.sh` 를 `/opt/joseon-ai/run.sh` 로 함께 교체한다.
- 모델·패키지가 바뀔 때: 13번에서 `deploy/offline/make_bundle.sh` 로 번들을 다시 만든다(바뀐 폴더만 반입해도 됨). 패키지 버전은 `constraints.txt` 가 간접 의존까지 전부 고정하므로, 버전을 올릴 때는 그 파일도 같이 고친다.
- GPU 가 안 잡힐 때: `/opt/joseon-ai/python/bin/python3 -c "import torch; print(torch.cuda.is_available())"` 가 False 면 드라이버(≥525)·`nvidia-smi` 확인.
- Docker 로 운영하려면 저장소 `deploy/offline/Dockerfile` 참고(인터넷 되는 빌드 머신에서 `docker build` → `docker save` 로 반입, 모델은 볼륨). 13번 서버에는 Docker 권한이 없어 빌드는 미검증. Docker 는 컨테이너 출력을 기본으로 파일에 남기므로 `docker run --log-driver none` 으로 띄운다.

## 9. 13번 서버 검증 기록

### 1차 번들 (2026-11-06)

번들만으로 `/home/kevin/culture/폐쇄망_bundle/_test_install` 에 설치(`MODELS=link`)한 뒤, HTTP(S) 프록시를 닫힌 포트로 돌리고
`HF_ENDPOINT` 도 막은 상태(= 네트워크 완전 차단)에서 GPU 1, 포트 8078 로 기동해 `check.sh` 로 1장 생성에 성공했다.
| 단계 | 결과 |
|---|---|
| install.sh | 파이썬 3.12.16 전개, 휠 73개 오프라인 설치(`pip check` 이상 없음), 코드(app/ + assets 15장)·모델 배치 |
| run.sh (네트워크 차단) | 12:20 기동 → 12:22:02 `/health` ok (적재 약 1분 30초, 페이지 캐시 있을 때. 콜드 디스크면 2~6분) |
| check.sh | 초례 신랑 1장 SUCCEEDED, 106초(첫 요청 워밍업 포함). 결과 파일이 13번 운영 8077(같은 코드·시드·Stage 0 켬)의 출력과 바이트 단위로 같음 |
| 인증 | X-API-Key 없이 POST → 401 |

번들을 만들며 걸렸던 문제(모두 반영됨):
1. diffusers(git 빌드)의 의존 패키지가 빠짐 → `pip download` 로 의존성까지 받도록 수정.
2. 독립 실행형 파이썬이 실행 계정의 `~/.local/lib/python3.12/site-packages` 를 읽어 엉뚱한 패키지(soundfile)를 import → 모든 스크립트에 `PYTHONNOUSERSITE=1`.
3. `opencv-python-headless 5.0` 에는 `cv2.CascadeClassifier` 가 없다(13번은 같이 깔린 contrib 4.11 이 쓰이고 있었음) → `opencv-contrib-python-headless 4.11.0.86` 으로 고정.
4. 패키지를 런타임 필요분으로 줄이면서 torchvision 을 뺐더니 파이프라인 적재 실패(transformers 의 Qwen2VL 비디오 프로세서가 요구) → 다시 포함. pytest·httpx(테스트용)·sentencepiece 는 제외해도 동작.
5. (2차에서 발견) 고정하지 않은 간접 의존 패키지가 내려받는 날짜에 따라 달라진다. 2026-11-10 에 다시 받으니 click·filelock·importlib_metadata·regex·typer 가 올라가고 `lazy_importer` 가 새로 딸려 왔다 → 73개 전부를 `constraints.txt` 로 고정하고 `pip download -c` 로 받는다.

### 2차 번들 (2026-11-10, `joseon-ai-offline-2026-11-10-v2`)

1차와 다른 것은 `scripts/joseon-ai.env.example` 의 기본값 두 줄(`JOSEON_STAGE0=0`, `JOSEON_SEED=1024`)과 이 문서, `app/COMMIT.txt`(8d43000) 뿐이다.
모델 폴더와 파이썬은 1차와 체크섬이 같고, 휠 73개는 1차 번들의 것을 그대로 넣었다(체크섬 동일). 코드 아카이브는 커밋만 다르고 `app/`·`assets` 내용은 같다.
검증은 1차와 같은 방식(번들만으로 `_test_install` 에 `MODELS=link` 설치, 프록시·`HF_ENDPOINT` 를 닫힌 포트로 막고 GPU 1·포트 8078)으로 했다.

| 단계 | 결과 |
|---|---|
| install.sh | 파이썬 3.12.16 전개, 휠 73개 오프라인 설치(`pip check` 이상 없음), 코드·모델 배치 |
| run.sh (네트워크 차단) | 13:21:00 기동 → 13:22:32 `/health` ok (적재 약 1분 30초, 페이지 캐시 있을 때) |
| check.sh | 초례 신랑 1장 SUCCEEDED, 71초(첫 요청 워밍업 포함, Stage 0 끔). 결과 파일이 13번에서 같은 조건(Stage 0 끔, 시드 1024, 같은 얼굴 사진)으로 만든 2026-11-05 실험 출력과 픽셀 차 0 |
| 인증 | X-API-Key 없이 POST → 401 |

# joseon-ai 폐쇄망(인터넷 없는 서버) 설치 안내

번들 하나(약 37GB)만 반입하면 인터넷 없이 설치·운영할 수 있다. 번들은 13번 서버에서
`deploy/offline/make_bundle.sh` 로 만들며, 2026-11-06 번들은 코드 **d422ba2** 기준이다.

## 1. 번들 구성

API 운영에 필요한 것만 들어 있다(테스트·문서·실험 스크립트·이전 의상 자산·RGBA 원본은 제외).

```
joseon-ai-offline-2026-11-06/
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
tar cf joseon-ai-offline-2026-11-06.tar joseon-ai-offline-2026-11-06      # 37GB, 압축해도 거의 안 줄므로 압축 생략
```

반입 매체로 옮긴 뒤 폐쇄망 서버에서:

```bash
tar xf joseon-ai-offline-2026-11-06.tar -C /data
cd /data/joseon-ai-offline-2026-11-06 && sha256sum -c SHA256SUMS | grep -v ': OK' || echo "무결성 OK"
```

## 4. 설치

```bash
cd /data/joseon-ai-offline-2026-11-06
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
JOSEON_STAGE0=1                        # 13번 운영과 같은 값(모자·안경 제거 단계)
JOSEON_SEED=2024
```

나머지 항목(흐림 기준, 대기열 크기 등)은 `joseon-ai/README.md` "환경 변수" 표와 같다. `run.sh` 가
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
journalctl -u joseon-ai -f
```

## 7. 점검

```bash
/opt/joseon-ai/check.sh
```

`/health` 가 `"status":"ok"` 가 될 때까지 기다린 뒤 샘플 얼굴(`sample_face.jpg`)로 초례 신랑 1장을 생성해
`/opt/joseon-ai/joseon-ai/outputs/check_<시각>.png` 에 저장한다. 처음 1장은 60~110초. 백엔드 연동 규격은 `joseon-ai/docs/API_연동.md`.

## 8. 운영 중 참고

- 로그: 포그라운드면 표준 출력, systemd 면 `journalctl -u joseon-ai`. 입력·출력 거절 사유는 `입력 거절 job=… reason=…` 줄로 남는다.
- 코드만 갱신할 때: 13번에서 `git archive` 로 만든 새 `app/joseon-ai-<커밋>.tar.gz` 만 반입해 `/opt/joseon-ai/joseon-ai/` 를 교체하고 재시작. 패키지·모델은 그대로.
- 모델·패키지가 바뀔 때: 13번에서 `deploy/offline/make_bundle.sh` 로 번들을 다시 만든다(바뀐 폴더만 반입해도 됨).
- GPU 가 안 잡힐 때: `/opt/joseon-ai/python/bin/python3 -c "import torch; print(torch.cuda.is_available())"` 가 False 면 드라이버(≥525)·`nvidia-smi` 확인.
- Docker 로 운영하려면 저장소 `deploy/offline/Dockerfile` 참고(인터넷 되는 빌드 머신에서 `docker build` → `docker save` 로 반입, 모델은 볼륨). 13번 서버에는 Docker 권한이 없어 빌드는 미검증.

## 9. 13번 서버 검증 기록 (2026-11-06)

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

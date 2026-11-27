# 이미지생성 AI용 RunPod 네트워크 볼륨 런처

2026-11-27 Museum 부하시험에 사용한 macOS 런처다. 기존 네트워크 볼륨에 준비한 코드·패키지를 사용해 새 GPU Pod에 이미지생성 API를 설치한다.

## 실행 조건

- Mac에 Bash, Python 3, curl, SSH, tar, `timeout`, 키체인 CLI `security`가 있어야 한다.
- Mac 키체인에서 RunPod API 키와 앱 키를 읽는다. 기본 서비스 이름은 `vision-ai-museum.runpod.apikey`와 `vision-ai-museum.runpod.app-key`다. 서비스 이름은 `KC_RUNPOD`, `KC_APPKEY`로 지정할 수 있다. SSH 키 기본 경로는 `~/.ssh/id_ed25519`이며 대응하는 공개키도 필요하다.
- 시험 볼륨은 US-GA-2의 `crr2az430s`다. 다른 볼륨은 `VOLUME_ID`와 `DC`를 함께 설정한다. Pod는 같은 DC에 만들어진다.
- 마운트 경로 `/workspace` 아래에 `code/synthetic_h200_20261127_142579c.tar.gz`와 `bundle-chunks/bundle.tar.part-000`부터 `022`까지가 있어야 한다. 코드 묶음에는 배포판의 `scripts/install.sh`·`scripts/start.sh`가 들어 있다. 조각은 wheels와 Python 배포 파일을 담은 단일 tar를 순서대로 분할한 것으로, 제공한 `chunks.sha256`과 일치해야 한다.
- 기본 모델 경로는 Hugging Face다. Pod가 고정 리비전의 모델 31개를 로컬 디스크로 받아 `models.sha256`과 대조한다. 컨테이너 디스크는 최소 60GB로 설정된다.

## 실행과 종료

```bash
cd deploy/runpod/volume
./up.sh
./down.sh <POD_ID>
```

`up.sh`는 과금되는 Pod를 생성한다. 표준출력에 `POD_ID`, `URL`, `GPU`, `COST_PER_HR`, `SSH_SEC`, `BOOT_SEC`, `READY_SEC`, `RESULT`를 한 줄씩 출력한다. `OUT_FILE`을 지정하면 같은 줄을 파일에 추가한다. 종료 시 생성 직후 출력된 Pod ID를 사용한다. `down.sh`는 삭제 뒤 조회 결과가 HTTP 404인지 확인한다. 네트워크 볼륨은 다음 기동에 재사용한다.

기본 GPU 순서는 H200 → H100 80GB다. 11월 27일 본시험은 호출 측에서 `GPUS='NVIDIA H100 80GB HBM3,NVIDIA H200'`을 지정했다. 기본 다운로드는 대형 파일당 16개 고정 Range를 쓴다. `RANGEFETCH_MODE=queue`는 실험 옵션이며 본시험에서 사용하지 않았다.

준비 완료는 공개 `/health`의 `model_loaded=true` 및 인증 키 없는 작업 조회의 HTTP 401로 확인한다. 11월 27일 H100 본시험의 `READY_SEC`는 208초였다. 볼륨을 미리 채운 시간과 이미지 생성 기능 시험은 이 수치 밖이다.

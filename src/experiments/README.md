# src/experiments — 고도화 실험

운영 API(`src/inference`)에 넣기 전에 프롬프트·전처리·후처리를 비교·검증하는 스크립트를 둔다.

## 규칙

- 운영 코드(`src/config`, `src/inference`, `src/utils`)는 이 폴더를 임포트하지 않는다. 방향은 항상
  실험 → 운영 코드다. 실험에서 확정된 로직만 `src/inference`(또는 `src/utils`)로 옮긴다.
- 폐쇄망 번들(`deploy/offline/make_bundle.sh`)과 pytest 대상에 들어가지 않는다.
- 결과물은 루트의 `outputs/<실험 이름>/` 아래에만 남긴다(git 제외). 얼굴 사진이 들어가므로 저장소에 올리지 않는다.
- 운영 설정을 바꾸지 않고 `JOSEON_*` 환경변수나 스크립트 인자로 조건을 바꾼다.

## 실행

프로젝트 루트에서 모듈로 실행한다. 실제 모델을 쓰는 스크립트는 GPU를 지정한다.

```bash
cd /home/kevin/culture/synthetic
CUDA_VISIBLE_DEVICES=1 .venv/bin/python -m src.experiments.prompt_harness run --shard 0/2
.venv/bin/python -m src.experiments.prompt_harness report
```

## 스크립트

| 파일 | 내용 | 결과 위치 |
|---|---|---|
| `prompt_harness.py` | 프롬프트 변형 × 얼굴 × 프리셋 × 시드를 돌려 지표와 비교 시트를 남긴다 | `outputs/prompt_v3` (`--out`으로 변경) |
| `face_crop_probe.py` | 얼굴 크롭 스케일(`JOSEON_FACE_CROP_SCALE`) 실측 | `outputs/facecrop_scale` |
| `accessories_probe.py` | 액세서리가 있는 입력을 운영 경로 그대로 생성해 비교 시트 생성 | `--out`으로 지정 |
| `condition_probe.py` | 자산은 그대로 두고 시드와 의상 구절 변형(`--wear`)만 바꿔 같은 얼굴·프리셋을 비교 | `outputs/headwear_seed` (`--out`으로 변경) |
| `batch_probe.py` | 배치 생성(`pipeline.compose_scene_batch`)의 시간(구간별)·VRAM·단건 결과와의 픽셀 차이 측정. `--tag`로 조건별 폴더를 나누고, 조건은 `JOSEON_CPU_OFFLOAD`·`JOSEON_QUANT`로 바꾼다 | `outputs/batch_probe/<tag>` |
| `api_probe.py` | 떠 있는 서버(8077)에 실제 요청을 넣어 건당 생성 시간, 취소 뒤 다음 작업이 시작되기까지의 시간, 동시 접수 처리를 잰다. 서버 구성을 바꿔 재시작한 뒤 `--tag`만 바꿔 다시 돌려 비교한다 | `outputs/api_probe/<tag>` |
| `remote/` | VRAM이 큰 외부 GPU 서버용 측정 꾸러미(`make_kit.sh`로 묶고, 외부 서버에서 `setup.sh` 뒤 실행). `run.sh`는 `batch_probe.py`로 상주·배치를, `run_multi.sh`는 GPU마다 API 서버를 하나씩 띄워 `api_probe.py --bases`로 요청을 나눠 처리할 때의 처리량을 잰다. 순서는 `remote/README.md` | `outputs/remote_probe` |
| `face_detect_probe.py` | 얼굴 검출기 비교: Haar와 YuNet(MIT)을 흐림·어두움·기울임 변형에 돌려 검출·입력 검사 통과 여부를 표로 남긴다. GPU 불필요 | `outputs/face_detect_probe` |
| `face_swap.py` | 원본 얼굴을 생성 결과에 직접 합성(mediapipe + seamlessClone). 현재 운영 경로에서는 쓰지 않는다 | `--out`으로 지정 |

새 실험은 이 폴더에 `<주제>_probe.py`(또는 주제별 하위 폴더)로 추가하고 위 표에 한 줄을 적는다.

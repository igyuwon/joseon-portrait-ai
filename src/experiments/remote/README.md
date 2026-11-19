# 외부 GPU 서버 측정 꾸러미

13번 서버(RTX 3090 Ti 24GB)에서는 운영 모델(Q6_K) 한 건 생성에 VRAM 20GB를 써서 배치 2부터 메모리
부족이 나고, 모델을 GPU에 계속 올려 둘 수도 없다. VRAM이 큰 GPU(L40S 48GB 등)에서 아래를 잰다.

1. 모델을 GPU에 계속 올려 둘 때(`JOSEON_CPU_OFFLOAD=0`)의 건당 시간과 VRAM — 13번 서버에서 시험하지 못한 경로
2. 운영 모델로 배치 1·2·4의 건당 시간과 VRAM (프리셋이 섞인 경우와 같은 프리셋만 묶은 경우)
3. GPU가 여러 장일 때 GPU마다 API 서버를 하나씩 띄워 요청을 나눠 처리하면 처리량이 GPU 수만큼 느는지,
   그리고 모델을 한 장에 상주시킨 서버의 건당 생성 시간·취소 뒤 지연 (`run_multi.sh`)

1·2는 `run.sh`(서버를 띄우지 않고 생성 함수를 직접 부른다), 3은 `run_multi.sh`(실제 API 서버에 요청을
넣는다)로 잰다. 둘은 따로 돌린다 — 같은 GPU를 쓰므로 동시에 돌리면 안 된다.

13번 서버에서 작은 모델(Q3_K_M)로 먼저 잰 결과는 저장소 README의 배치 절에 있다. 요약하면 묶어도
스텝 계산량이 건수만큼 늘어 건당 시간이 거의 줄지 않는다.

## 순서

**① 13번 서버에서 꾸러미 만들기**

```bash
cd /home/kevin/culture/synthetic
bash src/experiments/remote/make_kit.sh                 # 얼굴 사진 4장 모두
FACES="kevin" bash src/experiments/remote/make_kit.sh   # 반출할 사진만 고를 때
```

`outputs/remote_probe/`에 두 파일이 생긴다. 얼굴 사진은 개인정보라 따로 묶었다.
측정에는 정면 얼굴 사진이 한 장만 있어도 된다(없는 얼굴은 있는 사진으로 돌려 쓴다).

**② Mac에서 옮기기** (13번 서버는 tailscale에 없으므로 Mac을 거친다)

```bash
scp <13번서버>:/home/kevin/culture/synthetic/outputs/remote_probe/joseon_probe_*.tar.gz ~/Downloads/
scp ~/Downloads/joseon_probe_*.tar.gz <외부서버>:~/
```

**③ 외부 서버에서 설치·측정**

```bash
cd ~ && tar xzf joseon_probe_kit.tar.gz && tar xzf joseon_probe_faces.tar.gz && cd joseon_probe
bash setup.sh                           # 패키지 설치 + 모델 약 34GB 내려받기
nohup bash run.sh > run.out 2>&1 &      # 조건 3개 × 10~15분
tail -f run.out
```

- GPU가 여러 장이면 `GPU=1 nohup bash run.sh ...`처럼 번호를 준다. 다른 작업이 없는 GPU를 쓴다.
- 배치 8까지 보려면 `FULL=1`(8건, 조건당 약 30분).

GPU 여러 장에 나눠 처리하는 측정(3번)은 `run.sh`가 끝난 뒤(또는 대신) 돌린다:

```bash
nohup bash run_multi.sh > run_multi.out 2>&1 &   # GPU 4장 기준 약 30~40분(모델 적재 포함)
tail -f run_multi.out
```

- 여유 VRAM이 40GB 이상인 GPU를 전부 골라 GPU마다 서버를 하나씩 띄운다(127.0.0.1:8101~, 외부에서 접속 불가).
  일부만 쓰려면 `GPUS="0 1" nohup bash run_multi.sh ...`.
- 서버 1대 → 2대 → 4대 … → 전체 순으로 서버 1대당 4건(`JOBS=4`)씩 동시에 넣어 전부 끝나는 시간을 잰다.
  서버 1대로는 한 건씩 생성 6건과 생성 중 취소 5회도 잰다.
- GPU가 한 장뿐이면 서버 1대 측정만 한다(나눠 처리하는 비교는 없다).
- 모델이 한 장에 안 올라가 실패하면(`CUDA out of memory`) `OFFLOAD=1`을 붙여 다시 돌린다.
- 설치만 확인하려면 `STUB=1 GPUS="0 0" bash run_multi.sh`(모델 없이 더미 생성기, 1~2분).
- 끝나거나 중간에 실패하면 띄운 서버를 스스로 내린다. 도중에 멈추려면 `kill <run_multi.sh의 PID>`.
- 외부 서버가 인터넷이 안 되면 `setup.sh`가 실패한다. 그 경우 13번 서버의 `.venv`와
  `~/.cache/huggingface/hub`의 세 모델 폴더를 옮겨야 한다(약 40GB).

**④ 결과 가져오기와 정리**

```bash
# Mac에서
scp '<외부서버>:~/joseon_probe/results_*.tar.gz' ~/Downloads/     # results_multi_*.tar.gz 도 함께 온다
scp ~/Downloads/results_*.tar.gz <13번서버>:/home/kevin/culture/synthetic/outputs/remote_probe/
```

`results_*.tar.gz`에는 숫자(`metrics.jsonl`, `results.json`, `summary.md`)와 로그만 들어 있다. `run.sh`의
생성 이미지는 외부 서버의 `outputs/batch_probe/`에 남으니, 측정이 끝나면 폴더째 지운다. `run_multi.sh`는
생성 이미지를 디스크에 저장하지 않는다.

```bash
rm -rf ~/joseon_probe ~/joseon_probe_*.tar.gz      # 코드·얼굴 사진·생성 이미지
rm -rf ~/.cache/huggingface/hub/models--Qwen--Qwen-Image-Edit-2509 \
       ~/.cache/huggingface/hub/models--unsloth--Qwen-Image-Edit-2509-GGUF \
       ~/.cache/huggingface/hub/models--lightx2v--Qwen-Image-Lightning   # 모델(다시 쓸 거면 둔다)
```

## 결과 읽는 법

`summary.md`의 "건당(초)"와 "단건 대비"가 핵심이다. 배치 4의 단건 대비가 1.0배 근처면 배치로 얻는
것이 없고, 값이 클수록 같은 시간에 더 많이 처리한다. "단건과 픽셀 차이"는 같은 요청을 한 건씩 만든
결과와의 평균 차이(0~255)로, 작을수록 배치 결과가 단건 결과와 같다.

`run_multi.sh`의 `*_multi_summary.md`는 서버 수별 "처리량(건/분)"과 "1대 대비"를 보여 준다. 서버 2대의
1대 대비가 2.0배 근처면 GPU 수만큼 처리량이 느는 것이고, "건당 생성 평균"이 서버 수와 함께 늘면 GPU들이
함께 돌 때 서로 느려지는 것이다(CPU·전력 등). 서버 1대의 건당 생성 시간과 취소 뒤 다음 작업이 시작되기까지의
시간은 `*_multi_n1/summary.md`에 있다. 13번 서버 8077의 같은 표(저장소 README)와 그대로 비교할 수 있다.

측정한 초는 그 GPU의 값이다. 서비스 서버(H200)는 GPU가 달라 초 단위 시간은 그대로 옮겨지지 않고,
VRAM 수치와 "단건 대비 몇 배"만 참고한다.

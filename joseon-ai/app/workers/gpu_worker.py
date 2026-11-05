"""GPU worker.

가이드 §5: "무거운 GPU 추론을 FastAPI 이벤트 루프에서 직접 실행하지 않는 편이 좋다."
그래서 별도 스레드에서 돈다. 여러 머신으로 확장할 때는 이 루프를 독립 프로세스로
떼어내고 JobStore를 Redis 구현으로 바꾸면 된다.

생성 시간 초과(§4.2 GENERATION_TIMEOUT)는 추론 스레드를 강제로 죽일 수 없으므로
별도 실행 스레드에 맡기고 결과를 기다리는 방식으로 감시한다. 시간이 지나면 작업을
GENERATION_TIMEOUT으로 종료하고, 뒤늦게 끝난 결과는 버린다.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from ..config import Settings
from ..queue import JobStore
from ..schemas import JobStatus, ReasonCode
from ..services import output_quality
from ..services.generator import Generator, GenerationError, encode_png
from ..services.preset_registry import resolve

logger = logging.getLogger(__name__)


class GpuWorker:
    def __init__(self, store: JobStore, generator: Generator,
                 settings: Settings) -> None:
        self._store = store
        self._generator = generator
        self._settings = settings
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        # 모델 적재 완료 신호. 적재 실패 시 load_error에 사유를 남긴다.
        self.ready = threading.Event()
        self.load_error: str | None = None
        # 추론 자체를 담는 풀. 타임아웃 감시를 위해 분리한다.
        self._inference = ThreadPoolExecutor(
            max_workers=settings.queue.worker_concurrency,
            thread_name_prefix="joseon-infer")

    # ------------------------------------------------------------------ 수명주기

    def start(self) -> None:
        # 모델 적재는 별도 스레드에서 한다. FastAPI 기동(lifespan)을 막지 않아야 /health가
        # 바로 "loading"을 돌려줄 수 있다.
        warm = threading.Thread(target=self._warm_up, name="joseon-warmup", daemon=True)
        warm.start()
        self._threads.append(warm)
        maintenance = threading.Thread(target=self._maintain, name="joseon-maintenance",
                                       daemon=True)
        maintenance.start()
        self._threads.append(maintenance)
        for i in range(self._settings.queue.worker_concurrency):
            thread = threading.Thread(target=self._loop, name=f"joseon-worker-{i}",
                                      daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=timeout)
        self._threads.clear()
        self._inference.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------ 루프

    def _warm_up(self) -> None:
        try:
            self._generator.warm_up()
        except Exception as exc:                    # pragma: no cover - 모델·네트워크 환경 의존
            # 적재 실패는 서버를 죽이지 않고 /health에 "error"로 드러낸다. 이미지 내용과
            # 무관한 사유만 남긴다(§8-3).
            self.load_error = f"{type(exc).__name__}: {exc}"
            logger.exception("모델 적재 실패")
            return
        self.ready.set()
        logger.info("모델 적재 완료. 요청 접수 가능.")

    def _maintain(self) -> None:
        # 추론이 오래 걸리는 동안에도 대기 시간 초과와 결과 폐기를 처리한다.
        while not self._stop.is_set():
            self._store.expire_queued(self._settings.queue.queue_timeout_sec)
            self._store.expire_results()
            self._stop.wait(0.5)

    def _loop(self) -> None:
        # 적재가 끝날 때까지 작업을 꺼내지 않는다. 그 사이 들어온 작업은 큐에서 기다리며
        # 대기 시간 초과 규칙을 그대로 따른다(접수 자체는 라우트가 503으로 막는다).
        while not self._stop.is_set() and not self.ready.wait(0.5):
            if self.load_error is not None:
                return
        while not self._stop.is_set():
            self._store.expire_queued(self._settings.queue.queue_timeout_sec)
            job = self._store.acquire(timeout=0.5)
            if job is None:
                continue
            try:
                self._process(job.job_id)
            except Exception:                       # pragma: no cover
                # 어떤 예외도 worker를 죽이면 안 된다. 이미지 내용은 로그에 남기지
                # 않고 job_id와 사유만 남긴다(§8-3).
                logger.exception("작업 처리 중 예외: job_id=%s", job.job_id)
                self._store.finish(job.job_id, status=JobStatus.GENERATION_FAILED,
                                   reason_code=ReasonCode.GENERATION_ERROR)

    def _process(self, job_id: str) -> None:
        job = self._store.get(job_id)

        # 꺼낸 직후 취소됐을 수 있다.
        if self._store.is_cancelled(job_id):
            self._store.finish(job_id, status=JobStatus.CANCELLED,
                               reason_code=ReasonCode.CANCELLED)
            return

        face = job.face_image
        face_box = job.face_box
        if face is None or face_box is None:        # pragma: no cover
            self._store.finish(job_id, status=JobStatus.GENERATION_FAILED,
                               reason_code=ReasonCode.GENERATION_ERROR)
            return

        preset = resolve(job.background_id, job.costume_id, job.style_id)

        # face_box를 함께 넘긴다. generator가 얼굴 중심 크롭에 쓰며, 입력
        # 검사에서 이미 구한 값이라 검출을 다시 하지 않는다.
        future = self._inference.submit(self._generator.generate, face, preset,
                                        face_box)
        try:
            output = future.result(
                timeout=self._settings.queue.generation_timeout_sec)
        except FutureTimeout:
            # 추론 스레드는 계속 돌 수 있지만 결과는 쓰지 않는다.
            future.cancel()
            self._store.finish(job_id, status=JobStatus.GENERATION_TIMEOUT,
                               reason_code=ReasonCode.GENERATION_TIMEOUT)
            return
        except GenerationError:
            self._store.finish(job_id, status=JobStatus.GENERATION_FAILED,
                               reason_code=ReasonCode.GENERATION_ERROR)
            return

        # 생성이 끝난 지금이 §4.3의 "안전한 지점"이다. 취소됐으면 결과를 버린다.
        if self._store.is_cancelled(job_id):
            self._store.finish(job_id, status=JobStatus.CANCELLED,
                               reason_code=ReasonCode.CANCELLED)
            return

        report = output_quality.evaluate(
            source=face, source_box=face_box, result=output.image,
            config=self._settings.output_quality)

        if not report.passed:
            logger.info("출력 거절 job=%s reason=%s metrics=%s", job_id, report.reason_code,
                        " ".join(f"{k}={v:.3g}" for k, v in (report.metrics or {}).items()))
            # 기본은 이미지를 보관·반환하지 않는다(§4.1 안전 기본안).
            keep = (self._settings.output_quality.return_rejected_image
                    and report.safety_passed)
            self._store.finish(
                job_id, status=JobStatus.OUTPUT_REJECTED,
                reason_code=report.reason_code,
                result_bytes=encode_png(output.image) if keep else None,
                output_quality=report)
            return

        self._store.finish(job_id, status=JobStatus.SUCCEEDED,
                           result_bytes=encode_png(output.image),
                           output_quality=report)

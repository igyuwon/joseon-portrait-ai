"""GPU worker.

가이드 §5: "무거운 GPU 추론을 FastAPI 이벤트 루프에서 직접 실행하지 않는 편이 좋다."
그래서 별도 스레드에서 돈다. 여러 머신으로 확장할 때는 이 루프를 독립 프로세스로
떼어내고 JobStore를 Redis 구현으로 바꾸면 된다.

생성 시간 초과(§4.2 GENERATION_TIMEOUT)는 추론 스레드를 강제로 죽일 수 없으므로
별도 실행 스레드에 맡기고 결과를 기다리는 방식으로 감시한다. 시간이 지나면 작업을
GENERATION_TIMEOUT으로 종료하고, 뒤늦게 끝난 결과는 버린다.

배치 처리(2026-11-16): 대기 중인 작업을 최대 JOSEON_BATCH_SIZE개까지 한꺼번에 꺼내 모델 한 번
호출로 생성한다. 기다리는 사람이 없으면 한 건짜리 배치로 바로 시작하므로 지연이 늘지 않는다.

취소(2026-11-16): DELETE가 오면 JobStore가 즉시 CANCELLED로 확정한다. 여기서는 생성 중에
should_stop()으로 그 사실을 확인해 스텝 사이에서 멈춘다. 배치는 묶인 작업이 전부 취소됐을 때만
멈추고, 일부만 취소되면 나머지를 위해 끝까지 돈 뒤 취소된 건의 결과를 버린다.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from ..config.settings import Settings
from .queue import JobStore
from .schemas import JobStatus, ReasonCode
from . import output_quality
from .generator import (Generator, GenerationCancelled, GenerationError, GenerationInput,
                        encode_png)
from .preset_registry import resolve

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
            # 적재 실패는 서버를 죽이지 않고 /health에 "error"로 드러낸다. 로그는 남기지 않으므로
            # 사유는 /health의 detail로만 확인한다.
            self.load_error = f"{type(exc).__name__}: {exc}"
            return
        self.ready.set()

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
            jobs = self._store.acquire_batch(
                max(1, self._settings.queue.batch_size), timeout=0.5,
                wait_sec=self._settings.queue.batch_wait_sec)
            if not jobs:
                continue
            job_ids = [job.job_id for job in jobs]
            try:
                self._process(job_ids)
            except Exception:                       # pragma: no cover
                # 어떤 예외도 worker를 죽이면 안 된다. 로그는 남기지 않고 작업 상태로만 알린다.
                # (이미 끝난 작업은 finish가 건드리지 않는다.)
                for job_id in job_ids:
                    self._store.finish(job_id, status=JobStatus.GENERATION_FAILED,
                                       reason_code=ReasonCode.GENERATION_ERROR)

    def _process(self, job_ids: list[str]) -> None:
        # 꺼낸 직후 취소된 작업은 뺀다(취소 시점에 이미 CANCELLED로 확정돼 있다).
        active: list[tuple[str, GenerationInput]] = []
        for job_id in job_ids:
            job = self._store.get(job_id)
            if self._store.is_cancelled(job_id):
                continue
            face, face_box = job.face_image, job.face_box
            if face is None or face_box is None:        # pragma: no cover
                self._store.finish(job_id, status=JobStatus.GENERATION_FAILED,
                                   reason_code=ReasonCode.GENERATION_ERROR)
                continue
            # face_box를 함께 넘긴다. generator가 얼굴 중심 크롭에 쓰며, 입력
            # 검사에서 이미 구한 값이라 검출을 다시 하지 않는다.
            active.append((job_id, GenerationInput(
                face, resolve(job.background_id, job.costume_id, job.style_id), face_box)))
        if not active:
            return
        active_ids = [job_id for job_id, _ in active]

        timed_out = threading.Event()

        def should_stop() -> bool:
            # 생성 스레드가 스텝 사이마다 부른다. 시간 초과·종료, 또는 묶인 작업이 전부 취소됐을 때 멈춘다.
            return (timed_out.is_set() or self._stop.is_set()
                    or all(self._store.is_cancelled(job_id) for job_id in active_ids))

        future = self._inference.submit(self._generator.generate_batch,
                                        [item for _, item in active], should_stop)
        try:
            results = future.result(
                timeout=self._settings.queue.generation_timeout_sec)
        except FutureTimeout:
            # 생성 스레드는 다음 스텝 경계에서 멈춘다. 결과는 쓰지 않는다.
            timed_out.set()
            future.cancel()
            for job_id in active_ids:
                self._store.finish(job_id, status=JobStatus.GENERATION_TIMEOUT,
                                   reason_code=ReasonCode.GENERATION_TIMEOUT)
            return
        except GenerationCancelled:
            # 전부 취소됐거나 서버가 종료 중이다. 취소된 작업은 이미 CANCELLED라 finish가 건너뛴다.
            for job_id in active_ids:
                self._store.finish(job_id, status=JobStatus.CANCELLED,
                                   reason_code=ReasonCode.CANCELLED)
            return

        for (job_id, item), result in zip(active, results):
            if isinstance(result, Exception):
                self._store.finish(job_id, status=JobStatus.GENERATION_FAILED,
                                   reason_code=ReasonCode.GENERATION_ERROR)
                continue
            # 생성 도중 취소된 작업은 결과를 버린다(검사도 하지 않는다).
            if self._store.is_cancelled(job_id):
                continue

            report = output_quality.evaluate(
                source=item.face, source_box=item.face_box, result=result.image,
                config=self._settings.output_quality)

            if not report.passed:
                # 기본은 이미지를 보관·반환하지 않는다(§4.1 안전 기본안).
                keep = (self._settings.output_quality.return_rejected_image
                        and report.safety_passed)
                self._store.finish(
                    job_id, status=JobStatus.OUTPUT_REJECTED,
                    reason_code=report.reason_code,
                    result_bytes=encode_png(result.image) if keep else None,
                    output_quality=report)
                continue

            self._store.finish(job_id, status=JobStatus.SUCCEEDED,
                               result_bytes=encode_png(result.image),
                               output_quality=report)

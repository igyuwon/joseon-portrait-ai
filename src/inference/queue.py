"""작업 상태와 대기열.

가이드 §4.2 상태 전이와 §4.3 취소·폐기 규칙을 구현한다. 지금은 단일 프로세스
인메모리 구현이다. 여러 worker로 확장할 때 Redis로 교체하되 이 모듈의 인터페이스는
유지하는 것을 전제로 설계했다.

§4.3에서 까다로운 지점들을 어떻게 처리했는지:

  - "DELETE는 취소 요청이지 즉시 중단 보장이 아니다"
    → 2026-11-16부터 대기 중이든 실행 중이든 DELETE 즉시 CANCELLED로 확정한다(확인 대기 없음).
      실행 중이던 생성은 worker가 스텝 사이에서 멈춘다(GpuWorker._process의 should_stop).
      CANCEL_REQUESTED 상태는 더 이상 만들지 않는다(값은 API 호환을 위해 남겨 둔다).

  - "취소 상태의 결과는 GET에서 절대 반환하지 않음"
    → 결과 저장 시점에 취소 여부를 확인하고, 취소됐으면 바이트를 저장하지 않는다.
      조회 경로에도 방어를 한 번 더 둔다.

  - "SUCCEEDED와 취소가 경합하면"
    → 상태 전이를 단일 Lock 안에서만 수행한다. 취소가 먼저 들어오면 이후 완료는
      무시된다(finish는 이미 끝난 작업을 건드리지 않는다). 완료가 먼저면 취소는 거부된다(409).

  - "결과를 한 번 반환한 뒤의 TTL, 재조회 허용 여부"
    → discard_after_fetch(기본 True)면 첫 조회 후 바이트를 즉시 폐기한다. 그와 별개로
      result_ttl_sec이 지나면 폐기한다.

  - "RAM에 원본 이미지가 남지 않도록"
    → 입력 얼굴 이미지는 Job에 들고 있다가 작업이 끝나면 _release()에서 떨군다.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field, replace

from PIL import Image

from .schemas import JobStatus, OutputQualityReport, QualityReport, ReasonCode


class QueueFullError(RuntimeError):
    """대기열 상한 초과. 429로 매핑한다."""


class JobNotFoundError(LookupError):
    pass


class JobNotCancellableError(RuntimeError):
    """이미 끝난 작업에 취소 요청. 409로 매핑한다."""


@dataclass
class Job:
    job_id: str
    background_id: str
    costume_id: str
    style_id: str
    status: JobStatus = JobStatus.QUEUED
    reason_code: ReasonCode | None = None
    input_quality: QualityReport | None = None
    output_quality: OutputQualityReport | None = None

    enqueued_at: float = field(default_factory=time.monotonic)
    started_at: float | None = None
    finished_at: float | None = None

    # 처리 중에만 들고 있는 것들. 끝나면 _release()에서 버린다.
    face_image: Image.Image | None = None
    face_box: tuple[int, int, int, int] | None = None
    result_bytes: bytes | None = None
    result_mime: str = "image/png"
    # 취소 결과를 노출하지 않기 위한 플래그. 상태와 별개로 한 번 더 막는다.
    result_withheld: bool = False

    def _release(self) -> None:
        """개인정보에 해당하는 버퍼를 떨군다(§8-5)."""
        self.face_image = None
        self.face_box = None


class JobStore:
    """작업 저장소 겸 대기열."""

    def __init__(self, max_queue_size: int, result_ttl_sec: float,
                 discard_after_fetch: bool) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._pending: list[str] = []
        self._max_queue_size = max_queue_size
        self._result_ttl_sec = result_ttl_sec
        self._discard_after_fetch = discard_after_fetch
        self._work_available = threading.Condition(self._lock)

    # ------------------------------------------------------------------ 접수

    def enqueue(self, *, background_id: str, costume_id: str, style_id: str,
                face_image: Image.Image, face_box: tuple[int, int, int, int],
                input_quality: QualityReport) -> Job:
        with self._lock:
            if len(self._pending) >= self._max_queue_size:
                raise QueueFullError
            job = Job(job_id=f"job_{uuid.uuid4().hex[:12]}",
                      background_id=background_id, costume_id=costume_id, style_id=style_id,
                      face_image=face_image, face_box=face_box,
                      input_quality=input_quality)
            self._jobs[job.job_id] = job
            self._pending.append(job.job_id)
            self._work_available.notify()
            return job

    def record_rejected_input(self, *, background_id: str, costume_id: str,
                              style_id: str, input_quality: QualityReport) -> Job:
        """입력 미달 작업. 큐에 넣지 않으므로 GPU를 전혀 쓰지 않는다(§3.1)."""
        with self._lock:
            job = Job(job_id=f"job_{uuid.uuid4().hex[:12]}",
                      background_id=background_id, costume_id=costume_id, style_id=style_id,
                      status=JobStatus.INPUT_REJECTED,
                      reason_code=input_quality.reason_code,
                      input_quality=input_quality,
                      finished_at=time.monotonic())
            self._jobs[job.job_id] = job
            return job

    # ------------------------------------------------------------------ worker

    def acquire(self, timeout: float = 0.5) -> Job | None:
        """실행할 작업을 하나 꺼낸다. 없으면 timeout 뒤 None."""
        jobs = self.acquire_batch(1, timeout=timeout)
        return jobs[0] if jobs else None

    def acquire_batch(self, max_jobs: int, timeout: float = 0.5,
                      wait_sec: float = 0.0) -> list[Job]:
        """실행할 작업을 들어온 순서대로 최대 max_jobs개 꺼낸다(배치 처리용).

        첫 작업이 올 때까지 timeout만큼 기다린다. 첫 작업을 얻으면 그 순간 대기 중인 것까지
        함께 꺼내고, wait_sec > 0이면 배치가 찰 때까지 그만큼 더 기다린다.
        """
        deadline = time.monotonic() + timeout
        with self._work_available:
            while not self._pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._work_available.wait(remaining)

            jobs = self._take_pending(max_jobs)
            fill_deadline = time.monotonic() + wait_sec
            while jobs and len(jobs) < max_jobs:
                remaining = fill_deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._work_available.wait(remaining)
                jobs += self._take_pending(max_jobs - len(jobs))
            return jobs

    def _take_pending(self, count: int) -> list[Job]:
        """lock을 잡은 상태에서 호출한다."""
        jobs: list[Job] = []
        while self._pending and len(jobs) < count:
            job = self._jobs[self._pending.pop(0)]
            # 꺼내는 시점에 취소됐을 수 있다.
            if job.status is not JobStatus.QUEUED:
                continue
            job.status = JobStatus.RUNNING
            job.started_at = time.monotonic()
            jobs.append(job)
        return jobs

    def expire_queued(self, queue_timeout_sec: float) -> list[str]:
        """대기 시간이 초과된 작업을 QUEUE_TIMEOUT으로 바꾼다."""
        now = time.monotonic()
        expired: list[str] = []
        with self._lock:
            still_pending: list[str] = []
            for job_id in self._pending:
                job = self._jobs[job_id]
                if now - job.enqueued_at > queue_timeout_sec:
                    job.status = JobStatus.QUEUE_TIMEOUT
                    job.reason_code = ReasonCode.QUEUE_TIMEOUT
                    job.finished_at = now
                    job._release()
                    expired.append(job_id)
                else:
                    still_pending.append(job_id)
            self._pending = still_pending
        return expired

    def finish(self, job_id: str, *, status: JobStatus,
               reason_code: ReasonCode | None = None,
               result_bytes: bytes | None = None,
               output_quality: OutputQualityReport | None = None) -> None:
        """작업 종료. 이미 끝난 작업(취소 포함)은 건드리지 않는다 — 결과도 저장하지 않는다."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status.is_terminal:
                return
            job.finished_at = time.monotonic()
            job.output_quality = output_quality

            if job.status is JobStatus.CANCEL_REQUESTED:
                # §4.3: 완료 즉시 결과 폐기. 바이트를 아예 저장하지 않는다.
                job.status = JobStatus.CANCELLED
                job.reason_code = ReasonCode.CANCELLED
                job.result_bytes = None
                job.result_withheld = True
                job._release()
                return

            job.status = status
            job.reason_code = reason_code
            # 결과 미달 이미지는 기본적으로 보관하지 않는다(§4.1 안전 기본안).
            job.result_bytes = result_bytes
            job._release()

    # ------------------------------------------------------------------ 조회

    def get(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise JobNotFoundError(job_id)
            self._maybe_expire_result(job)
            return job

    def take_result(self, job_id: str) -> bytes | None:
        """결과 바이트를 꺼낸다. 취소된 작업은 절대 돌려주지 않는다."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise JobNotFoundError(job_id)
            if job.result_withheld or job.status in (
                    JobStatus.CANCELLED, JobStatus.CANCEL_REQUESTED):
                return None
            self._maybe_expire_result(job)
            data = job.result_bytes
            if data is not None and self._discard_after_fetch:
                job.result_bytes = None    # 일회성 조회(§9 결과 보유)
            return data

    def read_result(self, job_id: str, *, include_rejected: bool = False) -> Job:
        """상태와 일회성 결과를 같은 lock에서 읽어 일관된 응답을 만든다."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise JobNotFoundError(job_id)
            self._maybe_expire_result(job)
            allowed = not job.result_withheld and (
                job.status is JobStatus.SUCCEEDED or (
                    job.status is JobStatus.OUTPUT_REJECTED and include_rejected
                    and job.output_quality is not None
                    and job.output_quality.safety_passed))
            snapshot = replace(job, result_bytes=job.result_bytes if allowed else None,
                               face_image=None, face_box=None)
            if allowed and self._discard_after_fetch:
                job.result_bytes = None
            return snapshot

    def _maybe_expire_result(self, job: Job) -> None:
        if job.result_bytes is None or job.finished_at is None:
            return
        if time.monotonic() - job.finished_at > self._result_ttl_sec:
            job.result_bytes = None

    def expire_results(self) -> None:
        """조회되지 않은 결과도 TTL이 지나면 주기적으로 폐기한다."""
        with self._lock:
            for job in self._jobs.values():
                self._maybe_expire_result(job)

    # ------------------------------------------------------------------ 취소

    def cancel(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise JobNotFoundError(job_id)

            if job.status is JobStatus.QUEUED:
                # 아직 시작 전이면 큐에서 빼고 즉시 종료(§4.3).
                if job_id in self._pending:
                    self._pending.remove(job_id)
                job.status = JobStatus.CANCELLED
                job.reason_code = ReasonCode.CANCELLED
                job.result_withheld = True
                job.finished_at = time.monotonic()
                job._release()
                return job

            if job.status is JobStatus.RUNNING:
                # 실행 중이어도 확인을 기다리지 않고 즉시 취소로 확정한다. 돌고 있는 생성은
                # worker가 is_cancelled()를 보고 스텝 사이에서 멈추며, 뒤늦게 결과가 나와도
                # finish()가 무시한다.
                job.status = JobStatus.CANCELLED
                job.reason_code = ReasonCode.CANCELLED
                job.result_withheld = True
                job.finished_at = time.monotonic()
                job._release()
                return job

            if job.status in (JobStatus.CANCEL_REQUESTED, JobStatus.CANCELLED):
                return job

            raise JobNotCancellableError(job.status.value)

    def is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            return job is not None and job.status in (
                JobStatus.CANCEL_REQUESTED, JobStatus.CANCELLED)

    # ------------------------------------------------------------------ 지표

    def counts(self) -> tuple[int, int]:
        with self._lock:
            queued = len(self._pending)
            running = sum(1 for j in self._jobs.values()
                          if j.status in (JobStatus.RUNNING, JobStatus.CANCEL_REQUESTED))
            return queued, running

    def purge_finished(self, older_than_sec: float) -> int:
        """오래된 종료 작업을 저장소에서 제거한다. 메모리 증가 방지."""
        now = time.monotonic()
        removed = 0
        with self._lock:
            for job_id, job in list(self._jobs.items()):
                if (job.status.is_terminal and job.finished_at is not None
                        and now - job.finished_at > older_than_sec):
                    del self._jobs[job_id]
                    removed += 1
        return removed

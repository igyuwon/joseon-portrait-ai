"""취소와 폐기 (가이드 §4.3)."""
from __future__ import annotations

from PIL import Image

from app.queue import JobNotCancellableError, JobStore
from app.schemas import JobStatus, QualityReport, ReasonCode


def _store(**kwargs) -> JobStore:
    defaults = dict(max_queue_size=8, result_ttl_sec=60.0,
                    discard_after_fetch=True)
    defaults.update(kwargs)
    return JobStore(**defaults)


def _enqueue(store: JobStore):
    return store.enqueue(background_id="PALACE_COURTYARD", costume_id="NAVY_ROBE_GAT",
                         style_id="PHOTOREAL_V1",
                         face_image=Image.new("RGB", (64, 64)),
                         face_box=(0, 0, 32, 32),
                         input_quality=QualityReport(passed=True))


def test_cancel_before_start_removes_from_queue():
    store = _store()
    job = _enqueue(store)

    cancelled = store.cancel(job.job_id)
    assert cancelled.status is JobStatus.CANCELLED
    # 큐에서 빠졌으므로 worker가 집어가지 않는다.
    assert store.acquire(timeout=0.05) is None
    # 원본 얼굴 버퍼가 폐기됐다(§8-5).
    assert store.get(job.job_id).face_image is None


def test_cancel_while_running_defers_then_discards_result():
    store = _store()
    job = _enqueue(store)
    running = store.acquire(timeout=1.0)
    assert running is not None and running.status is JobStatus.RUNNING

    pending = store.cancel(job.job_id)
    assert pending.status is JobStatus.CANCEL_REQUESTED

    # 생성이 뒤늦게 끝나도 결과를 저장하지 않는다.
    store.finish(job.job_id, status=JobStatus.SUCCEEDED,
                 result_bytes=b"generated-image-bytes")

    final = store.get(job.job_id)
    assert final.status is JobStatus.CANCELLED
    assert final.reason_code is ReasonCode.CANCELLED
    assert final.result_bytes is None
    assert store.take_result(job.job_id) is None


def test_cancelled_result_never_returned_even_if_bytes_present():
    """방어 2중화 확인. 상태가 취소면 바이트가 남아 있어도 반환하지 않는다."""
    store = _store()
    job = _enqueue(store)
    store.acquire(timeout=1.0)
    store.cancel(job.job_id)

    # 내부 상태를 직접 오염시켜도 조회 경로가 막아야 한다.
    store.get(job.job_id).result_bytes = b"leaked"
    assert store.take_result(job.job_id) is None


def test_cancel_after_success_conflicts():
    store = _store()
    job = _enqueue(store)
    store.acquire(timeout=1.0)
    store.finish(job.job_id, status=JobStatus.SUCCEEDED, result_bytes=b"ok")

    try:
        store.cancel(job.job_id)
    except JobNotCancellableError:
        pass
    else:
        raise AssertionError("종료된 작업의 취소는 409여야 한다")


def test_queue_full():
    from app.queue import QueueFullError

    store = _store(max_queue_size=1)
    _enqueue(store)
    try:
        _enqueue(store)
    except QueueFullError:
        pass
    else:
        raise AssertionError("대기열 상한을 넘으면 거부해야 한다")


def test_queue_timeout_marks_job():
    store = _store()
    job = _enqueue(store)
    expired = store.expire_queued(queue_timeout_sec=-1.0)   # 즉시 만료
    assert job.job_id in expired

    timed_out = store.get(job.job_id)
    assert timed_out.status is JobStatus.QUEUE_TIMEOUT
    assert timed_out.reason_code is ReasonCode.QUEUE_TIMEOUT
    assert timed_out.face_image is None


def test_result_ttl_expires_bytes():
    store = _store(result_ttl_sec=-1.0)     # 저장 즉시 만료
    job = _enqueue(store)
    store.acquire(timeout=1.0)
    store.finish(job.job_id, status=JobStatus.SUCCEEDED, result_bytes=b"ok")
    assert store.take_result(job.job_id) is None


def test_cancel_endpoint(client, selfie_bytes):
    from conftest import make_request

    job_id = client.post("/api/v1/generations",
                         json=make_request(selfie_bytes,
                                           mime="image/jpeg")).json()["job_id"]
    response = client.delete(f"/api/v1/generations/{job_id}")
    assert response.status_code == 202
    assert response.json()["status"] in (JobStatus.CANCELLED.value,
                                         JobStatus.CANCEL_REQUESTED.value)

    body = client.get(f"/api/v1/generations/{job_id}").json()
    assert body["result"] is None       # 취소 결과는 절대 노출하지 않는다

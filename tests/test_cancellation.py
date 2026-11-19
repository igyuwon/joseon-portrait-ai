"""취소와 폐기 (가이드 §4.3)."""
from __future__ import annotations

from PIL import Image

from src.inference.queue import JobNotCancellableError, JobStore
from src.inference.schemas import JobStatus, QualityReport, ReasonCode


def _store(**kwargs) -> JobStore:
    defaults = dict(max_queue_size=8, result_ttl_sec=60.0,
                    discard_after_fetch=True)
    defaults.update(kwargs)
    return JobStore(**defaults)


def _enqueue(store: JobStore):
    return store.enqueue(background_id="CHORYE", costume_id="CHORYE_MALE",
                         style_id="REALISTIC",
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


def test_cancel_while_running_is_immediate_and_discards_result():
    """실행 중인 작업도 확인을 기다리지 않고 즉시 CANCELLED가 된다(2026-11-16)."""
    store = _store()
    job = _enqueue(store)
    running = store.acquire(timeout=1.0)
    assert running is not None and running.status is JobStatus.RUNNING

    cancelled = store.cancel(job.job_id)
    assert cancelled.status is JobStatus.CANCELLED
    assert cancelled.reason_code is ReasonCode.CANCELLED
    assert cancelled.face_image is None          # 원본 얼굴 버퍼도 바로 버린다
    assert store.is_cancelled(job.job_id)
    assert store.counts() == (0, 0)              # 실행 중으로도 세지 않는다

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
    from src.inference.queue import QueueFullError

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
    # 대기 중이든 생성 중이든 즉시 취소로 확정된다.
    assert response.json()["status"] == JobStatus.CANCELLED.value
    assert client.get(f"/api/v1/generations/{job_id}").json()["status"] == "CANCELLED"

    body = client.get(f"/api/v1/generations/{job_id}").json()
    assert body["result"] is None       # 취소 결과는 절대 노출하지 않는다


def test_finish_does_not_touch_finished_jobs():
    """끝난 작업에 뒤늦게 finish가 와도 상태·결과가 바뀌지 않는다(배치 예외 처리의 전제)."""
    store = _store()
    job = _enqueue(store)
    store.acquire(timeout=1.0)
    store.finish(job.job_id, status=JobStatus.SUCCEEDED, result_bytes=b"first")
    store.finish(job.job_id, status=JobStatus.GENERATION_FAILED,
                 reason_code=ReasonCode.GENERATION_ERROR)
    assert store.get(job.job_id).status is JobStatus.SUCCEEDED
    assert store.take_result(job.job_id) == b"first"


def test_acquire_batch_takes_waiting_jobs_in_order():
    store = _store()
    jobs = [_enqueue(store) for _ in range(5)]
    store.cancel(jobs[1].job_id)                 # 대기 중 취소된 것은 배치에 들어가지 않는다

    first = store.acquire_batch(3, timeout=0.05)
    assert [j.job_id for j in first] == [jobs[0].job_id, jobs[2].job_id, jobs[3].job_id]
    assert all(j.status is JobStatus.RUNNING for j in first)
    second = store.acquire_batch(3, timeout=0.05)
    assert [j.job_id for j in second] == [jobs[4].job_id]     # 남은 만큼만
    assert store.acquire_batch(3, timeout=0.05) == []


def test_acquire_batch_can_wait_to_fill():
    import threading

    store = _store()
    _enqueue(store)
    threading.Timer(0.1, lambda: _enqueue(store)).start()
    assert len(store.acquire_batch(2, timeout=0.05, wait_sec=0.0)) == 1
    _enqueue(store)
    assert len(store.acquire_batch(2, timeout=0.05, wait_sec=1.0)) == 2


def _run_worker(store, generator, settings):
    from src.inference.gpu_worker import GpuWorker

    worker = GpuWorker(store, generator, settings)
    worker.start()
    return worker


def _wait(predicate, seconds=5.0):
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_worker_stops_running_generation_on_cancel(monkeypatch):
    """취소하면 상태는 즉시 CANCELLED, 돌고 있던 생성은 곧 멈추고 worker는 다음 작업으로 간다."""
    import threading

    from src.config.settings import Settings
    from src.inference.generator import StubGenerator

    monkeypatch.setenv("JOSEON_OUTPUT_REQUIRE_FACE", "0")
    monkeypatch.setenv("JOSEON_MIN_IDENTITY", "0.0")
    monkeypatch.setenv("JOSEON_MIN_OUTPUT_SIDE", "256")
    started, stopped = threading.Event(), threading.Event()

    class SlowGenerator(StubGenerator):
        def generate(self, face, preset, face_box=None, should_stop=None):
            started.set()
            try:
                return super().generate(face, preset, face_box, should_stop)
            except Exception:
                stopped.set()
                raise

    store = _store()
    slow = _enqueue(store)
    worker = _run_worker(store, SlowGenerator(delay_sec=30.0), Settings())
    try:
        assert started.wait(5)
        assert store.cancel(slow.job_id).status is JobStatus.CANCELLED
        assert stopped.wait(2), "취소 후에도 생성이 계속 돌고 있다"
        assert store.get(slow.job_id).status is JobStatus.CANCELLED
        assert store.take_result(slow.job_id) is None
    finally:
        worker.stop()


def test_worker_processes_waiting_jobs_as_one_batch(monkeypatch):
    """대기 중인 작업을 JOSEON_BATCH_SIZE개까지 한 번의 generate_batch 호출로 처리한다."""
    from src.config.settings import Settings
    from src.inference.generator import StubGenerator

    monkeypatch.setenv("JOSEON_BATCH_SIZE", "3")
    monkeypatch.setenv("JOSEON_OUTPUT_REQUIRE_FACE", "0")
    monkeypatch.setenv("JOSEON_MIN_IDENTITY", "0.0")
    monkeypatch.setenv("JOSEON_MIN_OUTPUT_SIDE", "256")
    batches = []

    class RecordingGenerator(StubGenerator):
        def generate_batch(self, inputs, should_stop=None):
            batches.append(len(inputs))
            return super().generate_batch(inputs, should_stop)

    store = _store()
    jobs = [_enqueue(store) for _ in range(4)]
    store.cancel(jobs[2].job_id)
    worker = _run_worker(store, RecordingGenerator(), Settings())
    try:
        done = [jobs[0], jobs[1], jobs[3]]
        assert _wait(lambda: all(store.get(j.job_id).status.is_terminal for j in done))
        assert [store.get(j.job_id).status for j in done] == [JobStatus.SUCCEEDED] * 3
        assert store.get(jobs[2].job_id).status is JobStatus.CANCELLED
        assert batches == [3]                    # 취소된 것을 뺀 3건이 한 배치
    finally:
        worker.stop()


def test_partial_cancel_in_batch_keeps_others(monkeypatch):
    """배치 안에서 일부만 취소되면 나머지는 끝까지 생성되고, 취소된 건만 결과가 버려진다."""
    import threading

    from src.config.settings import Settings
    from src.inference.generator import StubGenerator

    monkeypatch.setenv("JOSEON_BATCH_SIZE", "2")
    monkeypatch.setenv("JOSEON_OUTPUT_REQUIRE_FACE", "0")
    monkeypatch.setenv("JOSEON_MIN_IDENTITY", "0.0")
    monkeypatch.setenv("JOSEON_MIN_OUTPUT_SIDE", "256")
    started, release = threading.Event(), threading.Event()

    class GatedGenerator(StubGenerator):
        def generate_batch(self, inputs, should_stop=None):
            started.set()
            assert release.wait(5)
            assert should_stop is not None and not should_stop()   # 전부 취소된 게 아니면 계속
            return super().generate_batch(inputs, should_stop)

    store = _store()
    keep, drop = _enqueue(store), _enqueue(store)
    worker = _run_worker(store, GatedGenerator(), Settings())
    try:
        assert started.wait(5)
        store.cancel(drop.job_id)
        release.set()
        assert _wait(lambda: store.get(keep.job_id).status.is_terminal)
        assert store.get(keep.job_id).status is JobStatus.SUCCEEDED
        assert store.get(drop.job_id).status is JobStatus.CANCELLED
        assert store.take_result(drop.job_id) is None
    finally:
        worker.stop()

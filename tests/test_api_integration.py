"""백엔드 연동 계약: 인증, HTTP 오류, 결과 소비, 만료 및 API 문서."""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image

from src.config.settings import Settings
from src.inference.queue import JobStore
from src.inference.schemas import JobStatus, QualityReport, ReasonCode
from src.inference.generator import StubGenerator
from src.inference.gpu_worker import GpuWorker
from conftest import make_request


def enqueue(store):
    return store.enqueue(
        background_id="CHORYE", costume_id="CHORYE_MALE", style_id="REALISTIC",
        face_image=Image.new("RGB", (64, 64)),
        face_box=(0, 0, 32, 32), input_quality=QualityReport(passed=True))


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/v1/generations"),
    ("GET", "/api/v1/generations/job_unknown"),
    ("DELETE", "/api/v1/generations/job_unknown"),
])
def test_api_key_required(client, monkeypatch, method, path):
    monkeypatch.setenv("JOSEON_API_KEYS", "integration-key")
    kwargs = {"json": make_request(b"image")} if method == "POST" else {}
    for headers in ({}, {"X-API-Key": "wrong-key"}):
        response = client.request(method, path, headers=headers, **kwargs)
        assert response.status_code == 401
    assert client.get("/health").status_code == 200
    assert client.get("/api/v1/generations/job_unknown",
                      headers={"X-API-Key": "integration-key"}).status_code == 404


@pytest.mark.parametrize("change", [
    {"data_base64": "not base64!"},
    {"data_base64": "data:image/png;base64,aGVsbG8="},
])
def test_invalid_image_payload_is_422(client, change):
    payload = make_request(b"image")
    payload["face_image"].update(change)
    assert client.post("/api/v1/generations", json=payload).status_code == 422


@pytest.mark.parametrize("chunked", [False, True])
def test_body_limit_before_json_parsing(client, monkeypatch, chunked):
    monkeypatch.setenv("JOSEON_MAX_REQUEST_BYTES", "128")
    content = iter([b"{" + b"x" * 80, b"x" * 80]) if chunked else b"{" + b"x" * 160
    response = client.post("/api/v1/generations", content=content,
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 413


def test_small_chunked_body_is_replayed(client):
    payload = json.dumps(make_request(b"not an image")).encode()
    response = client.post("/api/v1/generations", content=iter([payload[:20], payload[20:]]),
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 200
    assert response.json()["reason_code"] == "INVALID_IMAGE"


def test_full_queue_returns_429(client, selfie_bytes):
    client.app.state.gpu_worker.stop()
    client.app.state.job_store = JobStore(0, 600, True)
    response = client.post("/api/v1/generations",
                           json=make_request(selfie_bytes, mime="image/jpeg"))
    assert response.status_code == 429
    assert response.json() == {"detail": "QUEUE_FULL"}


def test_pixel_limit_returns_input_rejected(client, monkeypatch, blank_image_bytes):
    monkeypatch.setenv("JOSEON_MAX_IMAGE_PIXELS", "100")
    previous = Image.MAX_IMAGE_PIXELS
    response = client.post("/api/v1/generations", json=make_request(blank_image_bytes))
    assert response.status_code == 200
    assert response.json()["status"] == "INPUT_REJECTED"
    assert response.json()["reason_code"] == "INVALID_IMAGE"
    assert Image.MAX_IMAGE_PIXELS == previous


def test_accepted_status_does_not_race_worker(client, monkeypatch, selfie_bytes):
    client.app.state.gpu_worker.stop()
    store = client.app.state.job_store
    original = store.enqueue

    def already_running(**kwargs):
        job = original(**kwargs)
        store.acquire()
        return job

    monkeypatch.setattr(store, "enqueue", already_running)
    response = client.post("/api/v1/generations",
                           json=make_request(selfie_bytes, mime="image/jpeg"))
    assert response.status_code == 202
    assert response.json()["status"] == "QUEUED"
    assert client.get(f"/api/v1/generations/{response.json()['job_id']}").json()["status"] == "RUNNING"


@pytest.mark.parametrize("status,reason", [
    (JobStatus.GENERATION_FAILED, ReasonCode.GENERATION_ERROR),
    (JobStatus.GENERATION_TIMEOUT, ReasonCode.GENERATION_TIMEOUT),
    (JobStatus.QUEUE_TIMEOUT, ReasonCode.QUEUE_TIMEOUT),
    (JobStatus.OUTPUT_REJECTED, ReasonCode.OUTPUT_QUALITY_LOW),
])
def test_terminal_failures_are_http_200(client, status, reason):
    client.app.state.gpu_worker.stop()
    store = client.app.state.job_store
    job = enqueue(store)
    store.acquire()
    store.finish(job.job_id, status=status, reason_code=reason)
    response = client.get(f"/api/v1/generations/{job.job_id}")
    assert response.status_code == 200
    assert response.json()["status"] == status.value
    assert response.json()["reason_code"] == reason.value
    assert response.json()["result"] is None
    assert client.delete(f"/api/v1/generations/{job.job_id}").status_code == 409


def test_concurrent_result_fetch_is_single_use(client):
    client.app.state.gpu_worker.stop()
    store = client.app.state.job_store
    job = enqueue(store)
    store.acquire()
    store.finish(job.job_id, status=JobStatus.SUCCEEDED, result_bytes=b"png-bytes")
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(
            lambda _: client.get(f"/api/v1/generations/{job.job_id}").json(), range(4)))
    assert all(r["status"] == "SUCCEEDED" for r in results)
    assert sum(r["result"] is not None for r in results) == 1


def test_repeat_fetch_when_enabled(client):
    client.app.state.gpu_worker.stop()
    store = JobStore(4, 600, False)
    client.app.state.job_store = store
    job = enqueue(store)
    store.acquire()
    store.finish(job.job_id, status=JobStatus.SUCCEEDED, result_bytes=b"png-bytes")
    first = client.get(f"/api/v1/generations/{job.job_id}").json()
    second = client.get(f"/api/v1/generations/{job.job_id}").json()
    assert first["result"] is not None and first == second


def test_openapi_hides_auth_when_keys_are_empty(client):
    """운영(인증 없음)에서는 OpenAPI에 X-API-Key·401이 보이지 않는다(#29 선택 요청)."""
    schema = client.get("/openapi.json").json()
    assert "securitySchemes" not in schema.get("components", {})
    post = schema["paths"]["/api/v1/generations"]["post"]
    assert "security" not in post
    assert "401" not in post["responses"]
    assert {"200", "202", "400", "404", "413", "422", "429", "503"} <= post["responses"].keys()
    assert {"200", "503"} <= schema["paths"]["/health"]["get"]["responses"].keys()


def test_openapi_documents_auth_when_keys_are_set(client, monkeypatch):
    monkeypatch.setenv("JOSEON_API_KEYS", "integration-key")
    schema = client.get("/openapi.json").json()
    auth = schema["components"]["securitySchemes"]["APIKeyHeader"]
    assert auth == {"type": "apiKey", "in": "header", "name": "X-API-Key"}
    post = schema["paths"]["/api/v1/generations"]["post"]
    assert "401" in post["responses"]
    assert post["security"] == [{"APIKeyHeader": []}]


def test_expiry_continues_during_generation(monkeypatch):
    monkeypatch.setenv("JOSEON_QUEUE_TIMEOUT_SEC", "0.05")
    entered, release = threading.Event(), threading.Event()

    class BlockingGenerator(StubGenerator):
        def generate(self, face, preset, face_box=None, should_stop=None):
            entered.set()
            assert release.wait(5)
            return super().generate(face, preset, face_box, should_stop)

    store = JobStore(4, 0.05, True)
    completed = enqueue(store)
    store.acquire()
    store.finish(completed.job_id, status=JobStatus.SUCCEEDED, result_bytes=b"expire-me")
    enqueue(store)
    worker = GpuWorker(store, BlockingGenerator(), Settings())
    worker.start()
    try:
        assert entered.wait(2)
        pending = enqueue(store)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if pending.status is JobStatus.QUEUE_TIMEOUT and completed.result_bytes is None:
                break
            time.sleep(0.01)
        # 조회가 없어도 원본·결과가 만료되어야 한다.
        assert pending.status is JobStatus.QUEUE_TIMEOUT
        assert pending.face_image is None
        assert completed.result_bytes is None
    finally:
        release.set()
        worker.stop()

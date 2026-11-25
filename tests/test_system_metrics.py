"""VM 자원 지표 (2026-11-23 요청서 4.2 응답 필드, API-I3 표 1-53과 같은 이름·타입)."""
from __future__ import annotations

import re

from src.inference import system_metrics
from src.inference.routes import VM_METRICS_PATH

GPU_KEYS = {"index", "uuid", "name", "utilizationPercent", "memoryTotalMiB", "memoryUsedMiB",
            "memoryUsedPercent", "temperatureC", "powerW", "migMode", "migDevices"}


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def test_response_has_every_field(client):
    response = client.get(VM_METRICS_PATH)
    assert response.status_code == 200
    body = response.json()

    assert set(body) == {"measuredAt", "scope", "cpu", "memory", "disks", "disk", "gpus",
                         "process"}
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", body["measuredAt"])
    assert body["scope"] == "vm"

    assert set(body["cpu"]) == {"cores", "usagePercent", "loadAverage"}
    assert body["cpu"]["cores"] >= 1
    assert 0 <= body["cpu"]["usagePercent"] <= 100
    assert len(body["cpu"]["loadAverage"]) == 3

    memory = body["memory"]
    assert set(memory) == {"totalBytes", "usedBytes", "availableBytes", "usedPercent"}
    assert memory["usedBytes"] == memory["totalBytes"] - memory["availableBytes"]
    assert 0 <= memory["usedPercent"] <= 100

    assert body["disks"], "루트 디스크는 항상 있어야 한다"
    for disk in body["disks"]:
        assert set(disk) == {"mount", "fsType", "totalBytes", "usedBytes", "freeBytes",
                             "usedPercent"}
    assert "/" in [disk["mount"] for disk in body["disks"]]

    assert set(body["disk"]) == {"path", "totalBytes", "freeBytes", "usedBytes", "usedPercent"}

    # GPU가 없는 곳에서도 테스트가 돌아야 하므로 있을 때만 모양을 본다.
    assert body["gpus"] is None or isinstance(body["gpus"], list)
    for gpu in body["gpus"] or []:
        assert set(gpu) == GPU_KEYS

    process = body["process"]
    assert set(process) == {"pid", "rssBytes", "uptimeSeconds"}
    assert process["pid"] > 0 and process["rssBytes"] > 0 and process["uptimeSeconds"] >= 0


def test_available_while_model_is_loading(monkeypatch):
    """자원 지표는 모델 적재와 무관하다. /health가 loading인 동안에도 200이어야 한다."""
    import threading

    from fastapi.testclient import TestClient

    from src.inference import generation_api
    from src.inference.generator import StubGenerator

    release = threading.Event()

    class SlowLoad(StubGenerator):
        def warm_up(self) -> None:
            release.wait(timeout=10)

    monkeypatch.setattr(generation_api, "build_generator", lambda use_stub: SlowLoad())
    with TestClient(generation_api.create_app()) as test_client:
        try:
            assert test_client.get("/health").status_code == 503
            assert test_client.get(VM_METRICS_PATH).status_code == 200
        finally:
            release.set()


def test_requires_api_key_when_auth_is_on(client, monkeypatch):
    monkeypatch.setenv("JOSEON_API_KEYS", "metrics-key")
    assert client.get(VM_METRICS_PATH).status_code == 401
    assert client.get(VM_METRICS_PATH, headers={"X-API-Key": "metrics-key"}).status_code == 200


def test_gpus_is_null_without_nvidia_smi(client, monkeypatch):
    monkeypatch.setattr(system_metrics.shutil, "which", lambda name: None)
    body = client.get(VM_METRICS_PATH).json()
    assert body["gpus"] is None
    assert body["memory"]["totalBytes"] > 0        # 나머지 항목은 그대로 나온다


def test_cpu_usage_falls_back_to_load_average(monkeypatch):
    monkeypatch.setattr(system_metrics, "_cpu_times", lambda: None)
    monkeypatch.setattr(system_metrics.os, "cpu_count", lambda: 4)
    monkeypatch.setattr(system_metrics, "_load_average", lambda: [1.0, 0.5, 0.25])
    assert system_metrics.cpu() == {"cores": 4, "usagePercent": 25.0,
                                    "loadAverage": [1.0, 0.5, 0.25]}
    # 부하가 코어 수를 넘어도 100을 넘기지 않는다.
    monkeypatch.setattr(system_metrics, "_load_average", lambda: [9.0, 0.5, 0.25])
    assert system_metrics.cpu()["usagePercent"] == 100.0


def test_cpu_usage_from_proc_stat(monkeypatch):
    samples = iter([(1000, 600), (1200, 650)])      # 200틱 중 50틱 쉼 → 75%
    monkeypatch.setattr(system_metrics, "_cpu_times", lambda: next(samples))
    monkeypatch.setattr(system_metrics, "_CPU_SAMPLE_SEC", 0)
    assert system_metrics.cpu()["usagePercent"] == 75.0


def test_data_disk_follows_setting(client, monkeypatch, tmp_path):
    monkeypatch.setenv("JOSEON_DATA_DIR", str(tmp_path))
    assert client.get(VM_METRICS_PATH).json()["disk"]["path"] == str(tmp_path)
    monkeypatch.setenv("JOSEON_DATA_DIR", str(tmp_path / "없는-폴더"))
    assert client.get(VM_METRICS_PATH).json()["disk"] is None


def test_local_mounts_keeps_real_disks_only():
    mounts = "\n".join([
        "sysfs /sys sysfs rw 0 0",
        "tmpfs /run tmpfs rw 0 0",
        "/dev/nvme0n1p2 / ext4 rw,relatime 0 0",
        "/dev/loop3 /snap/core20/2318 squashfs ro 0 0",
        "/dev/nvme0n1p1 /boot/efi vfat rw 0 0",
        "/dev/fuse /run/user/1000/doc fuse rw 0 0",
        "10.0.0.5:/vol /mnt/nas4 nfs4 rw 0 0",
        "/dev/sdb1 /data\\040disk xfs rw 0 0",
        "/dev/sdb1 /var/lib/docker/volumes/x xfs rw 0 0",      # 같은 장치는 짧은 경로만
    ])
    assert system_metrics.local_mounts(mounts) == [
        ("/", "ext4"), ("/boot/efi", "vfat"), ("/data disk", "xfs")]
    # 컨테이너 안처럼 루트가 블록 장치가 아니어도 루트는 싣는다.
    assert system_metrics.local_mounts("overlay / overlay rw 0 0\nproc /proc proc rw 0 0") == [
        ("/", "overlay")]
    # 컨테이너에서는 호스트 디스크의 파일 하나가 마운트로 잡힌다. 폴더가 아니면 뺀다.
    container = "\n".join([
        "overlay / overlay rw 0 0",
        "/dev/mapper/vg_data-lv_data /etc/hosts xfs rw 0 0",
        "/dev/sda2 /usr/bin/nvidia-smi ext4 ro 0 0",
        "/dev/sdc1 /data xfs rw 0 0",
    ])
    assert system_metrics.local_mounts(container, is_dir=lambda path: path == "/data") == [
        ("/", "overlay"), ("/data", "xfs")]


def test_parse_gpu_rows():
    rows = "\n".join([
        "0, GPU-aaaa, NVIDIA GeForce RTX 3090 Ti, 24, 24564, 10364, 66, 171.87, [N/A]",
        "1, GPU-bbbb, NVIDIA H200, [N/A], 143771, [N/A], 35, [N/A], Enabled",
    ])
    first, second = system_metrics.parse_gpu_rows(rows)
    assert first == {
        "index": 0, "uuid": "GPU-aaaa", "name": "NVIDIA GeForce RTX 3090 Ti",
        "utilizationPercent": 24, "memoryTotalMiB": 24564, "memoryUsedMiB": 10364,
        "memoryUsedPercent": 42.2, "temperatureC": 66, "powerW": 171.87,
        "migMode": False, "migDevices": []}
    # MIG를 켠 GPU: 드라이버가 주지 않는 값은 null.
    assert second["migMode"] is True
    assert second["utilizationPercent"] is None
    assert second["memoryUsedMiB"] is None and second["memoryUsedPercent"] is None
    assert second["memoryTotalMiB"] == 143771 and second["powerW"] is None


# NVIDIA MIG User Guide의 출력 형식을 본뜬 예. 실제 MIG 장치에서 받은 출력이 아니다.
MIG_LISTING = """\
GPU 0: NVIDIA H200 (UUID: GPU-5b2a1c7e-0000-0000-0000-000000000000)
  MIG 4g.71gb     Device  0: (UUID: MIG-11111111-2222-3333-4444-555555555555)
  MIG 1g.18gb     Device  1: (UUID: MIG-66666666-7777-8888-9999-000000000000)
GPU 1: NVIDIA H200 (UUID: GPU-9c3d0000-0000-0000-0000-000000000000)
"""
MIG_TABLE = """\
+-----------------------------------------------------------------------------+
| MIG devices:                                                                |
+------------------+----------------------+-----------+-----------------------+
| GPU  GI  CI  MIG |         Memory-Usage |        Vol|         Shared        |
|      ID  ID  Dev |           BAR1-Usage | SM     Unc| CE  ENC  DEC  OFA  JPG|
|                  |                      |        ECC|                       |
|==================+======================+===========+=======================|
|  0    1   0   0  |     13MiB / 71424MiB | 60      0 |  4   0    4    1    4 |
|                  |      0MiB / 65535MiB |           |                       |
+------------------+----------------------+-----------+-----------------------+
|  0   13   0   1  |      7MiB / 17920MiB | 16      0 |  1   0    1    0    1 |
|                  |      0MiB / 32767MiB |           |                       |
+------------------+----------------------+-----------+-----------------------+
| Processes:                                                                  |
|  GPU   GI   CI        PID   Type   Process name                  GPU Memory |
|    0    1    0      12345      C   python                          40000MiB |
+-----------------------------------------------------------------------------+
"""


def test_parse_mig_devices():
    devices = system_metrics.parse_mig_devices(MIG_LISTING, MIG_TABLE)
    assert devices == {0: [
        {"gpuIndex": 0, "deviceIndex": 0, "profile": "4g.71gb",
         "uuid": "MIG-11111111-2222-3333-4444-555555555555", "memoryTotalMiB": 71424},
        {"gpuIndex": 0, "deviceIndex": 1, "profile": "1g.18gb",
         "uuid": "MIG-66666666-7777-8888-9999-000000000000", "memoryTotalMiB": 17920},
    ]}
    # 표를 읽지 못해도 인스턴스 목록은 나오고 용량만 null이다.
    without_table = system_metrics.parse_mig_devices(MIG_LISTING, "")
    assert [device["memoryTotalMiB"] for device in without_table[0]] == [None, None]


def test_mig_devices_are_attached_to_their_gpu(monkeypatch):
    outputs = {
        "--query-gpu": "0, GPU-5b2a, NVIDIA H200, [N/A], 143771, 20, 35, 80.5, Enabled\n"
                       "1, GPU-9c3d, NVIDIA H200, 12, 143771, 500, 33, 75.0, Disabled\n",
        "-L": MIG_LISTING,
        "": MIG_TABLE,
    }

    def fake(*args):
        return outputs[args[0].split("=")[0] if args else ""]

    monkeypatch.setattr(system_metrics, "_nvidia_smi", fake)
    first, second = system_metrics.gpus()
    assert [device["profile"] for device in first["migDevices"]] == ["4g.71gb", "1g.18gb"]
    assert second["migMode"] is False and second["migDevices"] == []

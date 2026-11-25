"""VM 자원 지표 수집(관리자 시스템 현황 화면용).

챗봇AI 서버(API-I3 표 1-53)와 같은 필드 이름·타입·뜻으로 돌려준다(2026-11-23 요청). 그래서 이
응답만 필드 이름이 camelCase다.

- 표준 라이브러리와 nvidia-smi만 쓴다. 폐쇄망 번들에 패키지를 더하지 않기 위해서다.
- 구하지 못한 값은 null로 내보내고 예외를 올리지 않는다. 로그도 남기지 않는다.
- 범위는 VM 전체다(scope "vm"). GPU는 이 서버가 쓰는 장치만이 아니라 VM에 보이는 전부를
  nvidia-smi가 알려 주는 대로 싣는다(CUDA_VISIBLE_DEVICES와 무관).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

# CPU 사용률은 /proc/stat 누적값을 이 간격으로 두 번 읽어 그 차이로 구한다. 응답이 그만큼 늦어진다.
_CPU_SAMPLE_SEC = 0.2
_NVIDIA_SMI_TIMEOUT_SEC = 5.0
_GPU_FIELDS = ("index", "uuid", "name", "utilization.gpu", "memory.total", "memory.used",
               "temperature.gpu", "power.draw", "mig.mode.current")
_IMPORTED_AT = time.monotonic()


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            return file.read()
    except OSError:
        return None


def _percent(part: float, whole: float) -> float | None:
    if whole <= 0:
        return None
    return round(min(100.0, max(0.0, part / whole * 100)), 1)


# ------------------------------------------------------------------ CPU

def _cpu_times() -> tuple[int, int] | None:
    """/proc/stat 첫 줄의 (전체, 쉬는 시간) 누적 틱. 읽지 못하면 None."""
    text = _read("/proc/stat")
    if not text:
        return None
    fields = text.splitlines()[0].split()
    if fields[:1] != ["cpu"] or len(fields) < 5:
        return None
    try:
        # user nice system idle iowait irq softirq steal. guest는 user에 이미 들어 있어 뺀다.
        ticks = [int(value) for value in fields[1:9]]
    except ValueError:
        return None
    idle = ticks[3] + (ticks[4] if len(ticks) > 4 else 0)
    return sum(ticks), idle


def _load_average() -> list[float] | None:
    try:
        return [round(value, 2) for value in os.getloadavg()]
    except (OSError, AttributeError):
        return None


def cpu() -> dict:
    cores = os.cpu_count()
    load = _load_average()
    usage = None
    before = _cpu_times()
    if before is not None:
        time.sleep(_CPU_SAMPLE_SEC)
        after = _cpu_times()
        if after is not None and after[0] > before[0]:
            total = after[0] - before[0]
            usage = _percent(total - (after[1] - before[1]), total)
    if usage is None and load is not None and cores:
        # /proc를 읽을 수 없으면 1분 평균 부하 ÷ 코어 수로 추정한다(요청서 4.2).
        usage = _percent(load[0], cores)
    return {"cores": cores, "usagePercent": usage, "loadAverage": load}


# ------------------------------------------------------------------ 메모리

def memory() -> dict:
    info: dict[str, int] = {}
    for line in (_read("/proc/meminfo") or "").splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            info[key] = int(parts[0]) * 1024          # kB로 적혀 있다
    total = info.get("MemTotal")
    if total is None:
        try:
            total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except (ValueError, OSError):
            total = 0
    available = info.get("MemAvailable")
    used = None if available is None else max(0, total - available)
    return {"totalBytes": total, "usedBytes": used, "availableBytes": available,
            "usedPercent": None if used is None else _percent(used, total)}


# ------------------------------------------------------------------ 디스크

def _disk_usage(path: str) -> dict | None:
    """df와 같은 기준. 사용량 = 전체 − 빈 블록, 남은 용량 = 일반 사용자가 쓸 수 있는 블록,
    점유율 = 사용량 ÷ (사용량 + 남은 용량). ext4처럼 root 예약분이 있으면 전체 ≠ 사용량 + 남은 용량이다."""
    try:
        stat = os.statvfs(path)
    except OSError:
        return None
    total = stat.f_blocks * stat.f_frsize
    if total <= 0:
        return None
    used = (stat.f_blocks - stat.f_bfree) * stat.f_frsize
    free = stat.f_bavail * stat.f_frsize
    return {"totalBytes": total, "usedBytes": used, "freeBytes": free,
            "usedPercent": _percent(used, used + free)}


def _unescape(field: str) -> str:
    # /proc/mounts는 경로의 공백 등을 \040 같은 8진수로 적는다.
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), field)


def local_mounts(mounts_text: str, is_dir=None) -> list[tuple[str, str]]:
    """/proc/mounts 내용 → [(마운트 지점, 파일시스템 종류)].

    VM의 실제 디스크만 고른다: 블록 장치(/dev/…)에 올라온 파일시스템과 루트(/). snap이 쓰는 루프
    장치, tmpfs·proc 같은 가상 파일시스템, NFS 같은 네트워크 마운트는 뺀다(끊긴 네트워크 마운트는
    용량 조회가 멈출 수 있다). 같은 장치가 여러 곳에 붙어 있으면 가장 짧은 경로 하나만 남긴다.

    is_dir(경로)를 주면 폴더가 아닌 마운트 지점은 뺀다. 컨테이너 안에서는 호스트 디스크의 파일 하나
    (/etc/hosts, nvidia-smi 실행 파일 등)가 마운트로 잡혀 디스크처럼 보인다(2026-11-24 RunPod H200에서
    /etc/hosts 와 /usr/bin/nvidia-smi 가 disks 에 나왔다).
    """
    by_mount: dict[str, tuple[str, str]] = {}
    for line in mounts_text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        device, mount, fstype = parts[0], _unescape(parts[1]), parts[2]
        is_block = (device.startswith("/dev/")
                    and not device.startswith(("/dev/loop", "/dev/fuse")))
        if is_dir is not None and mount != "/" and not is_dir(mount):
            continue
        if is_block or mount == "/":
            by_mount[mount] = (device, fstype)      # 같은 지점에 덧붙은 마운트는 나중 것이 보인다
    by_device: dict[str, tuple[str, str]] = {}
    for mount, (device, fstype) in by_mount.items():
        kept = by_device.get(device)
        if kept is None or len(mount) < len(kept[0]):
            by_device[device] = (mount, fstype)
    return sorted(by_device.values())


def disks() -> list[dict]:
    result = []
    for mount, fstype in local_mounts(_read("/proc/mounts") or "", is_dir=os.path.isdir):
        usage = _disk_usage(mount)
        if usage is not None:
            result.append({"mount": mount, "fsType": fstype, **usage})
    return result


def data_disk(path: Path | str) -> dict | None:
    """서버 데이터 디렉터리가 있는 디스크. 이 서버는 이미지를 저장하지 않으므로 설치 폴더를 쓴다
    (JOSEON_DATA_DIR로 바꿀 수 있다)."""
    usage = _disk_usage(str(path))
    if usage is None:
        return None
    return {"path": str(path), **usage}


# ------------------------------------------------------------------ GPU

def _nvidia_smi(*args: str) -> str | None:
    exe = shutil.which("nvidia-smi")
    if exe is None:
        return None
    try:
        done = subprocess.run([exe, *args], capture_output=True, text=True,
                              timeout=_NVIDIA_SMI_TIMEOUT_SEC, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _number(cell: str) -> float | None:
    """nvidia-smi 값. 드라이버가 주지 않는 항목은 [N/A]·[Not Supported] 등으로 오며 None으로 바꾼다."""
    try:
        return float(cell)
    except ValueError:
        return None


def parse_gpu_rows(csv_text: str) -> list[dict]:
    """nvidia-smi --query-gpu=<_GPU_FIELDS> --format=csv,noheader,nounits 출력 → gpus[]."""
    gpus = []
    for line in csv_text.splitlines():
        cells = [cell.strip() for cell in line.split(",")]
        if len(cells) != len(_GPU_FIELDS):
            continue
        index = _number(cells[0])
        if index is None:
            continue
        utilization, total, used, temperature, power = (_number(cell) for cell in cells[3:8])
        gpus.append({
            "index": int(index),
            "uuid": None if cells[1].startswith("[") or not cells[1] else cells[1],
            "name": cells[2],
            # MIG를 켠 GPU에서는 드라이버가 사용률을 주지 않아 null이 된다.
            "utilizationPercent": None if utilization is None else round(utilization),
            "memoryTotalMiB": None if total is None else round(total),
            "memoryUsedMiB": None if used is None else round(used),
            "memoryUsedPercent": (None if used is None or total is None
                                  else _percent(used, total)),
            "temperatureC": None if temperature is None else round(temperature),
            "powerW": None if power is None else round(power, 2),
            "migMode": cells[8] == "Enabled",
            "migDevices": [],
        })
    return gpus


_MIG_LIST_GPU = re.compile(r"^GPU (\d+):")
_MIG_LIST_DEVICE = re.compile(r"^\s+MIG\s+(\S+)\s+Device\s+(\d+):\s*\(UUID:\s*([^)\s]+)\)")
_MIG_TABLE_ROW = re.compile(r"^\|\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+\|\s+(\d+)MiB\s*/\s*(\d+)MiB")


def parse_mig_devices(listing: str, table: str) -> dict[int, list[dict]]:
    """nvidia-smi -L 과 nvidia-smi 기본 출력의 "MIG devices" 표 → {GPU 번호: [MIG 인스턴스]}.

    인스턴스 목록(프로파일·UUID)은 -L에서, 메모리 용량은 표에서 얻는다. 표는 사람이 읽는 형식이라
    드라이버에 따라 맞지 않을 수 있고, 그때는 memoryTotalMiB만 null이 된다.
    MIG 장치가 있는 서버에서 확인하지 못했다(13번 서버·L40S는 MIG 미지원). 문서의 출력 예로만 맞췄다.
    """
    memory: dict[tuple[int, int], int] = {}
    in_section = False
    for line in table.splitlines():
        if "MIG devices:" in line:
            in_section = True
        elif "Processes:" in line:
            in_section = False
        elif in_section:
            row = _MIG_TABLE_ROW.match(line)
            if row:
                memory[(int(row.group(1)), int(row.group(4)))] = int(row.group(6))

    devices: dict[int, list[dict]] = {}
    gpu: int | None = None
    for line in listing.splitlines():
        header = _MIG_LIST_GPU.match(line)
        if header:
            gpu = int(header.group(1))
            continue
        device = _MIG_LIST_DEVICE.match(line)
        if device and gpu is not None:
            index = int(device.group(2))
            devices.setdefault(gpu, []).append({
                "gpuIndex": gpu, "deviceIndex": index, "profile": device.group(1),
                "uuid": device.group(3), "memoryTotalMiB": memory.get((gpu, index))})
    return devices


def gpus() -> list[dict] | None:
    """VM에 보이는 GPU. nvidia-smi가 없거나 실패하면 None."""
    rows = _nvidia_smi(f"--query-gpu={','.join(_GPU_FIELDS)}", "--format=csv,noheader,nounits")
    if rows is None:
        return None
    result = parse_gpu_rows(rows)
    if any(gpu["migMode"] for gpu in result):
        mig = parse_mig_devices(_nvidia_smi("-L") or "", _nvidia_smi() or "")
        for gpu in result:
            gpu["migDevices"] = mig.get(gpu["index"], [])
    return result


# ------------------------------------------------------------------ 서버 프로세스

def _rss_bytes() -> int:
    statm = (_read("/proc/self/statm") or "").split()
    try:
        return int(statm[1]) * os.sysconf("SC_PAGE_SIZE")
    except (IndexError, ValueError, OSError):
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024    # 최댓값(kB)으로 대신한다


def _uptime_seconds() -> int:
    try:
        # /proc/self/stat의 22번째 값이 부팅 뒤 프로세스 시작 시각(틱). 이름에 공백·괄호가 있을 수
        # 있어 마지막 ')' 뒤부터 센다(그 뒤 첫 값이 3번째).
        after_name = (_read("/proc/self/stat") or "").rsplit(")", 1)[1].split()
        started = int(after_name[19]) / os.sysconf("SC_CLK_TCK")
        booted = float((_read("/proc/uptime") or "").split()[0])
        return max(0, int(booted - started))
    except (IndexError, ValueError, OSError):
        return int(time.monotonic() - _IMPORTED_AT)


def process() -> dict:
    return {"pid": os.getpid(), "rssBytes": _rss_bytes(), "uptimeSeconds": _uptime_seconds()}


# ------------------------------------------------------------------ 전체

def collect(data_dir: Path | str) -> dict:
    measured_at = (datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                   .replace("+00:00", "Z"))
    return {
        "measuredAt": measured_at,
        "scope": "vm",
        "cpu": cpu(),
        "memory": memory(),
        "disks": disks(),
        "disk": data_disk(data_dir),
        "gpus": gpus(),
        "process": process(),
    }

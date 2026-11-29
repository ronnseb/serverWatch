"""Host hardware details with cached static CPU identification."""

import os
import platform
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

import psutil


CPUINFO_PATH = Path("/proc/cpuinfo")
IGNORED_FILESYSTEMS = {
    "autofs",
    "cgroup",
    "cgroup2",
    "devpts",
    "devtmpfs",
    "fusectl",
    "mqueue",
    "overlay",
    "proc",
    "securityfs",
    "sysfs",
    "tmpfs",
    "tracefs",
}


def _read_cpuinfo():
    try:
        return CPUINFO_PATH.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _parse_cpuinfo(text):
    cpu_model = None
    physical_ids = set()
    logical_ids = set()

    for block in re.split(r"\n\s*\n", text):
        fields = {}
        for line in block.splitlines():
            key, separator, value = line.partition(":")
            if separator:
                fields[key.strip().lower()] = value.strip()

        cpu_model = cpu_model or fields.get("model name") or fields.get("hardware")
        processor = fields.get("processor")
        if processor:
            logical_ids.add(processor)
        physical_id = fields.get("physical id")
        core_id = fields.get("core id")
        if core_id is not None:
            physical_ids.add((physical_id or "0", core_id))

    return cpu_model, len(physical_ids) or None, len(logical_ids) or None


@lru_cache(maxsize=1)
def _static_cpu_info():
    model, physical_cores, logical_cores = _parse_cpuinfo(_read_cpuinfo())
    return {
        "model": model or platform.processor() or None,
        "physical_cores": physical_cores or psutil.cpu_count(logical=False),
        "logical_cores": logical_cores or psutil.cpu_count(logical=True),
        "architecture": platform.machine() or None,
    }


def _disk_model(device):
    if not device:
        return None

    block_device = Path("/sys/class/block") / Path(device).name
    try:
        block_device = block_device.resolve()
        if (block_device / "partition").exists():
            block_device = block_device.parent
    except OSError:
        return None

    for model_path in (
        block_device / "device" / "model",
        block_device / "device" / "name",
        block_device / "model",
    ):
        try:
            model = model_path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if model:
            return model
    return None


def _parse_memory_info(output):
    memory_types = set()
    memory_speeds = set()
    for block in output.split("Handle "):
        if "No Module Installed" in block:
            continue
        configured_speed = None
        reported_speed = None
        for line in block.splitlines():
            key, separator, value = line.partition(":")
            if not separator:
                continue
            key = key.strip().lower()
            value = value.strip()
            if key == "type" and value.lower() not in {"unknown", "other", "none"}:
                memory_types.add(value)
            if key in {"speed", "configured memory speed"}:
                match = re.search(r"\b([1-9]\d*)\s*(MT/s|MHz)\b", value, re.IGNORECASE)
                if match:
                    speed = f"{match.group(1)} {match.group(2)}"
                    if key == "configured memory speed":
                        configured_speed = speed
                    elif reported_speed is None:
                        reported_speed = speed
        speed = configured_speed or reported_speed
        if speed:
            memory_speeds.add(speed)

    return (
        ", ".join(sorted(memory_types)) or None,
        ", ".join(sorted(memory_speeds)) or None,
    )


@lru_cache(maxsize=1)
def _memory_hardware_info():
    executable = shutil.which("dmidecode")
    if not executable:
        return None, None
    try:
        result = subprocess.run(
            [executable, "--type", "memory"],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None
    return _parse_memory_info(result.stdout)


def collect_hardware_info():
    """Return current host hardware measurements and static CPU identification."""
    memory = psutil.virtual_memory()
    memory_type, memory_speed = _memory_hardware_info()
    try:
        frequency = psutil.cpu_freq()
    except (AttributeError, OSError, psutil.Error):
        frequency = None

    try:
        cpu_usage = psutil.cpu_percent(interval=0.1)
    except (OSError, psutil.Error):
        cpu_usage = None

    disks = []
    try:
        partitions = psutil.disk_partitions(all=True)
    except (OSError, psutil.Error):
        partitions = []

    for partition in partitions:
        if (partition.fstype or "").lower() in IGNORED_FILESYSTEMS:
            continue
        usage = None
        try:
            usage = psutil.disk_usage(partition.mountpoint)
        except (OSError, psutil.Error):
            pass

        available_bytes = None
        if usage:
            try:
                filesystem_stats = os.statvfs(partition.mountpoint)
                available_bytes = filesystem_stats.f_bavail * filesystem_stats.f_frsize
            except (OSError, AttributeError, TypeError):
                available_bytes = usage.free

        disks.append({
            "device": partition.device or None,
            "drive_name": Path(partition.device).name if partition.device else None,
            "model": _disk_model(partition.device),
            "filesystem": partition.fstype or None,
            "mountpoint": partition.mountpoint,
            "total_bytes": usage.total if usage else None,
            "used_bytes": usage.used if usage else None,
            "available_bytes": available_bytes,
            "usage_percent": usage.percent if usage else None,
        })

    return {
        "cpu": {
            **_static_cpu_info(),
            "usage_percent": cpu_usage,
            "frequency_mhz": frequency.current if frequency else None,
        },
        "ram": {
            "total_bytes": memory.total,
            "used_bytes": memory.used,
            "available_bytes": memory.available,
            "usage_percent": memory.percent,
            "memory_type": memory_type,
            "memory_speed": memory_speed,
        },
        "disks": disks,
    }

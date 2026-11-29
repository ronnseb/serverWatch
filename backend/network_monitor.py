"""Calculate network rates from interface counter differences."""

import threading
import time

import psutil


_previous_counters = {}
_counter_lock = threading.Lock()


def _rate(current, previous, elapsed_seconds):
    if (
        current is None
        or previous is None
        or elapsed_seconds <= 0
        or current < previous
    ):
        return None
    return (current - previous) / elapsed_seconds


def collect_network_snapshot():
    """Return interface counters and rates without persisting frequent samples."""
    interfaces = []
    next_counters = {}
    with _counter_lock:
        sampled_at = time.time()
        monotonic_now = time.monotonic()
        try:
            counters_by_interface = psutil.net_io_counters(pernic=True) or {}
        except (OSError, psutil.Error):
            counters_by_interface = {}
        try:
            interface_stats = psutil.net_if_stats()
        except (OSError, psutil.Error):
            interface_stats = {}

        for name, counters in sorted(counters_by_interface.items()):
            if name == "lo":
                continue

            next_counters[name] = (
                counters.bytes_recv,
                counters.bytes_sent,
                monotonic_now,
            )
            previous = _previous_counters.get(name)
            elapsed = monotonic_now - previous[2] if previous else 0
            stats = interface_stats.get(name)
            interfaces.append({
                "name": name,
                "status": "up" if stats and stats.isup else "down" if stats else "unknown",
                "download_bytes_per_second": _rate(
                    counters.bytes_recv,
                    previous[0] if previous else None,
                    elapsed,
                ),
                "upload_bytes_per_second": _rate(
                    counters.bytes_sent,
                    previous[1] if previous else None,
                    elapsed,
                ),
                "total_bytes_downloaded": counters.bytes_recv,
                "total_bytes_uploaded": counters.bytes_sent,
            })

        _previous_counters.clear()
        _previous_counters.update(next_counters)

    try:
        total_counters = psutil.net_io_counters()
    except (OSError, psutil.Error):
        total_counters = None
    return {
        "sampled_at": sampled_at,
        "download_bytes_per_second": None,
        "upload_bytes_per_second": None,
        "total_bytes_downloaded": (
            total_counters.bytes_recv if total_counters else None
        ),
        "total_bytes_uploaded": (
            total_counters.bytes_sent if total_counters else None
        ),
        "interfaces": interfaces,
    }


def build_network_history(records):
    """Convert cumulative database counters to interval speeds."""
    result = []
    previous = None
    for row in records:
        current = (
            row.get("timestamp"),
            row.get("net_bytes_recv"),
            row.get("net_bytes_sent"),
        )
        download_rate = None
        upload_rate = None
        if previous is not None:
            elapsed = current[0] - previous[0]
            download_rate = _rate(current[1], previous[1], elapsed)
            upload_rate = _rate(current[2], previous[2], elapsed)
        result.append({
            "timestamp": current[0],
            "download_bytes_per_second": download_rate,
            "upload_bytes_per_second": upload_rate,
        })
        previous = current
    return result

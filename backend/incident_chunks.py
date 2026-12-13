"""Turn normalized stored events into short text chunks for future embeddings."""

import math
from datetime import datetime, timezone


MAX_FIELD_LENGTH = 300


def _text(value):
    """Return bounded, non-empty text; omit values that are not text."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    if len(value) > MAX_FIELD_LENGTH:
        return value[:MAX_FIELD_LENGTH].rstrip() + "..."
    return value


def _format_timestamp(value):
    """Format Unix timestamps in UTC, omitting unavailable or invalid values."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat(
            timespec="seconds"
        ).replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


def _scalar(value):
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(value) if math.isfinite(value) else None
    return _text(value)


def incident_to_chunk(incident):
    """Create one labeled text chunk and metadata from a normalized incident."""
    lines = []

    for label, key in (
        ("Source", "source"),
        ("Time", "timestamp"),
        ("Event", "event_type"),
        ("Severity", "severity"),
    ):
        value = (
            _format_timestamp(incident.get(key))
            if key == "timestamp"
            else _text(incident.get(key))
        )
        if value:
            lines.append(f"{label}: {value}")

    resolved = incident.get("resolved")
    if isinstance(resolved, bool):
        lines.append(f"Resolved: {'yes' if resolved else 'no'}")
        resolved_at = _format_timestamp(incident.get("resolved_timestamp"))
        if resolved and resolved_at:
            lines.append(f"Resolved at: {resolved_at}")

    for label, key in (
        ("Summary", "summary"),
        ("Description", "description"),
        ("Origin", "origin"),
    ):
        value = _text(incident.get(key))
        if value:
            lines.append(f"{label}: {value}")

    container_name = _text(incident.get("container_name"))
    container_id = _text(incident.get("container_id"))
    container = (
        f"{container_name} ({container_id})"
        if container_name and container_id
        else container_name or container_id
    )
    if container:
        lines.append(f"Container: {container}")

    inspection = incident.get("inspection")
    if isinstance(inspection, dict):
        for label, key in (
            ("Inspection status", "status"),
            ("Inspection exit code", "exit_code"),
            ("Inspection restart count", "restart_count"),
            ("Inspection OOM killed", "oom_killed"),
            ("Inspection started at", "started_at"),
            ("Inspection finished at", "finished_at"),
            ("Inspection error", "error_message"),
        ):
            value = _scalar(inspection.get(key))
            if value is not None:
                lines.append(f"{label}: {value}")

    metric_name = _text(incident.get("metric_name"))
    metric_value = _scalar(incident.get("metric_value"))
    threshold = _scalar(incident.get("threshold_value"))
    if metric_name and metric_value is not None:
        metric = f"{metric_name}={metric_value}"
        if threshold is not None:
            metric += f" (threshold {threshold})"
        lines.append(f"Metric: {metric}")

    event_details = incident.get("event_details")
    if isinstance(event_details, dict):
        details = []
        for key, raw_value in sorted(event_details.items()):
            value = _scalar(raw_value)
            if value is not None:
                details.append(f"{key}={value}")
        if details:
            lines.append(f"Event details: {', '.join(details)}")

    return {
        "source": _text(incident.get("source")),
        "record_id": incident.get("record_id"),
        "timestamp": incident.get("timestamp"),
        "text": "\n".join(lines),
    }


def create_incident_chunks(incidents):
    """Create one embedding-ready chunk for each usable incident record."""
    chunks = []
    for incident in incidents:
        chunk = incident_to_chunk(incident)
        if chunk["text"]:
            chunks.append(chunk)
    return chunks

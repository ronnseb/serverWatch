"""Collect Docker lifecycle events independently from system metrics."""

import asyncio
import hashlib
import json
import logging
import threading
import time

import docker

from database import (
    get_docker_event_collection_state,
    insert_docker_event,
    record_docker_event_poll_failure,
    record_docker_event_poll_success,
    sanitize_docker_event_attributes,
)


logger = logging.getLogger(__name__)

DOCKER_EVENT_TYPES = {
    "start",
    "stop",
    "die",
    "restart",
    "kill",
    "oom",
    "destroy",
}
DOCKER_EVENT_POLL_SECONDS = 2
DOCKER_EVENT_OVERLAP_SECONDS = 5


class _PollControl:
    def __init__(self):
        self._lock = threading.Lock()
        self._stream = None
        self._stop_requested = threading.Event()

    def set_stream(self, stream):
        with self._lock:
            self._stream = stream
            should_close = self._stop_requested.is_set()
        if should_close:
            stream.close()

    def clear_stream(self, stream):
        with self._lock:
            if self._stream is stream:
                self._stream = None

    def request_stop(self):
        self._stop_requested.set()
        with self._lock:
            stream = self._stream
        close_stream = getattr(stream, "close", None)
        if callable(close_stream):
            close_stream()

    def wait_for_shutdown(self):
        self._stop_requested.wait()


def _event_record(event):
    """Translate only information carried by the Docker event itself."""
    actor = event.get("Actor") or {}
    attributes = sanitize_docker_event_attributes(actor.get("Attributes"))
    container_id = actor.get("ID") or event.get("id")
    event_type = event.get("Action") or event.get("status")
    attributes_json = json.dumps(
        attributes,
        separators=(",", ":"),
        sort_keys=True,
    )

    time_nanoseconds = event.get("timeNano")
    if time_nanoseconds is not None:
        time_nanoseconds = int(time_nanoseconds)
        timestamp = time_nanoseconds // 1_000_000_000
    else:
        timestamp = int(event.get("time") or 0)
        time_nanoseconds = timestamp * 1_000_000_000
    attributes_hash = hashlib.sha256(
        attributes_json.encode("utf-8")
    ).hexdigest()[:16]

    return {
        "event_key": (
            f"{time_nanoseconds}:{container_id or ''}:"
            f"{event_type or 'unknown'}:{attributes_hash}"
        ),
        "timestamp": timestamp,
        "event_time_nanoseconds": time_nanoseconds,
        "event_type": event_type or "unknown",
        "container_id": container_id,
        "container_name": attributes.get("name"),
        "actor_attributes_json": attributes_json,
    }


def _collect_events(since, until, control=None):
    """Read one bounded window; return the number of newly stored events."""
    client = docker.from_env()
    control = control or _PollControl()
    inserted_count = 0
    stream = None

    try:
        stream = client.events(since=since, until=until, decode=True)
        control.set_stream(stream)
        for event in stream:
            if not isinstance(event, dict) or event.get("Type") != "container":
                continue

            event_type = event.get("Action") or event.get("status")
            if event_type not in DOCKER_EVENT_TYPES:
                continue

            if insert_docker_event(_event_record(event)):
                inserted_count += 1
    finally:
        try:
            if stream is not None:
                control.clear_stream(stream)
                close_stream = getattr(stream, "close", None)
                if callable(close_stream):
                    close_stream()
        finally:
            client.close()

    return inserted_count


async def _run_poll_in_thread(since, until):
    control = _PollControl()
    poll_task = asyncio.create_task(
        asyncio.to_thread(_collect_events, since, until, control)
    )
    try:
        return await asyncio.shield(poll_task)
    except asyncio.CancelledError:
        logger.info("Waiting for the bounded Docker event poll to finish shutdown")
        try:
            control.request_stop()
        except Exception:
            logger.exception("Unable to close the active Docker event stream")
        try:
            await asyncio.shield(poll_task)
        except Exception:
            logger.exception("Docker event poll failed during shutdown")
        raise


async def docker_event_collector():
    """Poll Docker with overlapping windows and resume from persisted progress."""
    state = await asyncio.to_thread(get_docker_event_collection_state)
    collection_started_at = state["collection_started_at"]
    last_success_at = state["last_success_at"]
    failure_started = None

    logger.info(
        "Docker event collection active from timestamp=%d; prior_success=%s",
        collection_started_at,
        last_success_at,
    )

    while True:
        until = int(time.time())
        since = last_success_at if last_success_at is not None else collection_started_at
        since = max(collection_started_at, since - DOCKER_EVENT_OVERLAP_SECONDS)

        try:
            inserted_count = await _run_poll_in_thread(since, until)
            await asyncio.to_thread(record_docker_event_poll_success, until)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            failed_at = int(time.time())
            if failure_started is None:
                failure_started = time.monotonic()
                logger.exception(
                    "Docker event poll failed; cursor remains at %s and will retry",
                    last_success_at,
                )
            else:
                logger.warning(
                    "Docker event poll still failing; cursor remains at %s: %s",
                    last_success_at,
                    error,
                )
            try:
                await asyncio.to_thread(
                    record_docker_event_poll_failure,
                    error,
                    failed_at,
                )
            except Exception:
                logger.exception("Unable to persist Docker event poll failure")
        else:
            last_success_at = until
            if failure_started is not None:
                logger.info(
                    "Docker event polling recovered after %.3fs; cursor advanced to %d",
                    time.monotonic() - failure_started,
                    last_success_at,
                )
                failure_started = None
            if inserted_count:
                logger.info(
                    "Stored %d new Docker lifecycle event(s) through timestamp=%d",
                    inserted_count,
                    until,
                )

        await asyncio.sleep(DOCKER_EVENT_POLL_SECONDS)

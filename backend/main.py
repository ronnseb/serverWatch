
import asyncio
import json
import logging
import socket
import time
from contextlib import asynccontextmanager
from typing import Literal

import docker
import psutil
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

import ai_service
from ai_service import OllamaError, OllamaResponseError, OllamaUnavailable
from database import (
    get_container_history,
    get_docker_event_collection_state,
    get_docker_events,
    get_events,
    get_history,
    get_insights,
    init_db,
    insert_insight,
)
from docker_event_collector import docker_event_collector
from metrics_collector import collect_metrics, metrics_collector


logger = logging.getLogger(__name__)

AI_CONTEXT_SAMPLE_LIMIT = 12
AI_CONTEXT_CONTAINER_LIMIT = 20
AI_CONTEXT_EVENT_LIMIT = 12
AI_CONTEXT_TEXT_LIMIT = 300


class AIStatusResponse(BaseModel):
    status: Literal["online", "offline", "model_unavailable"]
    reachable: bool
    model: str
    model_available: bool


class AIChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    hours: int = Field(default=24, ge=1, le=168)

    @field_validator("message")
    @classmethod
    def message_must_contain_text(cls, value):
        if not value.strip():
            raise ValueError("Message must contain non-whitespace text.")
        return value.strip()


class AIChatResponse(BaseModel):
    response: str
    model: str
    generated_at: int
    period_hours: int
    history_samples: int


class AIAnalysisRequest(BaseModel):
    hours: int = Field(default=24, ge=1, le=168)


class AIAnalysisResponse(BaseModel):
    id: int
    created_at: int
    period_start: int
    period_end: int
    insight_type: str
    severity: Literal["info", "warning", "critical"]
    title: str
    explanation: str
    recommendation: str
    evidence: dict
    model_name: str


class AIInsightResponse(BaseModel):
    id: int
    created_at: int
    period_start: int
    period_end: int
    insight_type: str
    severity: str
    title: str
    explanation: str
    recommendation: str
    evidence: dict
    model_name: str


class InsightDraft(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    explanation: str = Field(min_length=1, max_length=6000)
    recommendation: str = Field(min_length=1, max_length=2000)
    severity: Literal["info", "warning", "critical"]


def _sample_records(records, maximum=AI_CONTEXT_SAMPLE_LIMIT):
    if len(records) <= maximum:
        return records
    indexes = {
        round(index * (len(records) - 1) / (maximum - 1))
        for index in range(maximum)
    }
    return [records[index] for index in sorted(indexes)]


def _summarize_history(records):
    fields = (
        "cpu_percent",
        "ram_percent",
        "swap_percent",
        "disk_percent",
        "cpu_temp_c",
        "cpu_frequency_mhz",
        "load_avg_1",
        "load_avg_5",
        "load_avg_15",
    )
    summary = {
        "sample_count": len(records),
        "period_start": records[0]["timestamp"] if records else None,
        "period_end": records[-1]["timestamp"] if records else None,
        "metrics": {},
        "samples": [
            {
                key: row.get(key)
                for key in (
                    "timestamp",
                    *fields,
                    "uptime_seconds",
                )
            }
            for row in _sample_records(records)
        ],
    }

    for field in fields:
        values = [
            row[field]
            for row in records
            if row.get(field) is not None
        ]
        if values:
            summary["metrics"][field] = {
                "first": values[0],
                "latest": values[-1],
                "minimum": min(values),
                "maximum": max(values),
                "average": round(sum(values) / len(values), 2),
            }
        else:
            summary["metrics"][field] = "unavailable"
    return summary


def _get_ai_context(hours):
    context_started = time.perf_counter()
    stage_started = time.perf_counter()
    current = collect_metrics()
    logger.info("AI context stage=metrics elapsed=%.3fs", time.perf_counter() - stage_started)

    stage_started = time.perf_counter()
    history = get_history(hours)
    logger.info(
        "AI context stage=metrics_history elapsed=%.3fs records=%d",
        time.perf_counter() - stage_started,
        len(history),
    )

    stage_started = time.perf_counter()
    try:
        containers = get_containers(include_stats=False)
        current_containers = [
            {
                "name": container.get("name"),
                "id": container.get("id"),
                "full_id": container.get("full_id"),
                "image": container.get("image"),
                "current_state": {
                    key: container.get(key)
                    for key in (
                        "status",
                        "health_status",
                        "cpu_percent",
                        "memory_usage_bytes",
                        "restart_count",
                        "exit_code",
                        "oom_killed",
                        "started_at",
                        "finished_at",
                        "error_message",
                    )
                },
            }
            for container in containers[:AI_CONTEXT_CONTAINER_LIMIT]
        ]
        container_data = {
            "available": True,
            "reported_container_count": len(containers),
            "current": current_containers,
        }
    except HTTPException as error:
        container_data = {
            "available": False,
            "reason": error.detail,
            "current": [],
        }

    logger.info(
        "AI context stage=docker_current elapsed=%.3fs containers=%d",
        time.perf_counter() - stage_started,
        len(container_data["current"]),
    )
    stage_started = time.perf_counter()
    container_history = get_container_history(hours)
    logger.info(
        "AI context stage=docker_history elapsed=%.3fs records=%d",
        time.perf_counter() - stage_started,
        len(container_history),
    )
    stage_started = time.perf_counter()
    docker_collection_state = get_docker_event_collection_state()
    docker_events = get_docker_events(hours, limit=AI_CONTEXT_EVENT_LIMIT)
    for event in docker_events:
        error_message = event.get("error_message")
        if error_message and len(error_message) > AI_CONTEXT_TEXT_LIMIT:
            event["error_message"] = (
                error_message[:AI_CONTEXT_TEXT_LIMIT] + "..."
            )
    logger.info(
        "AI context stage=docker_events elapsed=%.3fs records=%d",
        time.perf_counter() - stage_started,
        len(docker_events),
    )
    stage_started = time.perf_counter()
    events = get_events(hours, limit=AI_CONTEXT_EVENT_LIMIT)
    logger.info(
        "AI context stage=monitoring_events elapsed=%.3fs records=%d",
        time.perf_counter() - stage_started,
        len(events),
    )
    for event in events:
        description = event.get("description")
        if description and len(description) > AI_CONTEXT_TEXT_LIMIT:
            event["description"] = (
                description[:AI_CONTEXT_TEXT_LIMIT] + "..."
            )
    context = {
        "period_hours": hours,
        "current_metrics": current,
        "historical_metrics": _summarize_history(history),
        "docker": {
            **container_data,
            "historical_samples": _sample_records(container_history),
            "historical_sample_count": len(container_history),
            "lifecycle_events": docker_events,
            "event_collection": {
                **docker_collection_state,
                "coverage_note": (
                    "Docker event history is only available from "
                    "collection_started_at. Poll failures and Docker daemon "
                    "event retention may leave gaps. Current container state "
                    "and legacy post-event inspections are not proof of "
                    "event-time state."
                ),
            },
        },
        "monitoring_events": events,
        "data_availability": {
            "historical_metrics": (
                "available" if history else "no historical samples in this period"
            ),
            "docker_history": (
                "available" if container_history else "no historical samples available"
            ),
            "docker_lifecycle_events": (
                (
                    "No events were collected in this period; this does not prove "
                    "that no Docker events occurred. History starts at timestamp "
                    f"{docker_collection_state['collection_started_at']}; gaps may exist."
                    if not docker_events
                    else (
                        "Collected events available; history starts at timestamp "
                        f"{docker_collection_state['collection_started_at']}; empty "
                        "results do not prove that no events occurred; gaps may exist."
                    )
                )
            ),
            "monitoring_events": (
                "available" if events else "no monitoring events in this period"
            ),
            "cpu_temperature": (
                "available" if current.get("cpu_temp_c") is not None else "unavailable"
            ),
            "cpu_frequency": (
                "available"
                if current.get("cpu_frequency_mhz") is not None
                else "unavailable"
            ),
        },
    }
    logger.info(
        "AI context complete elapsed=%.3fs serialized_bytes=%d",
        time.perf_counter() - context_started,
        len(json.dumps(context, separators=(",", ":")).encode("utf-8")),
    )
    return context


def _raise_ai_http_error(error):
    if isinstance(error, OllamaUnavailable):
        raise HTTPException(
            status_code=503,
            detail="The local Ollama service is unavailable or timed out.",
        ) from error
    if isinstance(error, OllamaResponseError):
        raise HTTPException(
            status_code=502,
            detail="The local Ollama service returned an invalid response.",
        ) from error
    raise HTTPException(status_code=502, detail="Unable to complete the AI request.") from error


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize database and start background metrics collection."""

    init_db()

    collector_task = asyncio.create_task(metrics_collector())
    docker_collector_task = asyncio.create_task(docker_event_collector())

    try:
        yield
    finally:
        collector_task.cancel()
        docker_collector_task.cancel()

        try:
            await asyncio.gather(
                collector_task,
                docker_collector_task,
                return_exceptions=True,
            )
        except asyncio.CancelledError:
            raise


app = FastAPI(
    title="ServerWatch API",
    lifespan=lifespan,
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://100.110.65.94",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


@app.get("/")
def read_root():
    return {"message": "ServerWatch API is running"}


@app.get("/health")
def health_check():
    return {"status": "ok"}


@app.get("/metrics")
def get_metrics():
    return {
        "hostname": socket.gethostname(),
        "cpu_percent": psutil.cpu_percent(interval=0.5),
        "ram_percent": psutil.virtual_memory().percent,
        "disk_percent": psutil.disk_usage("/").percent,
        "uptime_seconds": int(time.time() - psutil.boot_time()),
    }


@app.get("/metrics/history")
def metrics_history(
    hours: int = Query(default=24, ge=1, le=2160)
):
    """Return historical system measurements."""

    try:
        records = get_history(hours)

        return {
            "hours": hours,
            "count": len(records),
            "metrics": records,
        }

    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail="Unable to retrieve historical metrics",
        ) from error


@app.get("/ai/status", response_model=AIStatusResponse)
async def ai_status():
    return await ai_service.get_status()


@app.post("/ai/chat", response_model=AIChatResponse)
async def ai_chat(request: AIChatRequest):
    context = await asyncio.to_thread(_get_ai_context, request.hours)
    try:
        answer = await ai_service.answer_question(request.message.strip(), context)
    except OllamaError as error:
        _raise_ai_http_error(error)

    return AIChatResponse(
        response=answer,
        model=ai_service.OLLAMA_MODEL,
        generated_at=int(time.time()),
        period_hours=request.hours,
        history_samples=context["historical_metrics"]["sample_count"],
    )


@app.post("/ai/analyze", response_model=AIAnalysisResponse)
async def ai_analyze(request: AIAnalysisRequest):
    context = await asyncio.to_thread(_get_ai_context, request.hours)
    try:
        raw_analysis = await ai_service.generate_analysis(context)
        draft = InsightDraft.model_validate_json(raw_analysis)
    except OllamaError as error:
        _raise_ai_http_error(error)
    except (ValueError, TypeError) as error:
        logger.exception("Generated AI analysis failed API validation")
        raise HTTPException(
            status_code=502,
            detail="Ollama returned an invalid analysis. Please try again.",
        ) from error

    period_end = int(time.time())
    period_start = period_end - request.hours * 3600
    evidence_json = json.dumps(context, separators=(",", ":"))
    insight_id = await asyncio.to_thread(
        insert_insight,
        title=draft.title,
        explanation=draft.explanation,
        recommendation=draft.recommendation,
        insight_type="server_analysis",
        severity=draft.severity,
        period_start=period_start,
        period_end=period_end,
        evidence_json=evidence_json,
        model_name=ai_service.OLLAMA_MODEL,
    )
    return AIAnalysisResponse(
        id=insight_id,
        created_at=period_end,
        period_start=period_start,
        period_end=period_end,
        insight_type="server_analysis",
        severity=draft.severity,
        title=draft.title,
        explanation=draft.explanation,
        recommendation=draft.recommendation,
        evidence=context,
        model_name=ai_service.OLLAMA_MODEL,
    )


@app.get("/ai/insights", response_model=list[AIInsightResponse])
async def ai_insights(limit: int = Query(default=20, ge=1, le=100)):
    rows = await asyncio.to_thread(get_insights, limit)
    result = []
    for row in rows:
        try:
            evidence = json.loads(row["evidence_json"] or "{}")
        except json.JSONDecodeError as error:
            raise HTTPException(
                status_code=500,
                detail="A saved AI insight contains invalid evidence data.",
            ) from error
        result.append({
            **row,
            "period_start": row["period_start"] or 0,
            "period_end": row["period_end"] or 0,
            "insight_type": row["insight_type"] or "server_analysis",
            "severity": row["severity"] or "info",
            "recommendation": row["recommendation"] or "",
            "evidence": evidence,
            "model_name": row["model_name"] or ai_service.OLLAMA_MODEL,
        })
    return result


def _cpu_percent(stats):
    try:
        cpu_stats = stats["cpu_stats"]
        precpu_stats = stats["precpu_stats"]

        cpu_delta = (
            cpu_stats["cpu_usage"]["total_usage"]
            - precpu_stats["cpu_usage"]["total_usage"]
        )

        system_delta = (
            cpu_stats["system_cpu_usage"]
            - precpu_stats["system_cpu_usage"]
        )

        cpu_count = cpu_stats.get("online_cpus") or len(
            cpu_stats["cpu_usage"].get("percpu_usage", [])
        )

    except (KeyError, TypeError):
        return None

    if cpu_delta <= 0 or system_delta <= 0 or cpu_count <= 0:
        return None

    return round(
        (cpu_delta / system_delta) * cpu_count * 100,
        2,
    )


@app.get("/containers")
def get_containers(include_stats=True):
    client = None
    started = time.perf_counter()

    try:
        client = docker.from_env()
        list_started = time.perf_counter()
        containers = client.containers.list(all=True)
        logger.info(
            "Docker API list elapsed=%.3fs containers=%d",
            time.perf_counter() - list_started,
            len(containers),
        )

        result = []
        inspect_seconds = 0.0
        stats_seconds = 0.0

        for container in containers:
            inspect_started = time.perf_counter()
            try:
                container.reload()
            except docker.errors.NotFound:
                continue
            finally:
                inspect_seconds += time.perf_counter() - inspect_started

            attrs = container.attrs
            state = attrs.get("State", {})

            status = state.get("Status") or container.status
            health = state.get("Health", {}).get("Status")

            cpu_percent = None
            memory_usage_bytes = None

            if include_stats and status == "running":
                stats_started = time.perf_counter()
                try:
                    stats = container.stats(stream=False)
                except docker.errors.NotFound:
                    stats = None
                finally:
                    stats_seconds += time.perf_counter() - stats_started

                if stats:
                    cpu_percent = _cpu_percent(stats)
                    memory_usage_bytes = (
                        stats.get("memory_stats", {}).get("usage")
                    )

            result.append(
                {
                    "name": attrs.get("Name", container.name).lstrip("/"),
                    "id": container.short_id,
                    "image": attrs.get("Config", {}).get("Image", ""),
                    "status": status,
                    "health_status": health,
                    "cpu_percent": cpu_percent,
                    "memory_usage_bytes": memory_usage_bytes,
                    "full_id": attrs.get("Id", container.id),
                    "restart_count": attrs.get("RestartCount"),
                    "exit_code": state.get("ExitCode"),
                    "oom_killed": state.get("OOMKilled"),
                    "started_at": state.get("StartedAt"),
                    "finished_at": state.get("FinishedAt"),
                    "error_message": state.get("Error"),
                }
            )

        logger.info(
            "Docker API details elapsed=%.3fs inspect=%.3fs stats=%.3fs "
            "stats_enabled=%s containers=%d",
            time.perf_counter() - started,
            inspect_seconds,
            stats_seconds,
            include_stats,
            len(result),
        )
        return result

    except docker.errors.DockerException as exc:
        logger.exception("Docker API container collection failed")
        raise HTTPException(
            status_code=503,
            detail="Unable to connect to the Docker daemon",
        ) from exc

    finally:
        if client is not None:
            client.close()

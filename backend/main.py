
import asyncio
import json
import logging
import os
import socket
import sqlite3
import time
from contextlib import asynccontextmanager
from typing import Literal
from urllib.parse import urlsplit

import docker
import psutil
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

import ai_service
import hardware_info
import network_monitor
from ai_service import OllamaError, OllamaResponseError, OllamaUnavailable
from database import (
    get_container_history,
    get_docker_event_collection_state,
    get_docker_events,
    get_events,
    get_history,
    get_insights,
    init_db,
    insert_container_metrics,
    insert_insight,
)
from docker_event_collector import docker_event_collector
from metrics_collector import collect_metrics, get_cpu_temperature, metrics_collector


logger = logging.getLogger(__name__)

DEVELOPMENT_CORS_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)
AI_CONTEXT_SAMPLE_LIMIT = 12
AI_CONTEXT_CONTAINER_LIMIT = 20
AI_CONTEXT_EVENT_LIMIT = 12
AI_CONTEXT_TEXT_LIMIT = 300


def _runtime_environment():
    return os.environ.get("SERVERWATCH_ENV", "production").strip().lower()


def _configured_cors_origins():
    configured_origins = os.environ.get("SERVERWATCH_CORS_ORIGINS")
    if configured_origins is None:
        return list(DEVELOPMENT_CORS_ORIGINS) if _runtime_environment() == "development" else []

    origins = []
    for origin in configured_origins.split(","):
        origin = origin.strip().rstrip("/")
        if not origin:
            continue
        try:
            parsed = urlsplit(origin)
            port = parsed.port
        except ValueError as error:
            raise RuntimeError(
                "SERVERWATCH_CORS_ORIGINS must contain valid HTTP(S) origins."
            ) from error
        if (
            origin == "*"
            or parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or not parsed.hostname
            or port == 0
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise RuntimeError(
                "SERVERWATCH_CORS_ORIGINS must contain exact HTTP(S) origins."
            )
        if origin not in origins:
            origins.append(origin)
    return origins


class AIStatusResponse(BaseModel):
    status: Literal["online", "offline", "model_unavailable"]
    reachable: bool
    model: str
    model_available: bool


class AIChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    hours: int = Field(default=24, ge=1, le=168)
    use_rag: bool = True
    provider: Literal["ollama", "azure"] = "ollama"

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
    elapsed_seconds: float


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
    container_history = get_container_history(
        hours,
        samples_per_container=AI_CONTEXT_SAMPLE_LIMIT,
        container_limit=AI_CONTEXT_CONTAINER_LIMIT,
    )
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
            "lifecycle_event_source": "Docker daemon observations",
            "management_actions_supported": False,
            "historical_samples": container_history,
            "historical_sample_count": len(container_history),
            "historical_period": {
                "start": container_history[0]["timestamp"] if container_history else None,
                "end": container_history[-1]["timestamp"] if container_history else None,
                "sampling": "evenly spaced per container across the selected period",
            },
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
                (
                    "available; representative samples are evenly spaced per "
                    "container across the selected period"
                    if container_history
                    else "no historical samples available"
                )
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


def _invalid_ai_response_detail(provider="ollama"):
    if provider == "azure":
        return "Azure OpenAI returned an invalid response."
    return "The local Ollama service returned an invalid response."


def _raise_ai_http_error(error, provider="ollama"):
    if isinstance(error, (OllamaUnavailable, ai_service.AzureUnavailable)):
        if provider == "azure":
            detail = "Azure OpenAI is unavailable or timed out."
        else:
            detail = "The local Ollama service is unavailable or timed out."
        raise HTTPException(
            status_code=503,
            detail=detail,
        ) from error
    if isinstance(error, (OllamaResponseError, ai_service.AzureResponseError)):
        raise HTTPException(
            status_code=502,
            detail=_invalid_ai_response_detail(provider),
        ) from error
    raise HTTPException(status_code=502, detail="Unable to complete the AI request.") from error


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize database and start background metrics collection."""

    init_db()

    collector_task = asyncio.create_task(metrics_collector())
    docker_collector_task = asyncio.create_task(docker_event_collector())
    container_metrics_task = asyncio.create_task(container_metrics_collector())

    try:
        yield
    finally:
        collector_task.cancel()
        docker_collector_task.cancel()
        container_metrics_task.cancel()

        try:
            await asyncio.gather(
                collector_task,
                docker_collector_task,
                container_metrics_task,
                return_exceptions=True,
            )
        except asyncio.CancelledError:
            raise
        finally:
            await ai_service.close_azure_client()


def collect_and_store_container_metrics():
    containers = get_containers(include_stats=True)
    insert_container_metrics(containers)


async def container_metrics_collector():
    """Persist one read-only Docker resource sample about once per minute."""
    while True:
        try:
            await asyncio.to_thread(collect_and_store_container_metrics)
        except Exception:
            logger.exception("Docker container metrics collection failed")
        await asyncio.sleep(60)


app = FastAPI(
    title="ServerWatch API",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_configured_cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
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


@app.get("/hardware")
def get_hardware():
    hardware = hardware_info.collect_hardware_info()
    hardware["cpu"]["temperature_c"] = get_cpu_temperature()
    return hardware


@app.get("/network")
def get_network():
    snapshot = network_monitor.collect_network_snapshot()
    try:
        interface_addresses = psutil.net_if_addrs()
    except (OSError, psutil.Error):
        interface_addresses = {}

    for interface in snapshot["interfaces"]:
        addresses = interface_addresses.get(interface["name"], [])
        interface["ip_addresses"] = [
            address.address
            for address in addresses
            if address.family in (socket.AF_INET, socket.AF_INET6)
            and address.address
        ]

    return snapshot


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
async def ai_status(provider: Literal["ollama", "azure"] = "ollama"):
    return await ai_service.get_provider_status(provider)


@app.post("/ai/chat", response_model=AIChatResponse)
async def ai_chat(request: AIChatRequest):
    request_started = time.perf_counter()
    context = await asyncio.to_thread(_get_ai_context, request.hours)
    try:
        if request.provider == "ollama":
            answer = await ai_service.answer_question(
                request.message.strip(),
                context,
                use_rag=request.use_rag,
            )
        else:
            answer = await ai_service.answer_question_with_provider(
                request.message.strip(),
                context,
                use_rag=request.use_rag,
                provider=request.provider,
            )
    except (OllamaError, ai_service.AzureError) as error:
        _raise_ai_http_error(error, request.provider)

    return AIChatResponse(
        response=answer,
        model=ai_service.model_for_provider(request.provider),
        generated_at=int(time.time()),
        period_hours=request.hours,
        history_samples=context["historical_metrics"]["sample_count"],
        elapsed_seconds=round(time.perf_counter() - request_started, 3),
    )


@app.post("/ai/chat/stream")
async def ai_chat_stream(request: AIChatRequest):
    request_started = time.perf_counter()
    context = await asyncio.to_thread(_get_ai_context, request.hours)

    async def stream_events():
        try:
            if request.provider == "ollama":
                stream = ai_service.stream_answer_question(
                    request.message,
                    context,
                    use_rag=request.use_rag,
                )
            else:
                stream = ai_service.stream_answer_question_with_provider(
                    request.message,
                    context,
                    use_rag=request.use_rag,
                    provider=request.provider,
                )
            async for content in stream:
                yield json.dumps(
                    {"type": "token", "content": content},
                    separators=(",", ":"),
                ) + "\n"
        except ai_service.AzureUnavailable:
            yield json.dumps({
                "type": "error",
                "detail": "Azure OpenAI is unavailable or timed out.",
            }) + "\n"
        except ai_service.AzureResponseError:
            yield json.dumps({
                "type": "error",
                "detail": _invalid_ai_response_detail("azure"),
            }) + "\n"
        except OllamaUnavailable:
            yield json.dumps({
                "type": "error",
                "detail": "The local Ollama service is unavailable or timed out.",
            }) + "\n"
        except OllamaResponseError:
            yield json.dumps({
                "type": "error",
                "detail": _invalid_ai_response_detail(),
            }) + "\n"
        except OllamaError:
            yield json.dumps({
                "type": "error",
                "detail": _invalid_ai_response_detail(),
            }) + "\n"
        else:
            yield json.dumps({
                "type": "done",
                "elapsed_seconds": round(time.perf_counter() - request_started, 3),
            }, separators=(",", ":")) + "\n"

    return StreamingResponse(
        stream_events(),
        media_type="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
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


def _network_byte_totals(stats):
    networks = stats.get("networks")
    if not isinstance(networks, dict):
        return None, None

    def total(field):
        values = [
            network[field]
            for network in networks.values()
            if isinstance(network, dict)
            and isinstance(network.get(field), int)
            and not isinstance(network.get(field), bool)
        ]
        return sum(values) if values else None

    return total("rx_bytes"), total("tx_bytes")


def _image_reference_parts(reference):
    if not reference:
        return None, None, None

    image, separator, digest = reference.partition("@")
    final_component = image.rsplit("/", 1)[-1]
    if ":" in final_component:
        image_name, tag = image.rsplit(":", 1)
    else:
        image_name, tag = image, None

    return image_name, tag, digest if separator else None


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
            if include_stats:
                inspect_started = time.perf_counter()
                try:
                    container.reload()
                except docker.errors.NotFound:
                    continue
                finally:
                    inspect_seconds += time.perf_counter() - inspect_started

            attrs = container.attrs
            state_value = attrs.get("State")
            state = state_value if isinstance(state_value, dict) else {}
            config = attrs.get("Config")
            config = config if isinstance(config, dict) else {}

            status = (
                state.get("Status")
                or (state_value if isinstance(state_value, str) else None)
                or attrs.get("Status")
                or container.status
            )
            health_state = state.get("Health")
            health = (
                health_state.get("Status")
                if isinstance(health_state, dict)
                else None
            )

            cpu_percent = None
            memory_usage_bytes = None
            host_config = attrs.get("HostConfig")
            host_config = host_config if isinstance(host_config, dict) else {}
            configured_memory_limit = host_config.get("Memory")
            memory_limit_configured = (
                isinstance(configured_memory_limit, int)
                and not isinstance(configured_memory_limit, bool)
            )
            memory_limit_bytes = (
                configured_memory_limit
                if memory_limit_configured and configured_memory_limit > 0
                else None
            )
            network_received_bytes = None
            network_transmitted_bytes = None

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
                    memory_stats = stats.get("memory_stats", {})
                    if isinstance(memory_stats, dict):
                        memory_usage_bytes = memory_stats.get("usage")
                    (
                        network_received_bytes,
                        network_transmitted_bytes,
                    ) = _network_byte_totals(stats)

            result.append(
                {
                    "name": (
                        attrs.get("Name")
                        or next(iter(attrs.get("Names") or []), None)
                        or container.name
                    ).lstrip("/"),
                    "id": container.short_id,
                    "image": config.get("Image") or attrs.get("Image") or "",
                    "status": status,
                    "health_status": health,
                    "cpu_percent": cpu_percent,
                    "memory_usage_bytes": memory_usage_bytes,
                    "memory_limit_bytes": memory_limit_bytes,
                    "memory_limit_configured": (
                        configured_memory_limit > 0
                        if memory_limit_configured
                        else None
                    ),
                    "network_received_bytes": network_received_bytes,
                    "network_transmitted_bytes": network_transmitted_bytes,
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


@app.get("/containers/{container_id}/details")
def get_container_details(container_id: str):
    client = None
    try:
        client = docker.from_env()
        container = client.containers.get(container_id)
        container.reload()
        attrs = container.attrs
        config = attrs.get("Config") or {}
        state = attrs.get("State") or {}
        health_check = config.get("Healthcheck") or {}
        health_test = health_check.get("Test") or []
        health_check_configured = bool(
            health_test
            and isinstance(health_test, list)
            and health_test[0] != "NONE"
        )
        image_reference = config.get("Image")
        image_name, image_tag, image_digest = _image_reference_parts(image_reference)

        network_settings = attrs.get("NetworkSettings") or {}
        attached_networks = network_settings.get("Networks") or {}
        networks = [
            {
                "name": name,
                "ip_address": network.get("IPAddress") or None,
                "gateway": network.get("Gateway") or None,
            }
            for name, network in attached_networks.items()
            if isinstance(network, dict)
        ]
        ip_address = network_settings.get("IPAddress") or next(
            (network["ip_address"] for network in networks if network["ip_address"]),
            None,
        )

        published_ports = []
        for container_port, bindings in (network_settings.get("Ports") or {}).items():
            for binding in bindings or []:
                if isinstance(binding, dict):
                    published_ports.append(
                        {
                            "container_port": container_port,
                            "host_ip": binding.get("HostIp") or None,
                            "host_port": binding.get("HostPort") or None,
                        }
                    )

        mounts = [
            {
                "type": mount.get("Type") or None,
                "source": mount.get("Source") or None,
                "destination": mount.get("Destination") or None,
                "read_write": mount.get("RW"),
                "mode": mount.get("Mode") or None,
            }
            for mount in (attrs.get("Mounts") or [])
            if isinstance(mount, dict)
        ]

        health_state = state.get("Health")
        if not isinstance(health_state, dict):
            health_state = {}
        health_checks = [
            {
                "started_at": check.get("Start") or None,
                "completed_at": check.get("End") or None,
                "exit_code": check.get("ExitCode"),
            }
            for check in (health_state.get("Log") or [])[-3:]
            if isinstance(check, dict)
        ]

        events = []
        events_available = True
        event_collection_started_at = None
        try:
            recorded_events = get_docker_events(
                hours=24,
                limit=20,
                container_id=attrs.get("Id", container.id),
            )
            events = [
                {
                    "timestamp": event.get("timestamp"),
                    "event_type": event.get("event_type"),
                }
                for event in recorded_events
            ]
            collection_state = get_docker_event_collection_state()
            event_collection_started_at = collection_state.get(
                "collection_started_at"
            )
        except sqlite3.Error:
            logger.exception("Unable to read recorded Docker events")
            events_available = False

        current_status = state.get("Status") or container.status
        return {
            "container_id": attrs.get("Id", container.id),
            "name": (attrs.get("Name") or container.name).lstrip("/"),
            "image": image_reference,
            "image_name": image_name,
            "image_tag": image_tag,
            "image_digest": image_digest,
            "created_at": attrs.get("Created") or None,
            "started_at": state.get("StartedAt") or None,
            "finished_at": state.get("FinishedAt") or None,
            "status": current_status,
            "exit_code": (
                state.get("ExitCode")
                if current_status in {"exited", "dead"}
                else None
            ),
            "error_message": state.get("Error") or None,
            "restart_count": attrs.get("RestartCount"),
            "health_status": health_state.get("Status"),
            "health_check": {
                "configured": health_check_configured,
                "interval_ns": health_check.get("Interval") if health_check_configured else None,
                "timeout_ns": health_check.get("Timeout") if health_check_configured else None,
                "retries": health_check.get("Retries") if health_check_configured else None,
                "start_period_ns": health_check.get("StartPeriod") if health_check_configured else None,
                "recent_checks": health_checks,
            },
            "resource_usage": {
                "cpu_percent": None,
                "memory_usage_bytes": None,
                "memory_limit_bytes": None,
                "network_received_bytes": None,
                "network_transmitted_bytes": None,
                "writable_layer_size_bytes": attrs.get("SizeRw"),
            },
            "network": {
                "ip_address": ip_address,
                "mode": (attrs.get("HostConfig") or {}).get("NetworkMode") or None,
                "networks": networks,
                "published_ports": published_ports,
            },
            "mounts": mounts,
            "events": events,
            "events_available": events_available,
            "event_collection_started_at": event_collection_started_at,
        }

    except docker.errors.NotFound as exc:
        raise HTTPException(
            status_code=404,
            detail="Container no longer exists",
        ) from exc
    except docker.errors.DockerException as exc:
        logger.exception("Docker API container detail request failed")
        raise HTTPException(
            status_code=503,
            detail="Unable to retrieve container details from Docker",
        ) from exc
    finally:
        if client is not None:
            client.close()

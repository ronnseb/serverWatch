import asyncio
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.error import URLError

from fastapi import HTTPException
from pydantic import ValidationError

import ai_service
import database
import docker_event_collector
import main


class OllamaServiceTests(unittest.TestCase):
    def test_status_reports_model_available(self):
        with patch.object(
            ai_service,
            "_request_json",
            return_value={"models": [{"name": "qwen2.5:3b"}]},
        ):
            result = asyncio.run(ai_service.get_status())

        self.assertEqual(result["status"], "online")
        self.assertTrue(result["model_available"])

    def test_status_distinguishes_missing_model(self):
        with patch.object(
            ai_service,
            "_request_json",
            return_value={"models": [{"name": "other:latest"}]},
        ):
            result = asyncio.run(ai_service.get_status())

        self.assertEqual(result["status"], "model_unavailable")
        self.assertTrue(result["reachable"])
        self.assertFalse(result["model_available"])

    def test_status_reports_connection_failure(self):
        with patch.object(
            ai_service,
            "_request_json",
            side_effect=ai_service.OllamaUnavailable("offline"),
        ):
            result = asyncio.run(ai_service.get_status())

        self.assertEqual(result["status"], "offline")
        self.assertFalse(result["reachable"])

    def test_connection_errors_are_normalized(self):
        with patch.object(ai_service, "urlopen", side_effect=URLError("refused")):
            with self.assertRaises(ai_service.OllamaUnavailable):
                ai_service._request_json("/api/tags")

    def test_analysis_uses_json_mode_and_bounded_generation_options(self):
        response = {
            "message": {
                "content": (
                    '{"title":"Stable","explanation":"Observed data is stable.",'
                    '"recommendation":"Continue monitoring.","severity":"info"}'
                )
            }
        }
        with patch.object(ai_service, "_request_json", return_value=response) as request:
            asyncio.run(ai_service.generate_analysis({"cpu_percent": 20}))

        payload = request.call_args.args[1]
        self.assertEqual(payload["format"], "json")
        self.assertEqual(payload["model"], "qwen2.5:3b")
        self.assertEqual(payload["options"]["num_ctx"], 4096)
        self.assertEqual(payload["keep_alive"], "10m")

    def test_analysis_retries_invalid_json_schema_once(self):
        with patch.object(
            ai_service,
            "_generate",
            new=AsyncMock(side_effect=[
                '{"title":"Incomplete"}',
                '{"title":"Stable","explanation":"Observed data is stable.",'
                '"recommendation":"Continue monitoring.","severity":"info"}',
            ]),
        ) as generate:
            response = asyncio.run(ai_service.generate_analysis({"cpu_percent": 20}))

        parsed = json.loads(response)
        self.assertEqual(parsed["severity"], "info")
        self.assertEqual(generate.await_count, 2)

    def test_analysis_rejects_invalid_severity_after_one_retry(self):
        with patch.object(
            ai_service,
            "_generate",
            new=AsyncMock(return_value=(
                '{"title":"Stable","explanation":"Observed data is stable.",'
                '"recommendation":"Continue monitoring.","severity":"urgent"}'
            )),
        ) as generate:
            with self.assertRaises(ai_service.OllamaResponseError):
                asyncio.run(ai_service.generate_analysis({"cpu_percent": 20}))

        self.assertEqual(generate.await_count, 2)


class DockerEventCollectorTests(unittest.TestCase):
    def test_event_record_uses_event_time_and_actor_attributes_only(self):
        result = docker_event_collector._event_record({
            "time": 1735689660,
            "timeNano": 1735689660000000123,
            "Type": "container",
            "Action": "die",
            "Actor": {
                "ID": "container-id",
                "Attributes": {
                    "name": "worker",
                    "exitCode": "137",
                },
            },
        })

        self.assertEqual(result["timestamp"], 1735689660)
        self.assertEqual(result["event_time_nanoseconds"], 1735689660000000123)
        self.assertEqual(result["event_type"], "die")
        self.assertEqual(result["container_name"], "worker")
        self.assertEqual(json.loads(result["actor_attributes_json"])["exitCode"], "137")
        self.assertNotIn("exit_code", result)
        self.assertNotIn("status", result)
        self.assertNotIn("restart_count", result)

    def test_collection_does_not_inspect_container_per_event(self):
        event = {
            "Type": "container",
            "Action": "start",
            "time": 100,
            "timeNano": 100000000123,
            "Actor": {"ID": "worker", "Attributes": {"name": "worker"}},
        }

        class FakeClient:
            def __init__(self):
                self.closed = False

            def events(self, **kwargs):
                self.poll_window = kwargs
                return iter([event])

            def close(self):
                self.closed = True

        client = FakeClient()
        with (
            patch.object(docker_event_collector.docker, "from_env", return_value=client),
            patch.object(docker_event_collector, "insert_docker_event", return_value=True) as save,
        ):
            count = docker_event_collector._collect_events(90, 110)

        self.assertEqual(count, 1)
        self.assertEqual(client.poll_window, {"since": 90, "until": 110, "decode": True})
        self.assertTrue(client.closed)
        self.assertEqual(save.call_args.args[0]["event_type"], "start")

    def test_poller_retries_failed_window_and_replays_overlap(self):
        async def run_collector():
            with (
                patch.object(
                    docker_event_collector,
                    "get_docker_event_collection_state",
                    return_value={
                        "collection_started_at": 100,
                        "last_success_at": 200,
                        "last_error_at": None,
                        "last_error": None,
                    },
                ),
                patch.object(
                    docker_event_collector,
                    "_run_poll_in_thread",
                    new=AsyncMock(side_effect=[
                        RuntimeError("daemon unavailable"),
                        1,
                        asyncio.CancelledError(),
                    ]),
                ) as poll,
                patch.object(
                    docker_event_collector,
                    "record_docker_event_poll_failure",
                ) as record_failure,
                patch.object(
                    docker_event_collector,
                    "record_docker_event_poll_success",
                ) as record_success,
                patch.object(
                    docker_event_collector.asyncio,
                    "sleep",
                    new=AsyncMock(side_effect=[None, None]),
                ),
                patch.object(docker_event_collector.time, "time", return_value=300),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await docker_event_collector.docker_event_collector()

            self.assertEqual(poll.call_args_list[0].args, (195, 300))
            self.assertEqual(poll.call_args_list[1].args, (195, 300))
            self.assertEqual(poll.call_args_list[2].args, (295, 300))
            record_failure.assert_called_once()
            record_success.assert_called_once_with(300)

        asyncio.run(run_collector())

    def test_cancellation_waits_for_active_poll_thread(self):
        async def run():
            started = threading.Event()

            def poll(_since, _until, control):
                started.set()
                control.wait_for_shutdown()
                return 0

            with patch.object(docker_event_collector, "_collect_events", new=poll):
                task = asyncio.create_task(
                    docker_event_collector._run_poll_in_thread(100, 101)
                )
                await asyncio.to_thread(started.wait)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        asyncio.run(run())


class AIEndpointTests(unittest.TestCase):
    def setUp(self):
        self.context = {
            "period_hours": 24,
            "current_metrics": {"cpu_percent": 37.5},
            "historical_metrics": {
                "sample_count": 0,
                "metrics": {},
                "samples": [],
            },
            "docker": {"available": False, "reason": "Docker unavailable"},
            "monitoring_events": [],
            "data_availability": {
                "historical_metrics": "no historical samples in this period",
            },
        }

    def test_analysis_uses_real_context_and_saves_insight(self):
        raw = json.dumps({
            "title": "Server operating normally",
            "explanation": "Observed CPU usage is 37.5%. Historical metrics are unavailable.",
            "recommendation": "Continue monitoring resource usage.",
            "severity": "info",
        })
        with (
            patch.object(main, "_get_ai_context", return_value=self.context),
            patch.object(ai_service, "generate_analysis", new=AsyncMock(return_value=raw)),
            patch.object(main, "insert_insight", return_value=42) as save_insight,
        ):
            result = asyncio.run(main.ai_analyze(main.AIAnalysisRequest(hours=24)))

        self.assertEqual(result.id, 42)
        self.assertEqual(result.model_name, "qwen2.5:3b")
        self.assertEqual(result.evidence, self.context)
        self.assertEqual(result.severity, "info")
        self.assertEqual(save_insight.call_args.kwargs["insight_type"], "server_analysis")
        self.assertEqual(save_insight.call_args.kwargs["evidence_json"], json.dumps(
            self.context, separators=(",", ":")
        ))

    def test_ai_context_includes_docker_lifecycle_events_without_stats(self):
        docker_event = {
            "event_type": "die",
            "container_name": "worker",
            "status": "exited",
            "exit_code": 137,
            "restart_count": 3,
            "oom_killed": 1,
        }
        with (
            patch.object(main, "collect_metrics", return_value={"cpu_percent": 20}),
            patch.object(main, "get_history", return_value=[]),
            patch.object(
                main,
                "get_containers",
                return_value=[{
                    "name": "worker",
                    "id": "worker-id",
                    "status": "running",
                    "restart_count": 2,
                }],
            ) as containers,
            patch.object(main, "get_container_history", return_value=[]),
            patch.object(
                main,
                "get_docker_event_collection_state",
                return_value={
                    "collection_started_at": 100,
                    "last_success_at": 200,
                    "last_error_at": None,
                    "last_error": None,
                },
            ),
            patch.object(main, "get_docker_events", return_value=[docker_event]),
            patch.object(main, "get_events", return_value=[]),
        ):
            context = main._get_ai_context(24)

        self.assertEqual(context["docker"]["lifecycle_events"], [docker_event])
        self.assertEqual(
            context["docker"]["current"][0]["current_state"]["status"],
            "running",
        )
        self.assertNotIn("status", context["docker"]["current"][0])
        self.assertEqual(context["docker"]["event_collection"]["collection_started_at"], 100)
        self.assertIn(
            "do not prove",
            context["data_availability"]["docker_lifecycle_events"],
        )
        containers.assert_called_once_with(include_stats=False)

    def test_chat_supplies_explicit_missing_history_to_model(self):
        with (
            patch.object(main, "_get_ai_context", return_value=self.context),
            patch.object(
                ai_service,
                "answer_question",
                new=AsyncMock(return_value="Historical metrics are unavailable."),
            ) as answer,
        ):
            result = asyncio.run(main.ai_chat(
                main.AIChatRequest(message="How has RAM changed?", hours=24)
            ))

        self.assertIn(
            "no historical samples",
            answer.call_args.args[1]["data_availability"]["historical_metrics"],
        )
        self.assertEqual(result.response, "Historical metrics are unavailable.")
        self.assertEqual(result.history_samples, 0)

    def test_chat_returns_service_unavailable_when_ollama_is_offline(self):
        with (
            patch.object(main, "_get_ai_context", return_value=self.context),
            patch.object(
                ai_service,
                "answer_question",
                new=AsyncMock(side_effect=ai_service.OllamaUnavailable("offline")),
            ),
        ):
            with self.assertRaises(HTTPException) as error:
                asyncio.run(main.ai_chat(
                    main.AIChatRequest(message="Is the server healthy?")
                ))

        self.assertEqual(error.exception.status_code, 503)

    def test_chat_rejects_empty_or_oversized_messages(self):
        with self.assertRaises(ValidationError):
            main.AIChatRequest(message="")
        with self.assertRaises(ValidationError):
            main.AIChatRequest(message="   ")
        with self.assertRaises(ValidationError):
            main.AIChatRequest(message="x" * 1001)

    def test_insights_endpoint_decodes_saved_evidence(self):
        saved = {
            "id": 8,
            "created_at": 200,
            "period_start": 100,
            "period_end": 200,
            "insight_type": "server_analysis",
            "severity": "info",
            "title": "Stable metrics",
            "explanation": "No unusual changes observed.",
            "recommendation": "Continue monitoring.",
            "evidence_json": '{"cpu_percent": 20}',
            "model_name": "qwen2.5:3b",
        }
        with patch.object(main, "get_insights", return_value=[saved]):
            result = asyncio.run(main.ai_insights(limit=10))

        self.assertEqual(result[0]["id"], 8)
        self.assertEqual(result[0]["evidence"], {"cpu_percent": 20})


class InsightDatabaseTests(unittest.TestCase):
    def test_generated_insight_is_saved_and_read_from_existing_table(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(database, "DB_PATH", Path(directory) / "serverwatch.db"):
                database.init_db()
                insight_id = database.insert_insight(
                    title="Disk usage is stable",
                    explanation="Observed disk usage remained stable.",
                    recommendation="Continue monitoring.",
                    insight_type="server_analysis",
                    severity="info",
                    period_start=100,
                    period_end=200,
                    evidence_json='{"disk_percent": 50}',
                    model_name="qwen2.5:3b",
                )
                rows = database.get_insights()

        self.assertEqual(rows[0]["id"], insight_id)
        self.assertEqual(rows[0]["model_name"], "qwen2.5:3b")
        self.assertEqual(rows[0]["evidence_json"], '{"disk_percent": 50}')

    def test_docker_event_is_saved_without_changing_existing_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(database, "DB_PATH", Path(directory) / "serverwatch.db"):
                database.init_db()
                database.insert_docker_event({
                    "event_key": "1735689660000000000:container-id:die",
                    "timestamp": int(time.time()),
                    "event_time_nanoseconds": 1735689660000000000,
                    "event_type": "die",
                    "container_id": "container-id",
                    "container_name": "worker",
                    "actor_attributes_json": '{"name":"worker"}',
                })
                duplicate_inserted = database.insert_docker_event({
                    "event_key": "1735689660000000000:container-id:die",
                    "timestamp": int(time.time()),
                    "event_time_nanoseconds": 1735689660000000000,
                    "event_type": "die",
                    "container_id": "container-id",
                    "container_name": "worker",
                    "actor_attributes_json": '{"name":"worker"}',
                })
                rows = database.get_docker_events()

        self.assertEqual(rows[0]["event_type"], "die")
        self.assertEqual(rows[0]["event_attributes"], {"name": "worker"})
        self.assertFalse(duplicate_inserted)

    def test_legacy_inspection_data_is_retained_and_labeled(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "serverwatch.db"
            with patch.object(database, "DB_PATH", path):
                with database.get_connection() as conn:
                    conn.execute("""
                        CREATE TABLE docker_events (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            event_key TEXT NOT NULL UNIQUE,
                            timestamp INTEGER NOT NULL,
                            event_type TEXT NOT NULL,
                            container_id TEXT,
                            container_name TEXT,
                            status TEXT,
                            exit_code INTEGER,
                            restart_count INTEGER,
                            oom_killed INTEGER,
                            started_at TEXT,
                            finished_at TEXT,
                            error_message TEXT,
                            actor_attributes_json TEXT
                        )
                    """)
                    conn.execute("""
                        INSERT INTO docker_events (
                            event_key, timestamp, event_type, container_id,
                            container_name, status, exit_code, restart_count
                        )
                        VALUES ('old:worker:die', ?, 'die', 'worker', 'worker',
                                'exited', 137, 2)
                    """, (int(time.time()),))

                database.init_db()
                rows = database.get_docker_events()

        inspection = rows[0]["legacy_post_event_inspection"]
        self.assertEqual(inspection["source"], "post-event container inspection")
        self.assertIsNone(inspection["inspection_time"])
        self.assertEqual(inspection["state"]["exit_code"], 137)

    def test_collection_window_persists_across_restarts(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(database, "DB_PATH", Path(directory) / "serverwatch.db"):
                database.init_db()
                first = database.get_docker_event_collection_state()
                database.record_docker_event_poll_success(200)
                database.record_docker_event_poll_failure(
                    "temporary daemon error",
                    failed_at=201,
                )
                later = database.get_docker_event_collection_state()

        self.assertEqual(first["collection_started_at"], later["collection_started_at"])
        self.assertEqual(later["last_success_at"], 200)
        self.assertEqual(later["last_error"], "temporary daemon error")


if __name__ == "__main__":
    unittest.main()

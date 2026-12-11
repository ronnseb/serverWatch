import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException
from pydantic import ValidationError

import ai_service
import database
import docker_event_collector
import main


class OllamaServiceTests(unittest.TestCase):
    def setUp(self):
        self.retrieve_incident_context = AsyncMock(return_value=[])
        self.incident_context_patch = patch.object(
            ai_service,
            "_retrieve_incident_context",
            new=self.retrieve_incident_context,
        )
        self.incident_context_patch.start()
        self.addCleanup(self.incident_context_patch.stop)

    def test_remote_plain_http_ollama_endpoint_is_rejected(self):
        with patch.dict(
            os.environ,
            {"OLLAMA_BASE_URL": "http://192.0.2.10:11434"},
        ):
            with self.assertRaises(RuntimeError):
                ai_service._configured_ollama_base_url()

        with patch.dict(
            os.environ,
            {"OLLAMA_BASE_URL": "https://ollama.example:11434"},
        ):
            self.assertEqual(
                ai_service._configured_ollama_base_url(),
                "https://ollama.example:11434",
            )

    def test_status_reports_model_available(self):
        with patch.object(
            ai_service,
            "_request_json",
            new=AsyncMock(return_value={"models": [{"name": "qwen2.5:3b"}]}),
        ):
            result = asyncio.run(ai_service.get_status())

        self.assertEqual(result["status"], "online")
        self.assertTrue(result["model_available"])

    def test_status_distinguishes_missing_model(self):
        with patch.object(
            ai_service,
            "_request_json",
            new=AsyncMock(return_value={"models": [{"name": "other:latest"}]}),
        ):
            result = asyncio.run(ai_service.get_status())

        self.assertEqual(result["status"], "model_unavailable")
        self.assertTrue(result["reachable"])
        self.assertFalse(result["model_available"])

    def test_status_reports_connection_failure(self):
        with patch.object(
            ai_service,
            "_request_json",
            new=AsyncMock(side_effect=ai_service.OllamaUnavailable("offline")),
        ):
            result = asyncio.run(ai_service.get_status())

        self.assertEqual(result["status"], "offline")
        self.assertFalse(result["reachable"])

    def test_connection_errors_are_normalized(self):
        def fail_connection(request):
            raise httpx.ConnectError("refused", request=request)

        transport = httpx.MockTransport(fail_connection)

        async def request():
            return await ai_service._request_json("/api/tags")

        with patch.object(
            ai_service,
            "_new_client",
            side_effect=lambda timeout: httpx.AsyncClient(
                transport=transport,
                timeout=timeout,
            ),
        ):
            with self.assertRaises(ai_service.OllamaUnavailable):
                asyncio.run(request())

    def test_http_errors_log_ollama_error_detail(self):
        transport = httpx.MockTransport(
            lambda _request: httpx.Response(
                400,
                json={"error": "structured output schema is unsupported"},
            )
        )

        async def request():
            return await ai_service._request_json(
                "/api/chat",
                {"format": ai_service.ANSWER_RESPONSE_SCHEMA},
            )

        with patch.object(
            ai_service,
            "_new_client",
            side_effect=lambda timeout: httpx.AsyncClient(
                transport=transport,
                timeout=timeout,
            ),
        ):
            with self.assertLogs(ai_service.logger, level="WARNING") as logs:
                with self.assertRaises(ai_service.OllamaResponseError):
                    asyncio.run(request())

        self.assertIn("HTTP 400", logs.output[0])
        self.assertIn("structured output schema is unsupported", logs.output[0])

    def test_chat_stream_yields_ollama_tokens_and_requests_streaming(self):
        class FakeStream(httpx.AsyncByteStream):
            def __init__(self, chunks):
                self.chunks = iter(chunks)
                self.closed = False

            async def __aiter__(self):
                for chunk in self.chunks:
                    yield chunk

            async def aclose(self):
                self.closed = True

        answer_json = json.dumps({
            "recorded_facts": "Docker recorded a stop for worker.",
            "unknowns": "Cause unknown from available data.",
            "next_step": "Review logs from before the stop.",
        })
        fake_stream = FakeStream([
            (
                json.dumps({
                    "message": {"content": answer_json[:45]},
                    "done": False,
                }) + "\n"
            ).encode(),
            (
                json.dumps({
                    "message": {"content": answer_json[45:]},
                    "done": False,
                }) + "\n"
            ).encode(),
            b'{"done":true,"eval_count":2}\n',
        ])
        incident_context = [{
            "source": "docker",
            "record_id": 12,
            "text": "A previous container exit was observed.",
        }]
        self.retrieve_incident_context.return_value = incident_context
        requests = []
        transport = httpx.MockTransport(
            lambda request: (
                requests.append(request)
                or httpx.Response(200, stream=fake_stream)
            )
        )

        async def collect():
            return [
                token
                async for token in ai_service.stream_answer_question(
                    "How is the server?",
                    {"cpu_percent": 20},
                )
            ]

        with patch.object(
            ai_service,
            "_new_client",
            side_effect=lambda timeout: httpx.AsyncClient(
                transport=transport,
                timeout=timeout,
            ),
        ):
            tokens = asyncio.run(collect())

        payload = json.loads(requests[0].content)
        self.assertTrue(payload["stream"])
        self.assertEqual(
            payload["options"]["num_predict"],
            ai_service.MAX_ANSWER_TOKENS,
        )
        self.assertEqual(payload["format"], ai_service.ANSWER_RESPONSE_SCHEMA)
        self.assertIn(
            incident_context[0]["text"],
            payload["messages"][1]["content"],
        )
        self.assertEqual(
            tokens,
            [
                "Recorded facts: Docker recorded a stop for worker.\n"
                "What cannot be determined: Cause unknown from available data.\n"
                "Next step: Review logs from before the stop."
            ],
        )
        self.assertTrue(fake_stream.closed)

    def test_chat_stream_validation_failure_includes_system_fallback(self):
        class FakeStream(httpx.AsyncByteStream):
            def __init__(self, chunks):
                self.chunks = iter(chunks)
                self.closed = False

            async def __aiter__(self):
                for chunk in self.chunks:
                    yield chunk

            async def aclose(self):
                self.closed = True

        invalid_answer = json.dumps({
            "recorded_facts": "A stop event was recorded.",
            "unknowns": "Cause unknown from available data",
            "next_step": "Review logs before the",
        })
        fake_stream = FakeStream([
            (
                json.dumps({
                    "message": {"content": invalid_answer},
                    "done": False,
                }) + "\n"
            ).encode(),
            b'{"done":true,"eval_count":10}\n',
        ])
        transport = httpx.MockTransport(
            lambda _request: httpx.Response(200, stream=fake_stream)
        )

        async def consume():
            return [
                answer
                async for answer in ai_service.stream_answer_question(
                    "Why did it stop?",
                    {},
                )
            ]

        with (
            patch.object(
                ai_service,
                "_new_client",
                side_effect=lambda timeout: httpx.AsyncClient(
                    transport=transport,
                    timeout=timeout,
                ),
            ),
            self.assertLogs(ai_service.logger, level="WARNING"),
            self.assertRaises(ai_service.OllamaResponseError) as error,
        ):
            asyncio.run(consume())

        self.assertIn(
            "System-generated fallback:",
            error.exception.fallback_detail,
        )
        self.assertTrue(fake_stream.closed)
        self.assertFalse(ai_service._inference_lock.locked())

    def test_chat_stream_cancellation_closes_response_and_releases_lock(self):
        class HangingStream(httpx.AsyncByteStream):
            def __init__(self):
                self.closed = False
                self.chunk_read = asyncio.Event()

            async def __aiter__(self):
                self.chunk_read.set()
                yield (
                    json.dumps({
                        "message": {
                            "content": '{"recorded_facts":"partial",',
                        },
                        "done": False,
                    }) + "\n"
                ).encode()
                await asyncio.Event().wait()

            async def aclose(self):
                self.closed = True
                self.lock_was_held_on_close = ai_service._inference_lock.locked()

        fake_stream = HangingStream()
        transport = httpx.MockTransport(
            lambda _request: httpx.Response(200, stream=fake_stream)
        )

        emitted = []

        async def consume_until_cancelled():
            async for answer in ai_service.stream_answer_question("question", {}):
                emitted.append(answer)

        async def cancel_after_first_chunk():
            task = asyncio.create_task(consume_until_cancelled())
            await fake_stream.chunk_read.wait()
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with patch.object(
            ai_service,
            "_new_client",
            side_effect=lambda timeout: httpx.AsyncClient(
                transport=transport,
                timeout=timeout,
            ),
        ):
            asyncio.run(cancel_after_first_chunk())

        self.assertEqual(emitted, [])
        self.assertTrue(fake_stream.closed)
        self.assertTrue(fake_stream.lock_was_held_on_close)
        self.assertFalse(ai_service._inference_lock.locked())

    def test_chat_stream_timeout_closes_response_and_releases_lock(self):
        class SlowStream(httpx.AsyncByteStream):
            def __init__(self):
                self.closed = False

            async def __aiter__(self):
                await asyncio.sleep(0.1)
                yield b'{"message":{"content":"late"},"done":false}\n'

            async def aclose(self):
                self.closed = True

        fake_stream = SlowStream()
        transport = httpx.MockTransport(
            lambda _request: httpx.Response(200, stream=fake_stream)
        )

        async def read_first_token():
            stream = ai_service.stream_answer_question("question", {})
            return await anext(stream)

        with (
            patch.object(ai_service, "OLLAMA_TIMEOUT_SECONDS", 0.01),
            patch.object(
                ai_service,
                "_new_client",
                side_effect=lambda timeout: httpx.AsyncClient(
                    transport=transport,
                    timeout=timeout,
                ),
            ),
        ):
            with self.assertRaises(ai_service.OllamaUnavailable):
                asyncio.run(read_first_token())

        self.assertTrue(fake_stream.closed)
        self.assertFalse(ai_service._inference_lock.locked())

    def test_chat_stream_raises_safe_error_after_partial_response(self):
        class ErrorStream(httpx.AsyncByteStream):
            def __init__(self):
                self.chunks = iter([
                    b'{"message":{"content":"partial"},"done":false}\n',
                    b'{"error":"private model detail"}\n',
                ])
                self.closed = False

            async def __aiter__(self):
                for chunk in self.chunks:
                    yield chunk

            async def aclose(self):
                self.closed = True

        fake_stream = ErrorStream()
        transport = httpx.MockTransport(
            lambda _request: httpx.Response(200, stream=fake_stream)
        )

        async def consume():
            return [
                token
                async for token in ai_service.stream_answer_question("question", {})
            ]

        with patch.object(
            ai_service,
            "_new_client",
            side_effect=lambda timeout: httpx.AsyncClient(
                transport=transport,
                timeout=timeout,
            ),
        ):
            with self.assertRaises(ai_service.OllamaResponseError):
                asyncio.run(consume())

        self.assertTrue(fake_stream.closed)
        self.assertFalse(ai_service._inference_lock.locked())

    def test_analysis_uses_json_mode_and_bounded_generation_options(self):
        response = {
            "message": {
                "content": (
                    '{"title":"Stable","explanation":"Observed data is stable.",'
                    '"recommendation":"Continue monitoring.","severity":"info"}'
                )
            }
        }
        with patch.object(
            ai_service,
            "_request_json",
            new=AsyncMock(return_value=response),
        ) as request:
            asyncio.run(ai_service.generate_analysis({"cpu_percent": 20}))

        payload = request.await_args.args[1]
        self.assertEqual(payload["format"], "json")
        self.assertEqual(payload["model"], "qwen2.5:3b")
        self.assertEqual(payload["options"]["num_ctx"], 4096)
        self.assertEqual(
            payload["options"]["num_predict"],
            ai_service.MAX_RESPONSE_TOKENS,
        )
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

    def test_analysis_rejects_extra_schema_fields(self):
        with self.assertRaises(ValidationError):
            ai_service.AnalysisResponse.model_validate_json(
                '{"title":"Stable","explanation":"Observed data.",'
                '"recommendation":"Continue monitoring.","severity":"info",'
                '"unrequested":"value"}'
            )


class IncidentContextTests(unittest.TestCase):
    def test_retrieval_runs_in_worker_and_returns_bounded_incident_fields(self):
        retrieval_thread = []
        description = "x" * 1300
        incident_text = "\n".join([
            "Time: 2025-01-01T00:00:00Z",
            "Event: die",
            "Severity: warning",
            "Container: worker (container-id)",
            "Metric: cpu_percent=91.0 (threshold 85.0)",
            f"Description: {description}",
            "Event details: image=worker:latest",
        ])

        def retrieve(question, top_k):
            retrieval_thread.append(threading.current_thread())
            self.assertEqual(question, "Why did the service stop?")
            self.assertEqual(top_k, 3)
            return [{
                "source": "docker",
                "record_id": 12,
                "text": incident_text,
                "similarity": 0.9,
            }]

        with patch("retrieval.retrieve_similar_chunks", side_effect=retrieve):
            result = asyncio.run(
                ai_service._retrieve_incident_context("Why did the service stop?")
            )

        self.assertIsNot(retrieval_thread[0], threading.current_thread())
        self.assertEqual(
            result,
            [{
                "source": "docker",
                "record_id": 12,
                "text": "\n".join([
                    "Time: 2025-01-01T00:00:00Z",
                    "Event: die",
                    "Severity: warning",
                    "Container: worker (container-id)",
                    "Metric: cpu_percent=91.0 (threshold 85.0)",
                    f"Description: {description[:300]}",
                ]),
            }],
        )
        self.assertNotIn("image=worker:latest", result[0]["text"])
        self.assertLessEqual(len(result[0]["text"]), 1200)

    def test_retrieval_failure_is_logged_and_returns_empty_context(self):
        with (
            patch(
                "retrieval.retrieve_similar_chunks",
                side_effect=RuntimeError("retrieval unavailable"),
            ),
            self.assertLogs(ai_service.logger, level="ERROR"),
        ):
            result = asyncio.run(
                ai_service._retrieve_incident_context("Why did the service stop?")
            )

        self.assertEqual(result, [])

    def test_answer_question_includes_current_and_historical_context(self):
        incident_context = [{
            "source": "monitoring",
            "record_id": 4,
            "text": "A prior CPU spike was observed.",
        }]
        answer_json = json.dumps({
            "recorded_facts": "CPU usage was recorded at 92 percent.",
            "unknowns": "Cause unknown from available data.",
            "next_step": "Review the surrounding system logs.",
        })
        with (
            patch.object(
                ai_service,
                "_retrieve_incident_context",
                new=AsyncMock(return_value=incident_context),
            ) as retrieve,
            patch.object(
                ai_service,
                "_generate",
                new=AsyncMock(return_value=answer_json),
            ) as generate,
        ):
            result = asyncio.run(
                ai_service.answer_question("Why was CPU high?", {"cpu": 92})
            )

        self.assertEqual(
            result,
            "Recorded facts: CPU usage was recorded at 92 percent.\n"
            "What cannot be determined: Cause unknown from available data.\n"
            "Next step: Review the surrounding system logs.",
        )
        retrieve.assert_awaited_once_with("Why was CPU high?")
        prompt = generate.await_args.args[0]
        self.assertIn('"cpu":92', prompt)
        self.assertIn("A prior CPU spike was observed.", prompt)
        self.assertIn("Keep the answer under 100 words.", prompt)
        self.assertIn(
            "Return only the JSON object matching the schema.",
            prompt,
        )
        self.assertIn(
            "A Docker stop/die event, exit code, image or container metadata, or "
            "timing alone does not establish cause.",
            prompt,
        )
        self.assertIn(
            "otherwise set unknowns to exactly 'Cause unknown from available data.'",
            prompt,
        )
        self.assertIn(
            "Write one brief, complete sentence per field",
            prompt,
        )
        self.assertIn("Never infer or list causes from these facts.", prompt)
        self.assertIn("Do not infer event-time state from later inspections.", prompt)
        self.assertIn("Current ServerWatch telemetry (JSON):", prompt)
        self.assertEqual(
            set(generate.await_args.kwargs["response_format"]["properties"]),
            {"recorded_facts", "unknowns", "next_step"},
        )
        self.assertEqual(
            generate.await_args.kwargs["response_format"]["required"],
            ["recorded_facts", "unknowns", "next_step"],
        )
        self.assertEqual(
            generate.await_args.kwargs["max_response_tokens"],
            ai_service.MAX_ANSWER_TOKENS,
        )

    def test_answer_question_rejects_invalid_structured_output(self):
        invalid_responses = [
            "not JSON",
            json.dumps({
                "recorded_facts": "A stop event was recorded.",
                "unknowns": "Cause unknown from available data.",
                "next_step": "Review logs.",
                "possible_causes": ["memory pressure"],
            }),
            json.dumps({
                "recorded_facts": "A stop event was recorded.",
                "unknowns": "Cause unknown from available data.",
                "next_step": "Review logs before the",
            }),
        ]
        for response in invalid_responses:
            with self.subTest(response=response):
                with (
                    patch.object(
                        ai_service,
                        "_retrieve_incident_context",
                        new=AsyncMock(return_value=[]),
                    ),
                    patch.object(
                        ai_service,
                        "_generate",
                        new=AsyncMock(return_value=response),
                    ),
                    self.assertLogs(ai_service.logger, level="WARNING"),
                    self.assertRaises(ai_service.OllamaResponseError),
                ):
                    asyncio.run(
                        ai_service.answer_question("Why did it stop?", {})
                    )

    def test_answer_question_exposes_validated_fallback_without_retry(self):
        invalid_response = json.dumps({
            "recorded_facts": "A stop event was recorded.",
            "unknowns": "Cause unknown from available data",
            "next_step": "Review logs before the",
        })

        with (
            patch.object(
                ai_service,
                "_retrieve_incident_context",
                new=AsyncMock(return_value=[]),
            ),
            patch.object(
                ai_service,
                "_generate",
                new=AsyncMock(return_value=invalid_response),
            ) as generate,
            self.assertLogs(ai_service.logger, level="WARNING"),
            self.assertRaises(ai_service.OllamaResponseError) as error,
        ):
            asyncio.run(ai_service.answer_question("Why did it stop?", {}))

        self.assertEqual(generate.await_count, 1)
        self.assertEqual(
            error.exception.fallback_detail,
            "System-generated fallback:\n"
            "Recorded facts: The generated answer failed validation; "
            "no incident facts are asserted.\n"
            "What cannot be determined: The cause cannot be established "
            "from the invalid answer.\n"
            "Next step: Review the recorded events and logs for direct evidence.",
        )

    def test_answer_response_rejects_answers_of_100_words_or_more(self):
        response = json.dumps({
            "recorded_facts": " ".join(["fact"] * 90),
            "unknowns": "Cause unknown from available data.",
            "next_step": "Review logs.",
        })

        with self.assertRaises(ValidationError):
            ai_service.AnswerResponse.model_validate_json(response)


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
            context["docker"]["lifecycle_event_source"],
            "Docker daemon observations",
        )
        self.assertFalse(context["docker"]["management_actions_supported"])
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

    def test_chat_keeps_502_and_includes_system_fallback(self):
        fallback = (
            "System-generated fallback:\n"
            "Recorded facts: The generated answer failed validation; "
            "no incident facts are asserted.\n"
            "What cannot be determined: The cause cannot be established "
            "from the invalid answer.\n"
            "Next step: Review the recorded events and logs for direct evidence."
        )
        with (
            patch.object(main, "_get_ai_context", return_value=self.context),
            patch.object(
                ai_service,
                "answer_question",
                new=AsyncMock(
                    side_effect=ai_service.OllamaResponseError(
                        "invalid response",
                        fallback_detail=fallback,
                    )
                ),
            ),
        ):
            with self.assertRaises(HTTPException) as error:
                asyncio.run(main.ai_chat(
                    main.AIChatRequest(message="Why did it stop?")
                ))

        self.assertEqual(error.exception.status_code, 502)
        self.assertIn(
            "The local Ollama service returned an invalid response.",
            error.exception.detail,
        )
        self.assertIn(fallback, error.exception.detail)

    def test_streaming_chat_emits_token_and_completion_events(self):
        async def fake_stream(_message, _context):
            yield "Hello "
            yield "there."

        with (
            patch.object(main, "_get_ai_context", return_value=self.context),
            patch.object(ai_service, "stream_answer_question", new=fake_stream),
        ):
            response = asyncio.run(main.ai_chat_stream(
                main.AIChatRequest(message="How is the server?")
            ))

            async def collect():
                return [line async for line in response.body_iterator]

            events = [
                json.loads(line)
                for line in asyncio.run(collect())
            ]
        self.assertEqual(
            events[:2],
            [
                {"type": "token", "content": "Hello "},
                {"type": "token", "content": "there."},
            ],
        )
        self.assertEqual(events[2]["type"], "done")
        self.assertGreaterEqual(events[2]["elapsed_seconds"], 0)

    def test_streaming_chat_includes_system_fallback_in_error_event(self):
        fallback = (
            "System-generated fallback:\n"
            "Recorded facts: The generated answer failed validation; "
            "no incident facts are asserted.\n"
            "What cannot be determined: The cause cannot be established "
            "from the invalid answer.\n"
            "Next step: Review the recorded events and logs for direct evidence."
        )

        async def fake_stream(_message, _context):
            raise ai_service.OllamaResponseError(
                "invalid response",
                fallback_detail=fallback,
            )
            yield ""

        with (
            patch.object(main, "_get_ai_context", return_value=self.context),
            patch.object(
                ai_service,
                "stream_answer_question",
                new=fake_stream,
            ),
        ):
            response = asyncio.run(main.ai_chat_stream(
                main.AIChatRequest(message="Why did it stop?")
            ))

            async def collect():
                return [line async for line in response.body_iterator]

            events = [json.loads(line) for line in asyncio.run(collect())]

        self.assertEqual(events[0]["type"], "error")
        self.assertIn(fallback, events[0]["detail"])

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
                    "actor_attributes_json": (
                        '{"name":"worker","com.example.token":"secret-value"}'
                    ),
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

    def test_container_metric_samples_are_persisted_with_network_history(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(database, "DB_PATH", Path(directory) / "serverwatch.db"):
                database.init_db()
                sampled_at = int(time.time())
                database.insert_container_metrics(
                    [{
                        "full_id": "full-container-id",
                        "name": "worker",
                        "image": "worker:2",
                        "status": "running",
                        "health_status": "healthy",
                        "cpu_percent": 12.5,
                        "memory_usage_bytes": 2048,
                        "memory_limit_bytes": 4096,
                        "network_received_bytes": 300,
                        "network_transmitted_bytes": 400,
                        "restart_count": 1,
                        "started_at": "2025-01-01T00:00:00Z",
                        "exit_code": 0,
                    }],
                    sampled_at=sampled_at,
                )
                rows = database.get_container_history(hours=1)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["timestamp"], sampled_at)
        self.assertEqual(rows[0]["network_rx_bytes"], 300)
        self.assertEqual(rows[0]["network_tx_bytes"], 400)
        self.assertEqual(rows[0]["cpu_percent"], 12.5)

    def test_container_history_sampling_spans_the_requested_period(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(database, "DB_PATH", Path(directory) / "serverwatch.db"):
                database.init_db()
                now = int(time.time())
                for index in range(60):
                    database.insert_container_metrics(
                        [{
                            "full_id": "container-id",
                            "name": "worker",
                            "cpu_percent": float(index),
                        }],
                        sampled_at=now - (59 - index) * 60,
                    )
                rows = database.get_container_history(
                    hours=2,
                    samples_per_container=6,
                    container_limit=1,
                )

        self.assertLessEqual(len(rows), 7)
        self.assertEqual(rows[0]["timestamp"], now - 59 * 60)
        self.assertEqual(rows[-1]["timestamp"], now)
        self.assertGreater(rows[-1]["timestamp"] - rows[0]["timestamp"], 3000)

    def test_docker_events_can_be_filtered_by_container_id(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(database, "DB_PATH", Path(directory) / "serverwatch.db"):
                database.init_db()
                for container_id, name in (("id-one", "one"), ("id-two", "two")):
                    database.insert_docker_event({
                        "event_key": f"{container_id}:start",
                        "timestamp": int(time.time()),
                        "event_time_nanoseconds": None,
                        "event_type": "start",
                        "container_id": container_id,
                        "container_name": name,
                        "actor_attributes_json": "{}",
                    })
                rows = database.get_docker_events(container_id="id-two")

        self.assertEqual([row["container_id"] for row in rows], ["id-two"])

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

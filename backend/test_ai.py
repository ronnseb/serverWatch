import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.error import URLError

from fastapi import HTTPException
from pydantic import ValidationError

import ai_service
import database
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


if __name__ == "__main__":
    unittest.main()

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import database
from incident_chunks import create_incident_chunks, incident_to_chunk


class IncidentChunkTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        database_path = Path(self.temporary_directory.name) / "serverwatch.db"
        self.database_path_patch = patch.object(database, "DB_PATH", database_path)
        self.database_path_patch.start()
        database.init_db()

    def tearDown(self):
        self.database_path_patch.stop()
        self.temporary_directory.cleanup()

    def test_monitoring_incidents_preserve_fields_and_resolution(self):
        old_timestamp = int(time.time()) - 100 * 24 * 60 * 60
        resolved_id = database.insert_event(
            event_type="threshold",
            severity="warning",
            title="Disk usage high",
            description="Root filesystem exceeded its warning threshold.",
            source="system monitor",
            container_id="container-1",
            metric_name="disk_percent",
            metric_value=91.0,
            threshold_value=85.0,
        )
        unresolved_id = database.insert_event(
            event_type="threshold",
            severity="critical",
            title="Memory pressure",
            description="Available memory is low.",
            source="system monitor",
            metric_name="ram_percent",
            metric_value=97.0,
        )
        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE events
                SET timestamp = ?, resolved = 1, resolved_timestamp = ?
                WHERE id = ?
                """,
                (old_timestamp, old_timestamp + 60, resolved_id),
            )
            connection.execute(
                "UPDATE events SET resolved = 0 WHERE id = ?",
                (unresolved_id,),
            )

        incidents = database.get_incident_records()
        chunks = create_incident_chunks(incidents)
        resolved_chunk = next(c for c in chunks if c["record_id"] == resolved_id)
        unresolved_chunk = next(c for c in chunks if c["record_id"] == unresolved_id)

        self.assertIn("Source: monitoring", resolved_chunk["text"])
        self.assertIn("Event: threshold", resolved_chunk["text"])
        self.assertIn("Severity: warning", resolved_chunk["text"])
        self.assertIn("Resolved: yes", resolved_chunk["text"])
        self.assertIn("Resolved at:", resolved_chunk["text"])
        self.assertIn("Summary: Disk usage high", resolved_chunk["text"])
        self.assertIn("Description: Root filesystem exceeded", resolved_chunk["text"])
        self.assertIn("Origin: system monitor", resolved_chunk["text"])
        self.assertIn("Container: container-1", resolved_chunk["text"])
        self.assertIn(
            "Metric: disk_percent=91.0 (threshold 85.0)",
            resolved_chunk["text"],
        )
        self.assertIn("Resolved: no", unresolved_chunk["text"])
        self.assertEqual(
            database.count_incidents(),
            {"monitoring": 2, "docker": 0, "total": 2},
        )
        self.assertEqual(resolved_chunk["timestamp"], old_timestamp)
        resolved_incident = next(
            incident for incident in incidents
            if incident["record_id"] == resolved_id
        )
        self.assertEqual(resolved_incident["timestamp"], old_timestamp)

    def test_docker_chunks_use_event_data_not_later_inspection(self):
        database.insert_docker_event({
            "event_key": "worker:die:100",
            "timestamp": 100,
            "event_time_nanoseconds": 100_000_000_000,
            "event_type": "die",
            "container_id": "container-full-id",
            "actor_attributes_json": (
                '{"name":"worker","image":"worker:2","exitCode":"137"}'
            ),
        })
        with database.get_connection() as connection:
            connection.execute("""
                UPDATE docker_events
                SET status = 'exited',
                    exit_code = 137,
                    error_message = 'recorded by a later container inspection'
            """)

        incident = database.get_incident_records()[0]
        chunk = incident_to_chunk(incident)

        self.assertEqual(incident["source"], "docker")
        self.assertEqual(chunk["timestamp"], 100)
        self.assertIn("Source: docker", chunk["text"])
        self.assertIn("Event: die", chunk["text"])
        self.assertIn("Container: worker (container-full-id)", chunk["text"])
        self.assertIn("Event details: exitCode=137, image=worker:2", chunk["text"])
        self.assertNotIn("later container inspection", chunk["text"])
        self.assertNotIn("Status:", chunk["text"])
        self.assertEqual(
            database.count_incidents(),
            {"monitoring": 0, "docker": 1, "total": 1},
        )

    def test_missing_fields_are_omitted_and_text_is_bounded(self):
        chunk = incident_to_chunk({
            "source": "monitoring",
            "timestamp": None,
            "event_type": "threshold",
            "summary": " ",
            "description": "x" * 400,
            "severity": None,
            "resolved": None,
        })

        self.assertIn("Event: threshold", chunk["text"])
        self.assertIn(f"Description: {'x' * 300}...", chunk["text"])
        self.assertNotIn("Time:", chunk["text"])
        self.assertIsNone(chunk["timestamp"])
        self.assertNotIn("Severity:", chunk["text"])
        self.assertNotIn("Resolved:", chunk["text"])
        self.assertNotIn("None", chunk["text"])
        self.assertNotIn("Unavailable", chunk["text"])

    def test_empty_database_has_no_incidents_or_chunks(self):
        self.assertEqual(database.get_incident_records(), [])
        self.assertEqual(create_incident_chunks([]), [])
        self.assertEqual(
            database.count_incidents(),
            {"monitoring": 0, "docker": 0, "total": 0},
        )


if __name__ == "__main__":
    unittest.main()


import json
import time
from pathlib import Path

import database


def test_embedding_storage(tmp_path, monkeypatch):
    # Redirect the database to a temporary file.
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")

    # Create the normal database schema in that temporary file.
    database.init_db()

    chunks = [
        {
            "source": "docker",
            "record_id": 123,
            "timestamp": 1735689600,
            "text": "Minecraft server stopped unexpectedly",
            "embedding": [0.1, 0.2, 0.3],
        }
    ]

    # Save the embedding.
    database.save_incident_embeddings(chunks)

    # Load it again.
    saved = database.get_incident_embeddings()

    assert len(saved) == 1
    assert saved[0]["source"] == "docker"
    assert saved[0]["record_id"] == 123
    assert saved[0]["timestamp"] == chunks[0]["timestamp"]
    assert saved[0]["text"] == chunks[0]["text"]
    assert saved[0]["embedding"] == chunks[0]["embedding"]

    # Save an updated version of the same incident.
    chunks[0]["text"] = "Minecraft server restarted"
    database.save_incident_embeddings(chunks)

    updated = database.get_incident_embeddings()

    # It should update the existing row, not create a duplicate.
    assert len(updated) == 1
    assert updated[0]["text"] == "Minecraft server restarted"
    assert updated[0]["timestamp"] == chunks[0]["timestamp"]



import database
import ingestion


def test_index_incidents(tmp_path, monkeypatch):
    # Use a temporary database instead of the real ServerWatch database.
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    database.init_db()

    # Insert one example incident.
    database.insert_event(
        event_type="high_cpu",
        severity="warning",
        title="CPU usage was high",
        description="CPU usage exceeded threshold",
        source="system",
    )
    incident_timestamp = database.get_incident_records()[0]["timestamp"]

    # Fake the embedding generation so the test doesn't need Ollama.
    def fake_embeddings(texts):
        return [[0.1, 0.2, 0.3] for _ in texts]

    monkeypatch.setattr(ingestion, "create_embeddings", fake_embeddings)

    # Run the actual ingestion pipeline.
    indexed = ingestion.index_incidents()

    # Load the saved embeddings and verify the result.
    stored = database.get_incident_embeddings()

    assert indexed == 1
    assert len(stored) == 1
    assert "CPU usage was high" in stored[0]["text"]
    assert stored[0]["timestamp"] == incident_timestamp
    assert stored[0]["embedding"] == [0.1, 0.2, 0.3]


def test_legacy_embedding_timestamps_are_backfilled_idempotently(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "legacy.db")
    database.init_db()

    monitoring_id = database.insert_event(
        event_type="high_cpu",
        severity="warning",
        title="CPU usage was high",
        source="system",
    )
    monitoring_timestamp = 1700000000
    database.insert_docker_event({
        "event_key": "worker:die:1700000100",
        "timestamp": 1700000100,
        "event_time_nanoseconds": 1700000100000000000,
        "event_type": "die",
        "container_id": "container-id",
        "actor_attributes_json": '{"name":"worker"}',
    })
    with database.get_connection() as connection:
        connection.execute(
            "UPDATE events SET timestamp = ? WHERE id = ?",
            (monitoring_timestamp, monitoring_id),
        )
        docker_id = connection.execute(
            "SELECT id FROM docker_events WHERE event_key = ?",
            ("worker:die:1700000100",),
        ).fetchone()["id"]
        connection.execute("DROP TABLE incident_embeddings")
        connection.execute("""
            CREATE TABLE incident_embeddings (
                id INTEGER PRIMARY KEY,
                source TEXT NOT NULL,
                record_id INTEGER NOT NULL,
                text TEXT NOT NULL,
                embedding TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(source, record_id)
            )
        """)
        connection.executemany(
            """
            INSERT INTO incident_embeddings (
                source, record_id, text, embedding, created_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    "monitoring",
                    monitoring_id,
                    "CPU usage was high",
                    json.dumps([0.1, 0.2]),
                    1900000000,
                ),
                (
                    "docker",
                    docker_id,
                    "Worker exited",
                    json.dumps([0.3, 0.4]),
                    1900000001,
                ),
            ],
        )

    database.init_db()
    migrated = {
        (chunk["source"], chunk["record_id"]): chunk["timestamp"]
        for chunk in database.get_incident_embeddings()
    }

    assert migrated == {
        ("monitoring", monitoring_id): monitoring_timestamp,
        ("docker", docker_id): 1700000100,
    }

    database.init_db()
    assert {
        (chunk["source"], chunk["record_id"]): chunk["timestamp"]
        for chunk in database.get_incident_embeddings()
    } == migrated


import database
import retrieval


def test_retrieve_stored_incidents(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    database.init_db()
    now = int(time.time())

    database.save_incident_embeddings([
        {
            "source": "monitoring",
            "record_id": 1,
            "timestamp": now,
            "text": "Minecraft server stopped unexpectedly",
            "embedding": [1.0, 0.0, 0.0],
        },
        {
            "source": "monitoring",
            "record_id": 2,
            "timestamp": now - 365 * 24 * 60 * 60,
            "text": "CPU usage was high",
            "embedding": [0.0, 1.0, 0.0],
        },
    ])

    def fake_embeddings(texts):
        return [[1.0, 0.0, 0.0]]

    monkeypatch.setattr(retrieval, "create_embeddings", fake_embeddings)

    results = retrieval.retrieve_similar_chunks("Why did Minecraft stop?")

    assert len(results) == 2
    assert results[0]["text"] == "Minecraft server stopped unexpectedly"
    assert results[0]["similarity"] > results[1]["similarity"]
    assert results[0]["recency"] > results[1]["recency"]
    assert results[1]["timestamp"] == now - 365 * 24 * 60 * 60


def test_missing_or_invalid_timestamps_get_no_recency_bonus():
    for timestamp in (None, "invalid", float("nan"), float("inf"), True):
        assert retrieval.get_recency_score({
            "timestamp": timestamp,
            "created_at": int(time.time()),
        }) == 0.0
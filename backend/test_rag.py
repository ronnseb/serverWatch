
import json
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
    assert saved[0]["text"] == chunks[0]["text"]
    assert saved[0]["embedding"] == chunks[0]["embedding"]

    # Save an updated version of the same incident.
    chunks[0]["text"] = "Minecraft server restarted"
    database.save_incident_embeddings(chunks)

    updated = database.get_incident_embeddings()

    # It should update the existing row, not create a duplicate.
    assert len(updated) == 1
    assert updated[0]["text"] == "Minecraft server restarted"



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
    assert stored[0]["embedding"] == [0.1, 0.2, 0.3]



import database
import retrieval


def test_retrieve_stored_incidents(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    database.init_db()

    database.save_incident_embeddings([
        {
            "source": "monitoring",
            "record_id": 1,
            "text": "Minecraft server stopped unexpectedly",
            "embedding": [1.0, 0.0, 0.0],
        },
        {
            "source": "monitoring",
            "record_id": 2,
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
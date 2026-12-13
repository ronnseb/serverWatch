
"""Prepare incident data for ingestion into the database."""

from database import (
    get_incident_embeddings,
    get_incident_records,
    save_incident_embeddings,
)
from incident_chunks import create_incident_chunks
from embeddings import embed_chunks


def index_incidents():
    """Index new or changed incidents without re-embedding unchanged records."""

    incidents = get_incident_records()
    chunks = create_incident_chunks(incidents)
    if not chunks:
        return 0

    existing_text = {
        (chunk["source"], chunk["record_id"]): chunk["text"]
        for chunk in get_incident_embeddings()
    }
    chunks_to_index = [
        chunk
        for chunk in chunks
        if existing_text.get((chunk["source"], chunk["record_id"])) != chunk["text"]
    ]
    if not chunks_to_index:
        return 0

    embedded_chunks = embed_chunks(chunks_to_index)
    if len(embedded_chunks) != len(chunks_to_index) or any(
        "embedding" not in chunk for chunk in embedded_chunks
    ):
        raise RuntimeError("Embedding generation returned incomplete results.")

    save_incident_embeddings(embedded_chunks)
    return len(embedded_chunks)

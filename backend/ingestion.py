
"""Prepare incident data for ingestion into the database."""

from database import get_incident_records, save_incident_embeddings
from incident_chunks import create_incident_chunks
from embeddings import create_embeddings


def index_incidents():
    """Load incidents, create chunks, generate embeddings and save them."""

    # Load original incidents from SQLite
    incidents = get_incident_records()

    # Convert incidents into text chunks
    chunks = create_incident_chunks(incidents)

    if not chunks:
        return 0

    # Extract the text from each chunk
    texts = [chunk["text"] for chunk in chunks]

    # Generate an embedding for each text
    embeddings = create_embeddings(texts)

    # Attach each embedding to its chunk
    for chunk, embedding in zip(chunks, embeddings):
        chunk["embedding"] = embedding

    # Save chunks and embeddings in SQLite
    save_incident_embeddings(chunks)

    return len(chunks)

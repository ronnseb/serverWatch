import os
import httpx

from ai_service import _configured_ollama_base_url

OLLAMA_BASE_URL = _configured_ollama_base_url()
EMBEDDING_MODEL = os.environ.get(
    "OLLAMA_EMBEDDING_MODEL",
    "nomic-embed-text"
).strip()

def create_embeddings(texts):
    embeddings = []
    for text in texts:
        response = httpx.post(
            f"{OLLAMA_BASE_URL}/api/embed",
            json={
                "model": EMBEDDING_MODEL,
                "input": text,
            },
            timeout=30,
        )
        response.raise_for_status()
        embedding = response.json()["embeddings"][0]
        embeddings.append(embedding)
    return embeddings

def embed_chunks(chunks):
    texts = [chunk["text"] for chunk in chunks]
    embeddings = create_embeddings(texts)
    for chunk, embedding in zip(chunks, embeddings):
        chunk["embedding"] = embedding
    return chunks


import math
from database import get_incident_embeddings
from embeddings import create_embeddings


def cosine_similarity(vec1, vec2):
    if len(vec1) != len(vec2):
        raise ValueError("Vectors must be of the same length")

    dot_product = sum(a * b for a, b in zip(vec1, vec2))

    magnitude1 = math.sqrt(sum(a ** 2 for a in vec1))
    magnitude2 = math.sqrt(sum(b ** 2 for b in vec2))

    if magnitude1 == 0 or magnitude2 == 0:
        raise ValueError("One or both vectors are zero vectors")

    return dot_product / (magnitude1 * magnitude2)


def retrieve_similar_chunks(question, top_k=3):
    chunks = get_incident_embeddings()

    if not chunks:
        return []

    question_embedding = create_embeddings([question])[0]

    similarities = [
        (chunk, cosine_similarity(question_embedding, chunk["embedding"]))
        for chunk in chunks
    ]

    similarities.sort(key=lambda x: x[1], reverse=True)

    return [
        {**chunk, "similarity": similarity}
        for chunk, similarity in similarities[:top_k]
    ]
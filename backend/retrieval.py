import math
from database import get_incident_embeddings
from embeddings import create_embeddings



RECENCY_TIMEFRAME_DAYS = 30
RECENCY_WEIGHT = 0.1 


def cosine_similarity(vec1, vec2):
    if len(vec1) != len(vec2):
        raise ValueError("Vectors must be of the same length")

    dot_product = sum(a * b for a, b in zip(vec1, vec2))

    magnitude1 = math.sqrt(sum(a ** 2 for a in vec1))
    magnitude2 = math.sqrt(sum(b ** 2 for b in vec2))

    if magnitude1 == 0 or magnitude2 == 0:
        raise ValueError("One or both vectors are zero vectors")

    return dot_product / (magnitude1 * magnitude2)


def get_recency_score(chunk):
    """Return a score between 0 and 1 based on incident age."""
    text = chunk.get("text", "")

    try:
        time_line = next(
            line for line in text.splitlines()
            if line.startswith("Time:")
        )

        timestamp = time_line.replace("Time:", "", 1).strip()
        incident_time = datetime.fromisoformat(
            timestamp.replace("Z", "+00:00")
        )

        if incident_time.tzinfo is None:
            incident_time = incident_time.replace(tzinfo=timezone.utc)

        age_seconds = max(
            0,
            (datetime.now(timezone.utc) - incident_time).total_seconds()
        )

        half_life_seconds = RECENCY_TIMEFRAME_DAYS * 24 * 60 * 60

        return 0.5 ** (age_seconds / half_life_seconds)

    except (StopIteration, ValueError, TypeError):
        # If the timestamp is missing or invalid, don't give a recency bonus.
        return 0.0



def retrieve_similar_chunks(question, top_k=3):
    chunks = get_incident_embeddings()

    if not chunks:
        return []

    question_embedding = create_embeddings([question])[0]

    results = []

    for chunk in chunks:
        similarity = cosine_similarity(
            question_embedding,
            chunk["embedding"]
        )

        recency = get_recency_score(chunk)

        ranking_score = (
            similarity + RECENCY_WEIGHT * recency
        )

        results.append({
            **chunk,
            "similarity": similarity,
            "recency": recency,
            "ranking_score": ranking_score,
        })

    results.sort(
        key=lambda item: item["ranking_score"],
        reverse=True
    )

    return results[:top_k]
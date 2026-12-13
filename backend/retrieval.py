import math
import re
from datetime import datetime, timezone

from database import get_incident_embeddings, get_incident_records
from embeddings import create_embeddings


RECENCY_TIMEFRAME_DAYS = 30
RECENCY_WEIGHT = 0.1
RELATED_EVENT_WINDOW_SECONDS = 5 * 60
RELATED_LIFECYCLE_EVENTS = {
    "die",
    "kill",
    "oom",
    "oom_kill",
    "oomkill",
    "restart",
    "start",
    "stop",
}
EVENT_COUNT_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
NON_CONTAINER_HYPHENATED_TERMS = {
    "docker-events",
    "event-records",
    "exit-code",
    "record-id",
    "stop-related",
}
GENERIC_CONTAINER_QUERY_TERMS = {
    "all",
    "available",
    "cause",
    "code",
    "container",
    "containers",
    "die",
    "docker",
    "each",
    "error",
    "event",
    "events",
    "every",
    "exit",
    "exited",
    "history",
    "incident",
    "incidents",
    "latest",
    "log",
    "logs",
    "message",
    "messages",
    "recent",
    "record",
    "records",
    "stop",
    "stopped",
    "stopping",
    "these",
    "this",
    "why",
}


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
    """Return a score between 0 and 1 based on the stored event timestamp."""
    timestamp = chunk.get("timestamp")
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
        return 0.0
    try:
        incident_time = datetime.fromtimestamp(float(timestamp), timezone.utc)
    except (OverflowError, OSError, TypeError, ValueError):
        return 0.0

    age_seconds = max(
        0.0,
        (datetime.now(timezone.utc) - incident_time).total_seconds(),
    )
    half_life_seconds = RECENCY_TIMEFRAME_DAYS * 24 * 60 * 60
    return 0.5 ** (age_seconds / half_life_seconds)


def _label_value(chunk, label):
    prefix = f"{label}:"
    for line in chunk.get("text", "").splitlines():
        if line.startswith(prefix):
            return line[len(prefix):].strip()
    return None


def _container_name(chunk):
    if str(chunk.get("source", "")).casefold() != "docker":
        return None
    value = _label_value(chunk, "Container")
    if not value:
        return None
    return value.split(" (", 1)[0].strip()


def _requested_container_names(question, chunks):
    known_names = list(dict.fromkeys(
        name for chunk in chunks
        if (name := _container_name(chunk))
    ))
    question_text = str(question)
    names = []

    def add_name(value):
        value = value.strip().strip("`\"'")
        if value and value.casefold() not in {name.casefold() for name in names}:
            names.append(value)

    for name in known_names:
        if re.search(
            rf"(?<![\w.-]){re.escape(name)}(?![\w.-])",
            question_text,
            re.IGNORECASE,
        ):
            add_name(name)

    explicit = re.findall(
        r"\bcontainers?\s+(?:named|called)\s+([A-Za-z0-9][A-Za-z0-9_.-]*)",
        question_text,
        re.IGNORECASE,
    )
    explicit.extend(
        name for name in re.findall(
            r"\b(?:for|about|around|named|called)\s+"
            r"([A-Za-z0-9][A-Za-z0-9_.-]*)",
            question_text,
            re.IGNORECASE,
        )
        if name.casefold() not in GENERIC_CONTAINER_QUERY_TERMS
    )
    explicit.extend(
        quoted for quoted in re.findall(r"[\"'`]([^\"'`]+)[\"'`]", question_text)
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", quoted)
    )
    explicit.extend(
        token for token in re.findall(
            r"\b[A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)+\b",
            question_text,
        )
        if token.casefold() not in NON_CONTAINER_HYPHENATED_TERMS
    )
    for name in explicit:
        add_name(name)

    return names or None


def _latest_event_limit(question, default):
    question_text = str(question)
    if not re.search(r"\b(?:last|latest|most recent|recent)\b", question_text, re.I):
        return None
    if not re.search(r"\b(?:events?|records?|incidents?)\b", question_text, re.I):
        return None

    count_words = "|".join(EVENT_COUNT_WORDS)
    count = rf"(\d+|{count_words})"
    event_noun = r"(?:docker\s+)?(?:events?|records?|incidents?)"
    match = next(
        (
            found
            for pattern in (
                rf"\b(?:last|latest|most recent|recent)\s+{count}\s+{event_noun}\b",
                rf"\b{count}\s+(?:last|latest|most recent|recent)\s+{event_noun}\b",
            )
            if (found := re.search(pattern, question_text, re.IGNORECASE))
        ),
        None,
    )
    if not match:
        return default
    count = match.group(1).casefold()
    return int(count) if count.isdigit() else EVENT_COUNT_WORDS[count]


def _rank_chunks(chunks, question_embedding):
    results = []
    for chunk in chunks:
        similarity = cosine_similarity(question_embedding, chunk["embedding"])
        recency = get_recency_score(chunk)
        results.append({
            **chunk,
            "similarity": similarity,
            "recency": recency,
            "ranking_score": similarity + RECENCY_WEIGHT * recency,
        })
    return sorted(
        results,
        key=lambda item: item["ranking_score"],
        reverse=True,
    )


def _related_lifecycle_events(question, ranked_chunks, requested_names, top_k):
    question_text = str(question)
    asks_about_stop = bool(
        re.search(r"\bstop(?:ped|ping)?\b", question_text, re.IGNORECASE)
    )
    asks_why = bool(
        re.search(
            r"\bwhy\b|\b(?:cause|reason)\b|\bwhat led\b|\bhow come\b",
            question_text,
            re.IGNORECASE,
        )
    )
    if not asks_about_stop and not asks_why:
        return None

    if requested_names is None:
        requested_names = list(dict.fromkeys(
            name for item in ranked_chunks[:top_k]
            if (name := _container_name(item))
        ))
    if not requested_names:
        return None

    selected = {}
    found_anchor = False

    for requested_name in requested_names:
        matching = [
            item for item in ranked_chunks
            if (_container_name(item) or "").casefold() == requested_name.casefold()
        ]
        stop_anchors = [
            item for item in matching
            if (_label_value(item, "Event") or "").casefold() == "stop"
        ]
        anchors = stop_anchors[:top_k] if asks_about_stop else matching[:top_k]
        if not anchors and asks_why:
            anchors = matching[:top_k]

        if not anchors:
            continue

        found_anchor = True
        for anchor in anchors:
            anchor_time = anchor.get("timestamp")
            for item in matching:
                event_type = (_label_value(item, "Event") or "").casefold()
                timestamp = item.get("timestamp")
                if (
                    event_type in RELATED_LIFECYCLE_EVENTS
                    and isinstance(anchor_time, (int, float))
                    and isinstance(timestamp, (int, float))
                    and abs(timestamp - anchor_time) <= RELATED_EVENT_WINDOW_SECONDS
                ):
                    selected[(item.get("source"), item.get("record_id"))] = item

    if not found_anchor:
        return None

    return sorted(
        selected.values(),
        key=lambda item: (
            item.get("timestamp")
            if isinstance(item.get("timestamp"), (int, float))
            else float("inf"),
            item.get("record_id")
            if isinstance(item.get("record_id"), (int, float))
            else 0,
        ),
    )


def _newest_first(chunks):
    def sort_key(item):
        timestamp = item.get("timestamp")
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, (int, float))
            or not math.isfinite(timestamp)
        ):
            timestamp = float("-inf")
        record_id = item.get("record_id")
        if isinstance(record_id, bool) or not isinstance(record_id, (int, float)):
            record_id = float("-inf")
        return timestamp, record_id

    return sorted(chunks, key=sort_key, reverse=True)


def _attach_docker_inspection_data(results):
    source_records = get_incident_records()
    inspection_by_id = {
        str(record.get("record_id")): record.get("inspection")
        for record in source_records
        if record.get("source") == "docker"
    }
    enriched = []
    for result in results:
        item = dict(result)
        if item.get("source") == "docker":
            inspection = inspection_by_id.get(str(item.get("record_id")))
            if inspection is not None:
                item["inspection"] = inspection
        enriched.append(item)
    return enriched


def retrieve_similar_chunks(question, top_k=3):
    chunks = get_incident_embeddings()

    if not chunks:
        return []

    requested_names = _requested_container_names(question, chunks)
    latest_limit = _latest_event_limit(question, top_k)
    if requested_names is None:
        candidate_chunks = chunks
    else:
        requested = {name.casefold() for name in requested_names}
        candidate_chunks = [
            chunk for chunk in chunks
            if (_container_name(chunk) or "").casefold() in requested
        ]
        if not candidate_chunks:
            return []

    if latest_limit is not None:
        if requested_names is None and re.search(
            r"\bdocker\b",
            str(question),
            re.IGNORECASE,
        ):
            candidate_chunks = [
                chunk for chunk in candidate_chunks
                if str(chunk.get("source", "")).casefold() == "docker"
            ]
        return _attach_docker_inspection_data(
            _newest_first(candidate_chunks)[:latest_limit]
        )

    question_embedding = create_embeddings([question])[0]
    ranked_chunks = _rank_chunks(candidate_chunks, question_embedding)

    sequence = _related_lifecycle_events(
        question, ranked_chunks, requested_names, top_k
    )
    if sequence is not None:
        return _attach_docker_inspection_data(sequence)

    return _attach_docker_inspection_data(ranked_chunks[:top_k])
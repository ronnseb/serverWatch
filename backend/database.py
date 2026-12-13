
import json
import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

PRODUCTION_DB_PATH = Path("/mnt/mirror/serverwatch/data/serverwatch.db")


def _configured_db_path():
    configured_path = os.environ.get("SERVERWATCH_DB_PATH")
    db_path = (
        Path(configured_path).expanduser()
        if configured_path
        else PRODUCTION_DB_PATH
    )
    environment = os.environ.get("SERVERWATCH_ENV", "production").strip().lower()
    if (
        environment == "development"
        and db_path.resolve() == PRODUCTION_DB_PATH.resolve()
    ):
        raise RuntimeError(
            "Development mode must not use the production SQLite database. "
            "Set SERVERWATCH_DB_PATH to a separate local file."
        )
    return db_path


DB_PATH = _configured_db_path()
METRICS_RETENTION_DAYS = 90
DOCKER_EVENT_ATTRIBUTE_KEYS = frozenset({"name", "image", "exitCode", "signal"})
DOCKER_EVENT_ATTRIBUTE_VALUE_LIMIT = 300

logger = logging.getLogger(__name__)


@contextmanager
def get_connection():
    """Open a database connection and safely commit or roll back."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row

    try:
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def sanitize_docker_event_attributes(attributes):
    """Keep only low-risk, bounded Docker event attributes."""
    if not isinstance(attributes, dict):
        return {}

    sanitized = {}
    for key in DOCKER_EVENT_ATTRIBUTE_KEYS:
        value = attributes.get(key)
        if isinstance(value, str):
            sanitized[key] = value[:DOCKER_EVENT_ATTRIBUTE_VALUE_LIMIT]
        elif isinstance(value, int) and not isinstance(value, bool):
            sanitized[key] = str(value)
    return sanitized


def init_db():
    """Create all database tables and indexes"""

    with get_connection() as conn:

        # system performance metrics
        conn.execute("""
            CREATE TABLE IF NOT EXISTS system_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp INTEGER NOT NULL,

                cpu_percent REAL,
                cpu_count INTEGER,
                cpu_frequency_mhz REAL,
                cpu_temp_c REAL,
                load_avg_1 REAL,
                load_avg_5 REAL,
                load_avg_15 REAL,

                ram_total_bytes INTEGER,
                ram_used_bytes INTEGER,
                ram_available_bytes INTEGER,
                ram_percent REAL,

                swap_total_bytes INTEGER,
                swap_used_bytes INTEGER,
                swap_percent REAL,

                disk_total_bytes INTEGER,
                disk_used_bytes INTEGER,
                disk_free_bytes INTEGER,
                disk_percent REAL,
                disk_read_bytes INTEGER,
                disk_write_bytes INTEGER,
                disk_read_count INTEGER,
                disk_write_count INTEGER,

                net_bytes_sent INTEGER,
                net_bytes_recv INTEGER,
                net_packets_sent INTEGER,
                net_packets_recv INTEGER,
                net_errors_in INTEGER,
                net_errors_out INTEGER,
                net_drops_in INTEGER,
                net_drops_out INTEGER,

                uptime_seconds INTEGER
            )
        """)

        # Docker container metrics history
        conn.execute("""
            CREATE TABLE IF NOT EXISTS container_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp INTEGER NOT NULL,

                container_id TEXT NOT NULL,
                container_name TEXT NOT NULL,
                image TEXT,

                status TEXT,
                health_status TEXT,

                cpu_percent REAL,
                memory_usage_bytes INTEGER,
                memory_limit_bytes INTEGER,

                network_rx_bytes INTEGER,
                network_tx_bytes INTEGER,

                restart_count INTEGER,
                started_at TEXT,
                exit_code INTEGER
            )
        """)

        # events, state changes
        conn.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                timestamp INTEGER NOT NULL,
                resolved_timestamp INTEGER,

                event_type TEXT NOT NULL,
                severity TEXT NOT NULL,

                title TEXT NOT NULL,
                description TEXT,

                source TEXT,
                container_id TEXT,

                metric_name TEXT,
                metric_value REAL,
                threshold_value REAL,

                resolved INTEGER NOT NULL DEFAULT 0
            )
        """)

        # Service availability and response times
        conn.execute("""
            CREATE TABLE IF NOT EXISTS service_checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp INTEGER NOT NULL,

                service_name TEXT NOT NULL,
                service_type TEXT,

                available INTEGER NOT NULL,
                response_time_ms REAL,

                status_code INTEGER,
                error_message TEXT
            )
        """)

        # hardware and operating system information
        conn.execute("""
            CREATE TABLE IF NOT EXISTS host_info (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                recorded_at INTEGER NOT NULL,

                hostname TEXT,
                operating_system TEXT,
                os_version TEXT,
                kernel_version TEXT,

                cpu_model TEXT,
                cpu_cores INTEGER,
                cpu_threads INTEGER,

                ram_total_bytes INTEGER,

                docker_version TEXT,
                serverwatch_version TEXT
            )
        """)

        # llm explanations and insights
        conn.execute("""
            CREATE TABLE IF NOT EXISTS insights (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                created_at INTEGER NOT NULL,

                period_start INTEGER,
                period_end INTEGER,

                insight_type TEXT,
                severity TEXT,

                title TEXT NOT NULL,
                explanation TEXT NOT NULL,
                recommendation TEXT,

                evidence_json TEXT,
                model_name TEXT
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS docker_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_key TEXT NOT NULL UNIQUE,
                timestamp INTEGER NOT NULL,
                event_time_nanoseconds INTEGER,
                event_type TEXT NOT NULL,
                container_id TEXT,
                container_name TEXT,
                status TEXT,
                exit_code INTEGER,
                restart_count INTEGER,
                oom_killed INTEGER,
                started_at TEXT,
                finished_at TEXT,
                error_message TEXT,
                actor_attributes_json TEXT
            )
        """)

        docker_event_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(docker_events)")
        }
        for column_name, column_type in (
            ("event_time_nanoseconds", "INTEGER"),
            ("actor_attributes_json", "TEXT"),
        ):
            if column_name not in docker_event_columns:
                conn.execute(
                    f"ALTER TABLE docker_events ADD COLUMN {column_name} {column_type}"
                )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS docker_event_collector_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                collection_started_at INTEGER NOT NULL,
                last_success_at INTEGER,
                last_error_at INTEGER,
                last_error TEXT
            )
        """)

        # improves historical queries
        indexes = [
            ("idx_system_metrics_timestamp",
             "system_metrics", "timestamp"),

            ("idx_container_metrics_timestamp",
             "container_metrics", "timestamp"),

            ("idx_container_metrics_name",
             "container_metrics", "container_name"),

            ("idx_events_timestamp",
             "events", "timestamp"),

            ("idx_events_severity",
             "events", "severity"),

            ("idx_service_checks_timestamp",
             "service_checks", "timestamp"),

            ("idx_service_checks_name",
             "service_checks", "service_name"),

            ("idx_insights_created",
             "insights", "created_at"),

            ("idx_docker_events_timestamp",
             "docker_events", "timestamp"),
        ]

        for index_name, table_name, column_name in indexes:
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS {index_name} "
                f"ON {table_name}({column_name})"
            )
        
        # RAG incident embeddings
        conn.execute("""
            CREATE TABLE IF NOT EXISTS incident_embeddings  (
                id INTEGER PRIMARY KEY,
                source TEXT NOT NULL,
                record_id INTEGER NOT NULL,
                text TEXT NOT NULL,
                embedding TEXT NOT NULL,
                timestamp INTEGER,
                created_at INTEGER NOT NULL,
                UNIQUE(source, record_id)

            )
        """)
        # Migrate existing databases if timestamp is missing.
        columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(incident_embeddings)"
            ).fetchall()
        }

        if "timestamp" not in columns:
            conn.execute(
                "ALTER TABLE incident_embeddings ADD COLUMN timestamp INTEGER"
            )

        conn.execute("""
            UPDATE incident_embeddings
            SET timestamp = (
                SELECT events.timestamp
                FROM events
                WHERE events.id = incident_embeddings.record_id
            )
            WHERE source = 'monitoring'
              AND timestamp IS NULL
              AND EXISTS (
                  SELECT 1
                  FROM events
                  WHERE events.id = incident_embeddings.record_id
              )
        """)
        conn.execute("""
            UPDATE incident_embeddings
            SET timestamp = (
                SELECT docker_events.timestamp
                FROM docker_events
                WHERE docker_events.id = incident_embeddings.record_id
            )
            WHERE source = 'docker'
              AND timestamp IS NULL
              AND EXISTS (
                  SELECT 1
                  FROM docker_events
                  WHERE docker_events.id = incident_embeddings.record_id
              )
        """)


def insert_metrics(metrics):
    """Save one system metrics"""

    now = int(time.time())

    with get_connection() as conn:
        conn.execute("""
            INSERT INTO system_metrics (
                timestamp,
                cpu_percent, cpu_count, cpu_frequency_mhz,
                cpu_temp_c, load_avg_1, load_avg_5, load_avg_15,

                ram_total_bytes, ram_used_bytes,
                ram_available_bytes, ram_percent,

                swap_total_bytes, swap_used_bytes, swap_percent,

                disk_total_bytes, disk_used_bytes,
                disk_free_bytes, disk_percent,
                disk_read_bytes, disk_write_bytes,
                disk_read_count, disk_write_count,

                net_bytes_sent, net_bytes_recv,
                net_packets_sent, net_packets_recv,
                net_errors_in, net_errors_out,
                net_drops_in, net_drops_out,

                uptime_seconds
            )
            VALUES (
                :timestamp,
                :cpu_percent, :cpu_count, :cpu_frequency_mhz,
                :cpu_temp_c, :load_avg_1, :load_avg_5, :load_avg_15,

                :ram_total_bytes, :ram_used_bytes,
                :ram_available_bytes, :ram_percent,

                :swap_total_bytes, :swap_used_bytes, :swap_percent,

                :disk_total_bytes, :disk_used_bytes,
                :disk_free_bytes, :disk_percent,
                :disk_read_bytes, :disk_write_bytes,
                :disk_read_count, :disk_write_count,

                :net_bytes_sent, :net_bytes_recv,
                :net_packets_sent, :net_packets_recv,
                :net_errors_in, :net_errors_out,
                :net_drops_in, :net_drops_out,

                :uptime_seconds
            )
        """, {**metrics, "timestamp": now})

        # Remove old detailed system measurements.
        cutoff = now - METRICS_RETENTION_DAYS * 86400

        conn.execute(
            "DELETE FROM system_metrics WHERE timestamp < ?",
            (cutoff,)
        )


def get_history(hours=24):
    """Return historical system metrics for the requested period"""

    if not 1 <= hours <= METRICS_RETENTION_DAYS * 24:
        raise ValueError("Hours must be between 1 and 2160.")

    cutoff = int(time.time()) - hours * 3600

    with get_connection() as conn:
        rows = conn.execute("""
            SELECT *
            FROM system_metrics
            WHERE timestamp >= ?
            ORDER BY timestamp ASC
        """, (cutoff,)).fetchall()

        return [dict(row) for row in rows]


def insert_event(
    event_type,
    severity,
    title,
    description=None,
    source=None,
    container_id=None,
    metric_name=None,
    metric_value=None,
    threshold_value=None,
):
    """Record an alert or important server event."""

    with get_connection() as conn:
        cursor = conn.execute("""
            INSERT INTO events (
                timestamp, event_type, severity,
                title, description, source,
                container_id, metric_name,
                metric_value, threshold_value
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            int(time.time()),
            event_type,
            severity,
            title,
            description,
            source,
            container_id,
            metric_name,
            metric_value,
            threshold_value,
        ))

        return cursor.lastrowid


def insert_service_check(
    service_name,
    available,
    response_time_ms=None,
    service_type=None,
    status_code=None,
    error_message=None,
):
    """Save the result of a service availability check."""

    with get_connection() as conn:
        conn.execute("""
            INSERT INTO service_checks (
                timestamp, service_name, service_type,
                available, response_time_ms,
                status_code, error_message
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            int(time.time()),
            service_name,
            service_type,
            int(bool(available)),
            response_time_ms,
            status_code,
            error_message,
        ))


def insert_insight(
    title,
    explanation,
    recommendation=None,
    insight_type=None,
    severity=None,
    period_start=None,
    period_end=None,
    evidence_json=None,
    model_name=None,
):
    """Save an LLM-generated explanation and its supporting evidence."""

    with get_connection() as conn:
        cursor = conn.execute("""
            INSERT INTO insights (
                created_at, period_start, period_end,
                insight_type, severity, title,
                explanation, recommendation,
                evidence_json, model_name
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            int(time.time()),
            period_start,
            period_end,
            insight_type,
            severity,
            title,
            explanation,
            recommendation,
            evidence_json,
            model_name,
        ))

        return cursor.lastrowid


def get_container_history(
    hours=24,
    samples_per_container=12,
    container_limit=20,
):
    """Return evenly spaced Docker samples across the requested period."""
    if not 1 <= hours <= METRICS_RETENTION_DAYS * 24:
        raise ValueError("Hours must be between 1 and 2160.")
    if not 1 <= samples_per_container <= 5000:
        raise ValueError("Sample limit must be between 1 and 5000.")
    if not 1 <= container_limit <= 100:
        raise ValueError("Container limit must be between 1 and 100.")

    cutoff = int(time.time()) - hours * 3600

    with get_connection() as conn:
        rows = conn.execute("""
            WITH recent_containers AS (
                SELECT container_id, MAX(timestamp) AS latest_timestamp
                FROM container_metrics
                WHERE timestamp >= ?
                GROUP BY container_id
                ORDER BY latest_timestamp DESC, container_id
                LIMIT ?
            ),
            ranked_samples AS (
                SELECT
                    metrics.timestamp,
                    metrics.container_id,
                    metrics.container_name,
                    metrics.image,
                    metrics.status,
                    metrics.health_status,
                    metrics.cpu_percent,
                    metrics.memory_usage_bytes,
                    metrics.memory_limit_bytes,
                    metrics.network_rx_bytes,
                    metrics.network_tx_bytes,
                    metrics.restart_count,
                    metrics.started_at,
                    metrics.exit_code,
                    ROW_NUMBER() OVER (
                        PARTITION BY metrics.container_id
                        ORDER BY metrics.timestamp, metrics.id
                    ) AS sample_number,
                    COUNT(*) OVER (
                        PARTITION BY metrics.container_id
                    ) AS sample_count
                FROM container_metrics AS metrics
                JOIN recent_containers
                    ON recent_containers.container_id = metrics.container_id
                WHERE metrics.timestamp >= ?
            ),
            bucketed_samples AS (
                SELECT
                    ranked_samples.*,
                    CAST(
                        (sample_number - 1) * ? / sample_count AS INTEGER
                    ) AS sample_bucket
                FROM ranked_samples
            ),
            selected_samples AS (
                SELECT
                    bucketed_samples.*,
                    LAG(sample_bucket) OVER (
                        PARTITION BY container_id
                        ORDER BY sample_number
                    ) AS previous_bucket
                FROM bucketed_samples
            )
            SELECT timestamp, container_id, container_name, image,
                   status, health_status, cpu_percent, memory_usage_bytes,
                   memory_limit_bytes, network_rx_bytes, network_tx_bytes,
                   restart_count, started_at, exit_code
            FROM selected_samples
            WHERE sample_number = 1
               OR sample_number = sample_count
               OR sample_bucket != previous_bucket
            ORDER BY timestamp, container_name, container_id
        """, (cutoff, container_limit, cutoff, samples_per_container)).fetchall()

        return [dict(row) for row in rows]


def insert_container_metrics(containers, sampled_at=None):
    """Persist one timestamped Docker resource sample without changing schema."""
    timestamp = int(time.time()) if sampled_at is None else int(sampled_at)
    rows = [
        {
            "timestamp": timestamp,
            "container_id": container.get("full_id") or container.get("id"),
            "container_name": container.get("name") or "Unknown container",
            "image": container.get("image"),
            "status": container.get("status"),
            "health_status": container.get("health_status"),
            "cpu_percent": container.get("cpu_percent"),
            "memory_usage_bytes": container.get("memory_usage_bytes"),
            "memory_limit_bytes": container.get("memory_limit_bytes"),
            "network_rx_bytes": container.get("network_received_bytes"),
            "network_tx_bytes": container.get("network_transmitted_bytes"),
            "restart_count": container.get("restart_count"),
            "started_at": container.get("started_at"),
            "exit_code": container.get("exit_code"),
        }
        for container in containers
        if isinstance(container, dict)
        and (container.get("full_id") or container.get("id"))
    ]

    cutoff = timestamp - METRICS_RETENTION_DAYS * 86400
    with get_connection() as conn:
        if rows:
            conn.executemany("""
                INSERT INTO container_metrics (
                    timestamp, container_id, container_name, image,
                    status, health_status, cpu_percent,
                    memory_usage_bytes, memory_limit_bytes,
                    network_rx_bytes, network_tx_bytes, restart_count,
                    started_at, exit_code
                )
                VALUES (
                    :timestamp, :container_id, :container_name, :image,
                    :status, :health_status, :cpu_percent,
                    :memory_usage_bytes, :memory_limit_bytes,
                    :network_rx_bytes, :network_tx_bytes, :restart_count,
                    :started_at, :exit_code
                )
            """, rows)
        conn.execute(
            "DELETE FROM container_metrics WHERE timestamp < ?",
            (cutoff,),
        )


def get_events(hours=24, limit=50):
    """Return recent monitoring events for the requested period."""
    if not 1 <= hours <= METRICS_RETENTION_DAYS * 24:
        raise ValueError("Hours must be between 1 and 2160.")

    cutoff = int(time.time()) - hours * 3600

    with get_connection() as conn:
        rows = conn.execute("""
            SELECT timestamp, event_type, severity, title, description,
                   source, container_id, metric_name, metric_value,
                   threshold_value, resolved
            FROM events
            WHERE timestamp >= ?
            ORDER BY timestamp DESC
            LIMIT ?
        """, (cutoff, limit)).fetchall()

        return [dict(row) for row in rows]


def get_incident_records():
    """Return all monitoring and Docker events in one consistent shape."""
    with get_connection() as conn:
        monitoring_rows = conn.execute("""
            SELECT id, timestamp, resolved_timestamp, event_type, severity,
                   title, description, source, container_id, metric_name,
                   metric_value, threshold_value, resolved
            FROM events
            ORDER BY timestamp DESC, id DESC
        """).fetchall()
        # These state fields may describe a later inspection, not event time.
        docker_rows = conn.execute("""
            SELECT id, timestamp, event_type, container_id, container_name,
                   actor_attributes_json, status, exit_code, restart_count,
                   oom_killed, started_at, finished_at, error_message
            FROM docker_events
            ORDER BY timestamp DESC, id DESC
        """).fetchall()

    incidents = []
    for row in monitoring_rows:
        event = dict(row)
        incidents.append({
            "source": "monitoring",
            "record_id": event["id"],
            "timestamp": event["timestamp"],
            "resolved_timestamp": event["resolved_timestamp"],
            "event_type": event["event_type"],
            "summary": event["title"],
            "description": event["description"],
            "severity": event["severity"],
            "origin": event["source"],
            "container_id": event["container_id"],
            "metric_name": event["metric_name"],
            "metric_value": event["metric_value"],
            "threshold_value": event["threshold_value"],
            "resolved": (
                bool(event["resolved"]) if event["resolved"] is not None else None
            ),
        })

    for row in docker_rows:
        event = dict(row)
        try:
            attributes = json.loads(event["actor_attributes_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            logger.warning(
                "Ignoring invalid Docker event attributes for event id=%s",
                event["id"],
            )
            attributes = {}
        attributes = sanitize_docker_event_attributes(attributes)
        container_name = event["container_name"] or attributes.get("name")
        attributes.pop("name", None)
        incidents.append({
            "source": "docker",
            "record_id": event["id"],
            "timestamp": event["timestamp"],
            "resolved_timestamp": None,
            "event_type": event["event_type"],
            "summary": None,
            "description": None,
            "severity": None,
            "origin": None,
            "container_name": container_name,
            "container_id": event["container_id"],
            "metric_name": None,
            "metric_value": None,
            "threshold_value": None,
            "resolved": None,
            "event_details": attributes,
            "inspection": {
                "status": event["status"],
                "exit_code": event["exit_code"],
                "restart_count": event["restart_count"],
                "oom_killed": event["oom_killed"],
                "started_at": event["started_at"],
                "finished_at": event["finished_at"],
                "error_message": event["error_message"],
            },
        })

    return sorted(
        incidents,
        key=lambda incident: incident["timestamp"] or 0,
        reverse=True,
    )


def count_incidents():
    """Count stored real incidents by source and combined."""
    with get_connection() as conn:
        monitoring_count = conn.execute(
            "SELECT COUNT(*) FROM events"
        ).fetchone()[0]
        docker_count = conn.execute(
            "SELECT COUNT(*) FROM docker_events"
        ).fetchone()[0]

    return {
        "monitoring": monitoring_count,
        "docker": docker_count,
        "total": monitoring_count + docker_count,
    }


def insert_docker_event(event):
    """Persist event-time Docker data without attributing later inspection state."""
    event = dict(event)
    try:
        attributes = json.loads(event.get("actor_attributes_json") or "{}")
    except json.JSONDecodeError:
        logger.warning("Discarding invalid Docker event attributes JSON")
        attributes = {}
    attributes = sanitize_docker_event_attributes(attributes)
    event["actor_attributes_json"] = json.dumps(
        attributes,
        separators=(",", ":"),
        sort_keys=True,
    )
    event["container_name"] = attributes.get("name")

    with get_connection() as conn:
        cursor = conn.execute("""
            INSERT OR IGNORE INTO docker_events (
                event_key, timestamp, event_time_nanoseconds, event_type,
                container_id, container_name, actor_attributes_json
            )
            VALUES (
                :event_key, :timestamp, :event_time_nanoseconds, :event_type,
                :container_id, :container_name, :actor_attributes_json
            )
        """, event)
        return cursor.rowcount == 1


def get_docker_events(hours=24, limit=50, container_id=None):
    """Return recent Docker lifecycle events for AI context and API consumers."""
    if not 1 <= hours <= METRICS_RETENTION_DAYS * 24:
        raise ValueError("Hours must be between 1 and 2160.")

    cutoff = int(time.time()) - hours * 3600
    query = """
        SELECT timestamp, event_time_nanoseconds, event_type,
               container_id, container_name, actor_attributes_json,
               status, exit_code, restart_count, oom_killed,
               started_at, finished_at, error_message
        FROM docker_events
        WHERE timestamp >= ?
    """
    params = [cutoff]
    if container_id is not None:
        query += " AND container_id = ?"
        params.append(container_id)
    query += " ORDER BY timestamp DESC, id DESC LIMIT ?"
    params.append(limit)

    with get_connection() as conn:
        rows = conn.execute(query, params).fetchall()

        events = []
        for row in rows:
            event = dict(row)
            attributes_json = event.pop("actor_attributes_json")
            try:
                stored_attributes = json.loads(attributes_json or "{}")
            except json.JSONDecodeError:
                logger.exception(
                    "Stored Docker event has invalid actor attributes JSON"
                )
                stored_attributes = {}
            event["event_attributes"] = sanitize_docker_event_attributes(
                stored_attributes
            )
            legacy_inspection = {
                key: event.pop(key)
                for key in (
                    "status",
                    "exit_code",
                    "restart_count",
                    "oom_killed",
                    "started_at",
                    "finished_at",
                    "error_message",
                )
            }
            if any(value is not None for value in legacy_inspection.values()):
                event["legacy_post_event_inspection"] = {
                    "source": "post-event container inspection",
                    "inspection_time": None,
                    "state": legacy_inspection,
                }
            events.append(event)

        return events


def get_docker_event_collection_state():
    """Initialize and return the persisted Docker event collection window."""
    with get_connection() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO docker_event_collector_state (
                id, collection_started_at
            )
            VALUES (1, ?)
        """, (int(time.time()),))
        row = conn.execute("""
            SELECT collection_started_at, last_success_at, last_error_at,
                   last_error
            FROM docker_event_collector_state
            WHERE id = 1
        """).fetchone()
        return dict(row)


def record_docker_event_poll_success(successful_until):
    with get_connection() as conn:
        conn.execute("""
            UPDATE docker_event_collector_state
            SET last_success_at = ?, last_error_at = NULL, last_error = NULL
            WHERE id = 1
        """, (successful_until,))


def record_docker_event_poll_failure(error, failed_at=None):
    with get_connection() as conn:
        conn.execute("""
            UPDATE docker_event_collector_state
            SET last_error_at = ?, last_error = ?
            WHERE id = 1
        """, (
            failed_at if failed_at is not None else int(time.time()),
            str(error)[:1000],
        ))


def get_insights(limit=20):
    """Return the most recently generated AI insights."""
    if not 1 <= limit <= 100:
        raise ValueError("Limit must be between 1 and 100.")

    with get_connection() as conn:
        rows = conn.execute("""
            SELECT id, created_at, period_start, period_end,
                   insight_type, severity, title, explanation,
                   recommendation, evidence_json, model_name
            FROM insights
            ORDER BY created_at DESC, id DESC
            LIMIT ?
        """, (limit,)).fetchall()

        return [dict(row) for row in rows]

def save_incident_embeddings(chunks):
    """Save RAG incident embeddings to the database."""
    now = int(time.time())

    with get_connection() as conn:
        for chunk in chunks:
            conn.execute("""
                INSERT OR REPLACE INTO incident_embeddings (
                    source, record_id, text, embedding,timestamp, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                chunk["source"],
                chunk["record_id"],
                chunk["text"],
                json.dumps(chunk["embedding"]),
                chunk.get("timestamp"),
                now,
            ))


def get_incident_embeddings():
    """Load stored incident chunks and their embedding vectors."""

    with get_connection() as conn:
        rows = conn.execute("""
            SELECT source, record_id, text, embedding,timestamp, created_at
            FROM incident_embeddings
            ORDER BY created_at DESC
            """).fetchall()
    
    chunks = []
    for row in rows:
        chunk = dict(row)
        try:
            chunk["embedding"] = json.loads(chunk["embedding"])
        except (json.JSONDecodeError, TypeError):
            logger.warning(
                "Ignoring incident embedding with invalid JSON: %s",
                chunk,
            )
            continue
        chunks.append(chunk)
    return chunks
    

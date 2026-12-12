import logging
import os
import socket
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from .main import (
    connect,
    initialize_database,
    process_document,
    process_invoice_extraction,
    process_semantic_index,
    timestamp,
)

logger = logging.getLogger(__name__)
WORKER_ID = f"{socket.gethostname()}-{uuid.uuid4()}"


def _claim_job(worker_id: str, lease_seconds: int) -> dict | None:
    now = timestamp()
    lease_until = (
        datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)
    ).isoformat()
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        expired_jobs = connection.execute(
            """
            SELECT * FROM processing_jobs
            WHERE status = 'running' AND locked_until <= ?
            """,
            (now,),
        ).fetchall()
        for job in expired_jobs:
            message = "Worker lease expired"
            if job["attempts"] >= job["max_attempts"]:
                message = "Worker lease expired after maximum attempts"
                connection.execute(
                    """
                    UPDATE processing_jobs
                    SET status = 'failed', worker_id = NULL, locked_until = NULL,
                        last_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (message, now, job["id"]),
                )
                if job["job_type"] == "invoice_extraction":
                    connection.execute(
                        """
                        UPDATE documents
                        SET extraction_status = 'failed', extraction_error = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (message, now, job["document_id"]),
                    )
                elif job["job_type"] == "semantic_index":
                    connection.execute(
                        """
                        UPDATE documents
                        SET semantic_status = 'failed', semantic_error = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (message, now, job["document_id"]),
                    )
                else:
                    connection.execute(
                        """
                        UPDATE documents
                        SET status = 'failed', error_message = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (message, now, job["document_id"]),
                    )
                history_status = "job_failed"
            else:
                connection.execute(
                    """
                    UPDATE processing_jobs
                    SET status = 'queued', worker_id = NULL, locked_until = NULL,
                        available_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, now, job["id"]),
                )
                if job["job_type"] == "invoice_extraction":
                    connection.execute(
                        """
                        UPDATE documents
                        SET extraction_status = 'queued', updated_at = ?
                        WHERE id = ?
                        """,
                        (now, job["document_id"]),
                    )
                elif job["job_type"] == "semantic_index":
                    connection.execute(
                        """
                        UPDATE documents
                        SET semantic_status = 'queued', updated_at = ?
                        WHERE id = ?
                        """,
                        (now, job["document_id"]),
                    )
                else:
                    connection.execute(
                        """
                        UPDATE documents SET status = 'queued', updated_at = ?
                        WHERE id = ?
                        """,
                        (now, job["document_id"]),
                    )
                history_status = "job_recovered"
            connection.execute(
                """
                INSERT INTO processing_history (document_id, status, message, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (job["document_id"], history_status, message, now),
            )

        row = connection.execute(
            """
            SELECT * FROM processing_jobs
            WHERE status = 'queued' AND available_at <= ?
            ORDER BY CASE job_type
                WHEN 'document' THEN 0
                WHEN 'invoice_extraction' THEN 1
                ELSE 2
            END, created_at, id
            LIMIT 1
            """,
            (now,),
        ).fetchone()
        if row is None:
            return None

        connection.execute(
            """
            UPDATE processing_jobs
            SET status = 'running', attempts = attempts + 1, worker_id = ?,
                locked_until = ?, updated_at = ?
            WHERE id = ? AND status = 'queued'
            """,
            (worker_id, lease_until, now, row["id"]),
        )
        return {**dict(row), "attempts": row["attempts"] + 1}


def _heartbeat(job_id: str, worker_id: str, lease_seconds: int, stop: threading.Event) -> None:
    interval = max(1, lease_seconds // 3)
    while not stop.wait(interval):
        now = datetime.now(timezone.utc)
        try:
            with connect() as connection:
                cursor = connection.execute(
                    """
                    UPDATE processing_jobs
                    SET locked_until = ?, updated_at = ?
                    WHERE id = ? AND status = 'running' AND worker_id = ?
                    """,
                    (
                        (now + timedelta(seconds=lease_seconds)).isoformat(),
                        now.isoformat(),
                        job_id,
                        worker_id,
                    ),
                )
            if cursor.rowcount == 0:
                logger.warning("Lost lease for processing job %s", job_id)
                return
        except sqlite3.Error:
            logger.exception("Could not renew lease for processing job %s", job_id)


def _complete_job(job: dict, worker_id: str) -> None:
    now = timestamp()
    with connect() as connection:
        cursor = connection.execute(
            """
            UPDATE processing_jobs
            SET status = 'completed', worker_id = NULL, locked_until = NULL,
                last_error = NULL, updated_at = ?
            WHERE id = ? AND status = 'running' AND worker_id = ?
            """,
            (now, job["id"], worker_id),
        )
    if cursor.rowcount != 1:
        raise RuntimeError(f"Worker no longer owns processing job {job['id']}")


def _fail_job(
    job: dict,
    worker_id: str,
    error: Exception,
    retry_delay_seconds: float,
) -> None:
    now = datetime.now(timezone.utc)
    message = str(error) or error.__class__.__name__
    retry = job["attempts"] < job["max_attempts"]
    with connect() as connection:
        if retry:
            delay = retry_delay_seconds * (2 ** (job["attempts"] - 1))
            available_at = (now + timedelta(seconds=delay)).isoformat()
            cursor = connection.execute(
                """
                UPDATE processing_jobs
                SET status = 'queued', available_at = ?, worker_id = NULL,
                    locked_until = NULL, last_error = ?, updated_at = ?
                WHERE id = ? AND status = 'running' AND worker_id = ?
                """,
                (available_at, message, now.isoformat(), job["id"], worker_id),
            )
            if cursor.rowcount != 1:
                logger.warning("Worker no longer owns processing job %s", job["id"])
                return
            if job["job_type"] == "invoice_extraction":
                cursor = connection.execute(
                    """
                    UPDATE documents
                    SET extraction_status = 'queued', extraction_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (message, now.isoformat(), job["document_id"]),
                )
            elif job["job_type"] == "semantic_index":
                cursor = connection.execute(
                    """
                    UPDATE documents
                    SET semantic_status = 'queued', semantic_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (message, now.isoformat(), job["document_id"]),
                )
            else:
                cursor = connection.execute(
                    """
                    UPDATE documents
                    SET status = 'queued', error_message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (message, now.isoformat(), job["document_id"]),
                )
            event_status = "retry_scheduled"
            event_message = f"Retry {job['attempts']} scheduled: {message}"
        else:
            cursor = connection.execute(
                """
                UPDATE processing_jobs
                SET status = 'failed', worker_id = NULL, locked_until = NULL,
                    last_error = ?, updated_at = ?
                WHERE id = ? AND status = 'running' AND worker_id = ?
                """,
                (message, now.isoformat(), job["id"], worker_id),
            )
            if cursor.rowcount != 1:
                logger.warning("Worker no longer owns processing job %s", job["id"])
                return
            if job["job_type"] == "invoice_extraction":
                connection.execute(
                    """
                    UPDATE documents
                    SET extraction_status = 'failed', extraction_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (message, now.isoformat(), job["document_id"]),
                )
            elif job["job_type"] == "semantic_index":
                connection.execute(
                    """
                    UPDATE documents
                    SET semantic_status = 'failed', semantic_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (message, now.isoformat(), job["document_id"]),
                )
            else:
                connection.execute(
                    """
                    UPDATE documents
                    SET status = 'failed', error_message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (message, now.isoformat(), job["document_id"]),
                )
            event_status = "job_failed"
            event_message = f"Job failed after {job['attempts']} attempt(s): {message}"
        connection.execute(
            """
            INSERT INTO processing_history (document_id, status, message, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (job["document_id"], event_status, event_message, now.isoformat()),
        )


def run_one_job(
    worker_id: str | None = None,
    lease_seconds: int = 300,
    retry_delay_seconds: float = 5,
) -> bool:
    worker_id = worker_id or WORKER_ID
    job = _claim_job(worker_id, lease_seconds)
    if job is None:
        return False

    stop_heartbeat = threading.Event()
    heartbeat = threading.Thread(
        target=_heartbeat,
        args=(job["id"], worker_id, lease_seconds, stop_heartbeat),
        daemon=True,
    )
    heartbeat.start()
    try:
        if job["job_type"] == "document":
            process_document(job["document_id"])
        elif job["job_type"] == "invoice_extraction":
            process_invoice_extraction(job["document_id"])
        elif job["job_type"] == "semantic_index":
            process_semantic_index(job["document_id"])
        else:
            raise ValueError(f"Unknown processing job type: {job['job_type']}")
        _complete_job(job, worker_id)
    except Exception as error:
        logger.exception("Processing job %s failed", job["id"])
        _fail_job(job, worker_id, error, retry_delay_seconds)
    finally:
        stop_heartbeat.set()
        heartbeat.join(timeout=2)
    return True


def run_worker(poll_interval: float = 1) -> None:
    initialize_database()
    logger.info("Document processing worker %s started", WORKER_ID)
    while True:
        if not run_one_job():
            time.sleep(poll_interval)


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    run_worker()

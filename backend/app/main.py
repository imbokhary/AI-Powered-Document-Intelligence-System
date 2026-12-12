import json
import logging
import os
import sqlite3
import uuid
from collections.abc import Generator
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, ConfigDict

from .processor import extract_text
from .invoice_extractor import InvoiceData, extract_invoice_data, validate_extraction
from .semantic_search import (
    EMBEDDING_MODEL,
    EmbeddingUnavailableError,
    embed_text,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = {
    ".pdf",
    ".jpg",
    ".jpeg",
    ".png",
    ".tif",
    ".tiff",
    ".xlsx",
    ".xls",
    ".csv",
}
MAX_FILE_SIZE = 25 * 1024 * 1024
MAX_FILES_PER_UPLOAD = 20
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class LineItemCorrection(BaseModel):
    description: str
    quantity: float
    unit_price: float
    total_price: float


class InvoiceCorrections(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_number: str | None = None
    invoice_date: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    subtotal: float | None = None
    tax: float | None = None
    total: float | None = None
    currency: str | None = None
    line_items: list[LineItemCorrection] | None = None


def data_directory() -> Path:
    return Path(os.getenv("DOCUMENT_INTEL_DATA_DIR", str(PROJECT_ROOT / "data"))).resolve()


def database_path() -> Path:
    return data_directory() / "documents.sqlite3"


def uploads_directory() -> Path:
    return data_directory() / "uploads"


@contextmanager
def connect() -> Generator[sqlite3.Connection, None, None]:
    connection = sqlite3.connect(database_path(), timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize_database() -> None:
    data_directory().mkdir(parents=True, exist_ok=True)
    with connect() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                content_type TEXT,
                file_path TEXT NOT NULL,
                status TEXT NOT NULL,
                extracted_text TEXT NOT NULL DEFAULT '',
                extracted_data TEXT NOT NULL DEFAULT '{}',
                validation_errors TEXT NOT NULL DEFAULT '[]',
                extraction_status TEXT NOT NULL DEFAULT 'not_started',
                extraction_error TEXT,
                semantic_status TEXT NOT NULL DEFAULT 'not_started',
                semantic_error TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS processing_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                document_id TEXT NOT NULL REFERENCES documents(id),
                status TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS processing_jobs (
                id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL REFERENCES documents(id),
                job_type TEXT NOT NULL,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                available_at TEXT NOT NULL,
                locked_until TEXT,
                worker_id TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS document_embeddings (
                document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
                model_name TEXT NOT NULL,
                vector TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_documents_created_at
                ON documents(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_processing_history_document
                ON processing_history(document_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_processing_jobs_ready
                ON processing_jobs(status, available_at, created_at);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_processing_jobs_active
                ON processing_jobs(document_id, job_type)
                WHERE status IN ('queued', 'running');
            """
        )
        columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(documents)")
        }
        if "extraction_status" not in columns:
            connection.execute(
                "ALTER TABLE documents ADD COLUMN extraction_status "
                "TEXT NOT NULL DEFAULT 'not_started'"
            )
        if "extraction_error" not in columns:
            connection.execute(
                "ALTER TABLE documents ADD COLUMN extraction_error TEXT"
            )
        if "semantic_status" not in columns:
            connection.execute(
                "ALTER TABLE documents ADD COLUMN semantic_status "
                "TEXT NOT NULL DEFAULT 'not_started'"
            )
        if "semantic_error" not in columns:
            connection.execute("ALTER TABLE documents ADD COLUMN semantic_error TEXT")


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def enqueue_job(
    connection: sqlite3.Connection,
    document_id: str,
    job_type: str,
    max_attempts: int = 3,
) -> str:
    job_id = str(uuid.uuid4())
    now = timestamp()
    connection.execute(
        """
        INSERT INTO processing_jobs (
            id, document_id, job_type, status, max_attempts, available_at,
            created_at, updated_at
        ) VALUES (?, ?, ?, 'queued', ?, ?, ?, ?)
        """,
        (job_id, document_id, job_type, max_attempts, now, now, now),
    )
    return job_id


def _normalized_key(value: object) -> str:
    return " ".join(str(value).casefold().split()) if value is not None else ""


def find_duplicate_documents(
    connection: sqlite3.Connection,
    document_id: str,
    extracted_data: dict,
) -> list[dict]:
    invoice_number = _normalized_key(extracted_data.get("invoice_number"))
    supplier_name = _normalized_key(extracted_data.get("supplier_name"))
    if not invoice_number or not supplier_name:
        return []

    rows = connection.execute(
        """
        SELECT id, filename, extracted_data, updated_at
        FROM documents
        WHERE id != ? AND extraction_status = 'completed'
        """,
        (document_id,),
    ).fetchall()
    duplicates = []
    for row in rows:
        candidate = json.loads(row["extracted_data"])
        if (
            _normalized_key(candidate.get("invoice_number")) == invoice_number
            and _normalized_key(candidate.get("supplier_name")) == supplier_name
        ):
            duplicates.append({
                "id": row["id"],
                "filename": row["filename"],
                "updated_at": row["updated_at"],
            })
    return duplicates


def compare_extracted_values(left: dict, right: dict) -> dict:
    mismatches = []
    compared_fields = []
    skipped_fields = []
    numeric_fields = {"subtotal", "tax", "total"}

    for field in (
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "subtotal",
        "tax",
        "total",
        "currency",
        "line_items",
    ):
        left_value = left.get(field)
        right_value = right.get(field)
        if left_value is None or right_value is None:
            skipped_fields.append(field)
            continue
        if field == "line_items" and (not left_value or not right_value):
            skipped_fields.append(field)
            continue

        compared_fields.append(field)
        if field in numeric_fields:
            matches = abs(float(left_value) - float(right_value)) <= 0.01
        elif field == "line_items":
            def canonical_items(items: list[dict]) -> list[tuple]:
                return sorted(
                    (
                        _normalized_key(item.get("description")),
                        item.get("quantity"),
                        round(float(item.get("unit_price", 0)), 2),
                        round(float(item.get("total_price", 0)), 2),
                    )
                    for item in items
                )

            matches = canonical_items(left_value) == canonical_items(right_value)
        else:
            matches = _normalized_key(left_value) == _normalized_key(right_value)
        if not matches:
            mismatches.append({
                "field": field,
                "left_value": left_value,
                "right_value": right_value,
            })

    if mismatches:
        status = "mismatch"
    elif compared_fields:
        status = "matched"
    else:
        status = "insufficient_data"
    return {
        "status": status,
        "compared_fields": compared_fields,
        "skipped_fields": skipped_fields,
        "mismatches": mismatches,
    }


def record_event(
    document_id: str, status: str, message: str, extracted_text: str | None = None
) -> None:
    now = timestamp()
    with connect() as connection:
        if extracted_text is None:
            connection.execute(
                """
                UPDATE documents
                SET status = ?, error_message = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, message if status == "failed" else None, now, document_id),
            )
        else:
            connection.execute(
                """
                UPDATE documents
                SET status = ?, extracted_text = ?, error_message = NULL, updated_at = ?
                WHERE id = ?
                """,
                (status, extracted_text, now, document_id),
            )
        connection.execute(
            """
            INSERT INTO processing_history (document_id, status, message, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (document_id, status, message, now),
        )


def process_document(document_id: str) -> None:
    with connect() as connection:
        document = connection.execute(
            "SELECT file_path FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
    if document is None:
        raise RuntimeError(f"Queued document {document_id} no longer exists")

    record_event(document_id, "processing", "Document processing started")
    try:
        extracted_text = extract_text(Path(document["file_path"]))
    except Exception as error:
        logger.exception("Document processing failed for %s", document_id)
        record_event(document_id, "failed", str(error) or error.__class__.__name__)
        raise

    record_event(
        document_id,
        "completed",
        "Text extraction completed",
        extracted_text=extracted_text,
    )
    now = timestamp()
    with connect() as connection:
        connection.execute(
            """
            UPDATE documents
            SET semantic_status = 'queued', semantic_error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now, document_id),
        )
        active_index_job = connection.execute(
            """
            SELECT 1 FROM processing_jobs
            WHERE document_id = ? AND job_type = 'semantic_index'
                AND status IN ('queued', 'running')
            """,
            (document_id,),
        ).fetchone()
        if active_index_job is None:
            enqueue_job(connection, document_id, "semantic_index")
            connection.execute(
                """
                INSERT INTO processing_history (document_id, status, message, created_at)
                VALUES (?, 'semantic_queued', 'Semantic index queued', ?)
                """,
                (document_id, now),
            )


def process_semantic_index(document_id: str) -> None:
    with connect() as connection:
        row = connection.execute(
            "SELECT extracted_text FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
    if row is None:
        raise RuntimeError(f"Queued semantic index for missing document {document_id}")

    now = timestamp()
    with connect() as connection:
        connection.execute(
            """
            UPDATE documents
            SET semantic_status = 'processing', semantic_error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now, document_id),
        )
        connection.execute(
            """
            INSERT INTO processing_history (document_id, status, message, created_at)
            VALUES (?, 'semantic_indexing', 'Semantic indexing started', ?)
            """,
            (document_id, now),
        )

    try:
        vector = embed_text(row["extracted_text"])
    except Exception as error:
        logger.exception("Semantic indexing failed for %s", document_id)
        now = timestamp()
        message = str(error) or error.__class__.__name__
        with connect() as connection:
            connection.execute(
                """
                UPDATE documents
                SET semantic_status = 'failed', semantic_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (message, now, document_id),
            )
            connection.execute(
                """
                INSERT INTO processing_history (document_id, status, message, created_at)
                VALUES (?, 'semantic_failed', ?, ?)
                """,
                (document_id, message, now),
            )
        raise

    now = timestamp()
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO document_embeddings (document_id, model_name, vector, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(document_id) DO UPDATE SET
                model_name = excluded.model_name,
                vector = excluded.vector,
                updated_at = excluded.updated_at
            """,
            (document_id, EMBEDDING_MODEL, json.dumps(vector), now),
        )
        connection.execute(
            """
            UPDATE documents
            SET semantic_status = 'completed', semantic_error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now, document_id),
        )
        connection.execute(
            """
            INSERT INTO processing_history (document_id, status, message, created_at)
            VALUES (?, 'semantic_completed', 'Semantic indexing completed', ?)
            """,
            (document_id, now),
        )


def process_invoice_extraction(document_id: str) -> None:
    with connect() as connection:
        row = connection.execute(
            "SELECT extracted_text FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
    if row is None:
        raise RuntimeError(f"Queued invoice extraction for missing document {document_id}")

    now = timestamp()
    with connect() as connection:
        connection.execute(
            """
            UPDATE documents
            SET extraction_status = 'processing', extraction_error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now, document_id),
        )
        connection.execute(
            """
            INSERT INTO processing_history (document_id, status, message, created_at)
            VALUES (?, 'extracting', 'Invoice extraction started', ?)
            """,
            (document_id, now),
        )

    try:
        result = extract_invoice_data(row["extracted_text"])
    except Exception as error:
        logger.exception("Invoice extraction failed for %s", document_id)
        now = timestamp()
        message = str(error) or error.__class__.__name__
        with connect() as connection:
            connection.execute(
                """
                UPDATE documents
                SET extraction_status = 'failed', extraction_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (message, now, document_id),
            )
            connection.execute(
                """
                INSERT INTO processing_history (document_id, status, message, created_at)
                VALUES (?, 'extraction_failed', ?, ?)
                """,
                (document_id, message, now),
            )
        raise

    with connect() as connection:
        duplicates = find_duplicate_documents(connection, document_id, result["extracted_data"])
    if duplicates:
        result["validation_errors"].append({
            "field": "duplicate_invoice",
            "message": f"Invoice matches {len(duplicates)} previously processed document(s)",
            "related_document_ids": [duplicate["id"] for duplicate in duplicates],
        })

    now = timestamp()
    with connect() as connection:
        connection.execute(
            """
            UPDATE documents
            SET extracted_data = ?, validation_errors = ?, extraction_status = 'completed',
                extraction_error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(result["extracted_data"]),
                json.dumps(result["validation_errors"]),
                now,
                document_id,
            ),
        )
        connection.execute(
            """
            INSERT INTO processing_history (document_id, status, message, created_at)
            VALUES (?, 'extraction_completed', 'Invoice extraction completed', ?)
            """,
            (document_id, now),
        )


def document_payload(row: sqlite3.Row, include_text: bool = False) -> dict:
    result = {
        "id": row["id"],
        "filename": row["filename"],
        "content_type": row["content_type"],
        "status": row["status"],
        "extracted_data": json.loads(row["extracted_data"]),
        "validation_errors": json.loads(row["validation_errors"]),
        "extraction_status": row["extraction_status"],
        "extraction_error": row["extraction_error"],
        "semantic_status": row["semantic_status"],
        "semantic_error": row["semantic_error"],
        "error_message": row["error_message"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if include_text:
        result["extracted_text"] = row["extracted_text"]
    return result


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database()
    yield


app = FastAPI(
    title="AI-Powered Document Intelligence API",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/api/documents", status_code=202)
async def upload_documents(
    files: list[UploadFile] = File(...),
) -> dict:
    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required")
    if len(files) > MAX_FILES_PER_UPLOAD:
        raise HTTPException(
            status_code=400,
            detail=f"A maximum of {MAX_FILES_PER_UPLOAD} files can be uploaded at once",
        )

    for file in files:
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in SUPPORTED_EXTENSIONS:
            raise HTTPException(
                status_code=415,
                detail=f"Unsupported file format for {file.filename or 'unnamed file'}",
            )

    uploads_directory().mkdir(parents=True, exist_ok=True)
    accepted = []
    for file in files:
        content = await file.read(MAX_FILE_SIZE + 1)
        if len(content) > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=413,
                detail=f"{file.filename} exceeds the 25 MB per-file limit",
            )

        document_id = str(uuid.uuid4())
        stored_path = uploads_directory() / f"{document_id}{Path(file.filename or '').suffix.lower()}"
        stored_path.write_bytes(content)
        now = timestamp()
        with connect() as connection:
            connection.execute(
                """
                INSERT INTO documents (
                    id, filename, content_type, file_path, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'queued', ?, ?)
                """,
                (
                    document_id,
                    Path(file.filename or "unnamed").name,
                    file.content_type,
                    str(stored_path),
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO processing_history (document_id, status, message, created_at)
                VALUES (?, 'queued', 'Document accepted for processing', ?)
                """,
                (document_id, now),
            )
            enqueue_job(connection, document_id, "document")
        accepted.append({"id": document_id, "filename": Path(file.filename or "unnamed").name})

    return {"documents": accepted}


@app.get("/api/documents")
def list_documents() -> dict:
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT * FROM documents
            ORDER BY created_at DESC
            LIMIT 100
            """
        ).fetchall()
    return {"documents": [document_payload(row) for row in rows]}


@app.get("/api/documents/search")
def search_documents(
    q: str = Query(..., min_length=1, max_length=200),
    status: str | None = None,
) -> dict:
    query = q.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Search query cannot be blank")
    pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    sql = """
        SELECT * FROM documents
        WHERE (filename LIKE ? ESCAPE '\\'
            OR extracted_text LIKE ? ESCAPE '\\'
            OR extracted_data LIKE ? ESCAPE '\\')
    """
    parameters: list[str] = [pattern, pattern, pattern]
    if status:
        sql += " AND status = ?"
        parameters.append(status)
    sql += " ORDER BY created_at DESC LIMIT 100"
    with connect() as connection:
        rows = connection.execute(sql, parameters).fetchall()
    return {"documents": [document_payload(row) for row in rows]}


@app.get("/api/documents/semantic-search")
def semantic_search_documents(
    q: str = Query(..., min_length=1, max_length=500),
    limit: int = Query(10, ge=1, le=50),
) -> dict:
    query = q.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Search query cannot be blank")
    try:
        query_vector = embed_text(query)
    except EmbeddingUnavailableError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

    with connect() as connection:
        rows = connection.execute(
            """
            SELECT documents.*, document_embeddings.vector
            FROM document_embeddings
            JOIN documents ON documents.id = document_embeddings.document_id
            WHERE document_embeddings.model_name = ?
                AND documents.status = 'completed'
                AND documents.semantic_status = 'completed'
            """,
            (EMBEDDING_MODEL,),
        ).fetchall()
    scored = []
    for row in rows:
        vector = json.loads(row["vector"])
        if len(vector) != len(query_vector):
            continue
        score = sum(float(left) * float(right) for left, right in zip(query_vector, vector))
        result = document_payload(row)
        result["similarity"] = score
        scored.append(result)
    scored.sort(key=lambda result: result["similarity"], reverse=True)
    return {"query": query, "documents": scored[:limit]}


@app.post("/api/documents/{document_id}/semantic-reindex", status_code=202)
def reindex_document_semantics(document_id: str) -> dict:
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT status FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
        if row["status"] != "completed":
            raise HTTPException(
                status_code=409, detail="Document text extraction has not completed"
            )
        active_job = connection.execute(
            """
            SELECT 1 FROM processing_jobs
            WHERE document_id = ? AND job_type = 'semantic_index'
                AND status IN ('queued', 'running')
            """,
            (document_id,),
        ).fetchone()
        if active_job:
            raise HTTPException(
                status_code=409, detail="Semantic indexing is already in progress"
            )
        now = timestamp()
        connection.execute(
            """
            UPDATE documents
            SET semantic_status = 'queued', semantic_error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now, document_id),
        )
        enqueue_job(connection, document_id, "semantic_index")
        connection.execute(
            """
            INSERT INTO processing_history (document_id, status, message, created_at)
            VALUES (?, 'semantic_queued', 'Semantic index queued for rebuild', ?)
            """,
            (document_id, now),
        )
    return {"document_id": document_id, "semantic_status": "queued"}


@app.get("/api/documents/{document_id}/status")
def get_document_status(document_id: str) -> dict:
    with connect() as connection:
        row = connection.execute(
            """
            SELECT id, status, error_message, semantic_status, semantic_error, updated_at
            FROM documents WHERE id = ?
            """,
            (document_id,),
        ).fetchone()
        job = connection.execute(
            """
            SELECT id, job_type, status, attempts, max_attempts, last_error, updated_at
            FROM processing_jobs WHERE document_id = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (document_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Document not found")
    result = dict(row)
    result["latest_job"] = dict(job) if job else None
    return result


@app.get("/api/documents/{document_id}")
def get_document(document_id: str) -> dict:
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
        history = connection.execute(
            """
            SELECT status, message, created_at
            FROM processing_history
            WHERE document_id = ?
            ORDER BY id
            """,
            (document_id,),
        ).fetchall()
    result = document_payload(row, include_text=True)
    result["processing_history"] = [dict(event) for event in history]
    return result


@app.post("/api/documents/{document_id}/reprocess", status_code=202)
def reprocess_document(document_id: str) -> dict:
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT id, status, extraction_status
            FROM documents WHERE id = ?
            """,
            (document_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
        if row["status"] in {"queued", "processing"} or row["extraction_status"] in {
            "queued",
            "processing",
        }:
            raise HTTPException(
                status_code=409, detail="Document is already being processed"
            )
        active_job = connection.execute(
            """
            SELECT 1 FROM processing_jobs
            WHERE document_id = ? AND status IN ('queued', 'running')
            LIMIT 1
            """,
            (document_id,),
        ).fetchone()
        if active_job:
            raise HTTPException(
                status_code=409, detail="A document job is still running"
            )
        connection.execute(
            "DELETE FROM document_embeddings WHERE document_id = ?", (document_id,)
        )
        now = timestamp()
        connection.execute(
            """
            UPDATE documents
            SET status = 'queued', extracted_text = '', extracted_data = '{}',
                validation_errors = '[]', extraction_status = 'not_started',
                extraction_error = NULL, semantic_status = 'not_started',
                semantic_error = NULL, error_message = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now, document_id),
        )
        enqueue_job(connection, document_id, "document")
        connection.execute(
            """
            INSERT INTO processing_history (document_id, status, message, created_at)
            VALUES (?, 'queued', 'Document queued for reprocessing', ?)
            """,
            (document_id, now),
        )
    return {"id": document_id, "status": "queued"}


@app.post("/api/documents/{document_id}/extract", status_code=202)
def extract_invoice(document_id: str) -> dict:
    """Extract invoice data from a document's extracted text."""
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """
            SELECT id, extracted_text, status, extraction_status
            FROM documents WHERE id = ?
            """,
            (document_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
        if row["status"] != "completed":
            raise HTTPException(
                status_code=409, detail="Document text extraction has not completed"
            )
        if not row["extracted_text"]:
            raise HTTPException(
                status_code=400, detail="No extracted text available for this document"
            )
        if row["extraction_status"] in {"queued", "processing"}:
            raise HTTPException(
                status_code=409, detail="Invoice extraction is already running"
            )

        now = timestamp()
        connection.execute(
            """
            UPDATE documents
            SET extraction_status = 'queued', extraction_error = NULL, updated_at = ?
            WHERE id = ?
            """,
            (now, document_id),
        )
        enqueue_job(connection, document_id, "invoice_extraction")
        connection.execute(
            """
            INSERT INTO processing_history (document_id, status, message, created_at)
            VALUES (?, 'extraction_queued', 'Invoice extraction queued', ?)
            """,
            (document_id, now),
        )
    return {"id": document_id, "extraction_status": "queued"}


@app.get("/api/documents/{document_id}/extract-status")
def get_extract_status(document_id: str) -> dict:
    """Get the extraction status for a document."""
    with connect() as connection:
        row = connection.execute(
            """
            SELECT extracted_data, validation_errors, status, extraction_status,
                   extraction_error, updated_at
            FROM documents WHERE id = ?
            """,
            (document_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Document not found")
    
    return {
        "document_id": document_id,
        "status": row["extraction_status"],
        "document_status": row["status"],
        "extraction_error": row["extraction_error"],
        "extracted_data": json.loads(row["extracted_data"]),
        "validation_errors": json.loads(row["validation_errors"]),
        "last_updated": row["updated_at"],
    }


@app.get("/api/documents/{document_id}/duplicates")
def get_document_duplicates(document_id: str) -> dict:
    with connect() as connection:
        row = connection.execute(
            """
            SELECT extracted_data, extraction_status
            FROM documents WHERE id = ?
            """,
            (document_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
        if row["extraction_status"] != "completed":
            raise HTTPException(
                status_code=409, detail="Invoice extraction has not completed"
            )
        duplicates = find_duplicate_documents(
            connection, document_id, json.loads(row["extracted_data"])
        )
    return {"document_id": document_id, "duplicates": duplicates}


@app.patch("/api/documents/{document_id}/corrections")
def correct_invoice_data(document_id: str, corrections: InvoiceCorrections) -> dict:
    changes = corrections.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=400, detail="Provide at least one corrected field")

    now = timestamp()
    with connect() as connection:
        row = connection.execute(
            """
            SELECT extracted_data, extraction_status
            FROM documents WHERE id = ?
            """,
            (document_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
        if row["extraction_status"] != "completed":
            raise HTTPException(
                status_code=409, detail="Invoice extraction must complete before corrections"
            )

        extracted_data = json.loads(row["extracted_data"])
        for field, value in changes.items():
            if field == "line_items" and value is not None:
                extracted_data[field] = value
            else:
                extracted_data[field] = value

        invoice_data = InvoiceData(**extracted_data)
        validation_errors = validate_extraction(invoice_data)
        duplicates = find_duplicate_documents(connection, document_id, extracted_data)
        if duplicates:
            validation_errors.append({
                "field": "duplicate_invoice",
                "message": f"Invoice matches {len(duplicates)} previously processed document(s)",
                "related_document_ids": [duplicate["id"] for duplicate in duplicates],
            })

        connection.execute(
            """
            UPDATE documents
            SET extracted_data = ?, validation_errors = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(extracted_data),
                json.dumps(validation_errors),
                now,
                document_id,
            ),
        )
        connection.execute(
            """
            INSERT INTO processing_history (document_id, status, message, created_at)
            VALUES (?, 'manual_correction', ?, ?)
            """,
            (
                document_id,
                "Corrected fields: " + ", ".join(sorted(changes)),
                now,
            ),
        )
    return {
        "document_id": document_id,
        "extracted_data": extracted_data,
        "validation_errors": validation_errors,
        "updated_at": now,
    }


@app.get("/api/documents/{document_id}/compare/{other_document_id}")
def compare_documents(document_id: str, other_document_id: str) -> dict:
    if document_id == other_document_id:
        raise HTTPException(status_code=400, detail="Choose two different documents")
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT id, filename, extracted_data, extraction_status
            FROM documents WHERE id IN (?, ?)
            """,
            (document_id, other_document_id),
        ).fetchall()
    documents = {row["id"]: row for row in rows}
    if document_id not in documents or other_document_id not in documents:
        raise HTTPException(status_code=404, detail="One or both documents were not found")
    if any(
        documents[identifier]["extraction_status"] != "completed"
        for identifier in (document_id, other_document_id)
    ):
        raise HTTPException(
            status_code=409,
            detail="Invoice extraction must complete for both documents before comparison",
        )

    result = compare_extracted_values(
        json.loads(documents[document_id]["extracted_data"]),
        json.loads(documents[other_document_id]["extracted_data"]),
    )
    return {
        "left_document": {
            "id": document_id,
            "filename": documents[document_id]["filename"],
        },
        "right_document": {
            "id": other_document_id,
            "filename": documents[other_document_id]["filename"],
        },
        **result,
    }

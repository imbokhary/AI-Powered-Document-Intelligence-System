# Architecture and database schema

## Architecture

```mermaid
flowchart LR
    Browser["React review UI"]
    Vite["Vite dev server<br/>/api proxy"]
    API["FastAPI API"]
    DB[("SQLite documents.sqlite3<br/>documents / jobs / history / embeddings")]
    Files["Local uploads directory"]
    Worker["Separate worker process"]
    Extract["PDF / image / spreadsheet extraction"]
    OCR["Tesseract OCR"]
    Invoice["Invoice extraction and validation"]
    Embed["Local Sentence Transformers model"]

    Browser --> Vite
    Vite --> API
    API --> DB
    API --> Files
    DB --> Worker
    Worker --> Files
    Worker --> DB
    Worker --> Extract
    Extract --> OCR
    Worker --> Invoice
    Worker --> Embed
    Extract --> DB
    Invoice --> DB
    Embed --> DB
    DB --> API
```

In the local setup, API and worker are separate processes sharing the same
`DOCUMENT_INTEL_DATA_DIR`. Uploads and queue records persist across process
restarts. The worker claims jobs with SQLite transactions and expiring leases,
then retries transient failures. Queue delivery is at-least-once.

The semantic model embeds text locally. Vectors are stored as JSON in SQLite;
search currently loads vectors and ranks them in Python. This is suitable for a
prototype, not a high-volume vector-search deployment.

## Database schema

```mermaid
erDiagram
    DOCUMENTS {
        text id PK
        text filename
        text content_type
        text file_path
        text status
        text extracted_text
        text extracted_data
        text validation_errors
        text extraction_status
        text extraction_error
        text semantic_status
        text semantic_error
        text error_message
        text created_at
        text updated_at
    }
    PROCESSING_JOBS {
        text id PK
        text document_id FK
        text job_type
        text status
        integer attempts
        integer max_attempts
        text available_at
        text locked_until
        text worker_id
        text last_error
        text created_at
        text updated_at
    }
    PROCESSING_HISTORY {
        integer id PK
        text document_id FK
        text status
        text message
        text created_at
    }
    DOCUMENT_EMBEDDINGS {
        text document_id PK, FK
        text model_name
        text vector
        text updated_at
    }

    DOCUMENTS ||--o{ PROCESSING_JOBS : schedules
    DOCUMENTS ||--o{ PROCESSING_HISTORY : records
    DOCUMENTS ||--o| DOCUMENT_EMBEDDINGS : indexes
```

`extracted_data`, `validation_errors`, and `vector` are JSON-encoded SQLite
text values. The queue has an index for ready jobs and a partial unique index
preventing more than one queued/running job of a given type per document.

## Deployment security and scale notes

- The API has no built-in authentication or rate limiting. Keep it on a
  private network or put it behind an authenticated TLS reverse proxy before
  exposing it to users.
- Restrict filesystem permissions on the data directory and uploaded files.
  Configure reverse-proxy request-body limits as well as application file
  count/size limits.
- Run the API and worker as unprivileged service accounts. Do not mount
  untrusted upload directories as executable.
- The SQLite database, local file storage, and in-process vector ranking are
  single-node prototype choices. For multi-instance/high-volume deployments,
  measure representative workloads before selecting shared object storage,
  a production queue/database, and a vector index.
- `python -m backend.app.load_test` measures concurrent health/list API
  requests. It does not claim OCR, worker throughput, or semantic-search
  capacity; those need representative deployment data and hardware.

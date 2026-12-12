# AI-Powered Document Intelligence System

A prototype for uploading business documents, extracting invoice data, reviewing validation results, and searching processed documents.

> **Status:** The core API, worker, interface, keyword/semantic search, diagrams, and automated prototype tests are implemented. This is not a production deployment. See [known gaps](#known-gaps-and-pending-deliverables) before relying on results or exposing the API.

## What it does

- Accepts PDF, JPG/JPEG, PNG, TIFF, XLSX, XLS, and CSV uploads, with per-file size and file-count limits.
- Extracts digital PDF text, uses Tesseract for scanned PDF pages and images, and reads workbook sheets/CSV tables.
- Runs document processing and invoice extraction through a durable SQLite-backed queue and separate worker.
- Extracts invoice number/date, supplier/customer, subtotal, tax, total, currency, and line items. Missing values remain null rather than being guessed.
- Flags basic missing/financial-consistency issues, possible duplicates, and cross-document mismatches; users can correct values.
- Provides keyword search and local embedding-based semantic search.
- Includes a React/Vite review interface and FastAPI REST API.

Invoice extraction is currently **heuristic/rule-based**, not an LLM. Spreadsheet invoice extraction is intended for simple layouts. Duplicate detection requires both invoice number and supplier. Cross-document comparison only compares fields available in both records.

## Architecture

```mermaid
flowchart TD
    User["Reviewer"]
    UI["React UI"]
    Vite["Vite dev server<br/>forwards /api"]
    API["FastAPI API"]
    Uploads[("Local uploads directory")]
    DB[("SQLite database<br/>documents, jobs, history, results, vectors")]
    Worker["Separate durable-queue worker"]
    Processor["Document text processor"]
    PDF["Digital PDF text extraction"]
    OCR["Tesseract OCR<br/>scanned PDF pages/images"]
    Sheets["Pandas / Excel readers<br/>XLSX, XLS, CSV"]
    Invoice["Invoice extraction<br/>and validation"]
    Embeddings["Local Sentence Transformers<br/>all-MiniLM-L6-v2"]
    Search["Keyword and semantic search"]

    User --> UI --> Vite --> API
    API -->|store uploaded bytes| Uploads
    API -->|metadata and job records| DB
    DB -->|queued work| Worker
    Worker -->|read source file| Uploads
    Worker --> Processor
    Processor --> PDF
    Processor --> OCR
    Processor --> Sheets
    PDF --> Processor
    OCR --> Processor
    Sheets --> Processor
    Processor -->|extracted text and status| DB
    Worker --> Invoice
    Invoice -->|structured fields and validation| DB
    Worker --> Embeddings
    Embeddings -->|document vectors| DB
    API --> Search
    Search -->|keyword queries and stored vectors| DB
    Search -->|embed semantic query locally| Embeddings
    Search --> API
```

The API and worker are separate processes and **must share the same** `DOCUMENT_INTEL_DATA_DIR`. The queue is stored in the same SQLite database as documents and history. Jobs use leases, retries, and recovery after worker interruption; delivery is at-least-once. Semantic vectors are stored in SQLite and currently ranked in Python, so this is not a high-volume vector-search design.

### Database relationships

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
        text semantic_status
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

`extracted_data`, `validation_errors`, and `vector` are JSON-encoded SQLite text. The full field list, indexes, and deployment notes are in [docs/architecture.md](docs/architecture.md).

## Project layout

```text
backend/
  app/                 FastAPI API, worker, processing, extraction, search, evaluation
  tests/               Pytest API, queue, extraction, evaluation, and deployment checks
docs/                  Architecture/schema diagrams and walkthrough recording guide
evaluation/            Synthetic labeled data and measured baseline reports
frontend/
  src/                 React review interface
  package.json         Frontend scripts and dependencies
  package-lock.json    Locked frontend dependency tree
setup.bat              Windows environment bootstrap
requirements.txt       Python dependencies
Project Requirements.txt  Original assignment specification
```

## Requirements

- Python 3.11 or newer.
- Node.js `^20.19.0` or `>=22.12.0` and npm (required by the installed Vite version).
- Native Tesseract OCR executable on `PATH`, or its full path in `TESSERACT_CMD`, for scanned PDFs and image files. The Python `pytesseract` package alone is not enough.
- Network access on first semantic search/indexing to download the local embedding model. Document text is encoded locally; it is not sent to an embedding API.

The `.venv` includes the `pytesseract` Python wrapper; the native OCR engine is installed separately. The current development environment has Tesseract 5.4.0 and English (`eng`) language data installed. On Windows, the application detects the standard `Program Files\Tesseract-OCR` install location automatically. For a nonstandard installation, set `TESSERACT_CMD` to the executable path:

```powershell
$env:TESSERACT_CMD = "C:\Program Files\Tesseract-OCR\tesseract.exe"
```

The application and worker must receive the same environment variable.

## Environment setup

### Windows

From the project root, run the single supported setup script:

```bat
setup.bat
```

It checks Python/Node versions, creates `.venv` if needed, installs `requirements.txt`, runs `npm ci` if frontend dependencies are missing, and checks for the native Tesseract executable on `PATH`, via `TESSERACT_CMD`, or in the standard Windows install location.
Run `setup.bat --check` to verify Python, Node.js, and npm without installing packages.

To set up manually instead:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Push-Location frontend
npm ci
Pop-Location
```

### macOS/Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cd frontend
npm ci
cd ..
```

Install the native Tesseract executable separately using the package manager/installer for your OS.

### Data directory

By default, the API creates `data/` in the project root for the SQLite database and uploaded files. To use another location, set the same variable in both the API and worker terminals:

```powershell
$env:DOCUMENT_INTEL_DATA_DIR = "D:\document-intelligence-data"
```

The `data/`, `.venv/`, `node_modules/`, and build/cache outputs are excluded by `.gitignore`.

## Build

Build the React frontend:

```powershell
Push-Location frontend
npm run build
Pop-Location
```

Check Python syntax:

```powershell
.\.venv\Scripts\python.exe -m compileall -q backend
```

The frontend production bundle is written to `frontend/dist/`. The API is run directly with Uvicorn; it has no separate packaging/build step.

## Run locally

Run each command in its own terminal from the project root. Keep the API and worker running together.

**Terminal 1 — API** (listens on loopback by default):

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload
```

**Terminal 2 — durable job worker:**

```powershell
.\.venv\Scripts\python.exe -m backend.app.worker
```

**Terminal 3 — frontend:**

```powershell
Push-Location frontend
npm run dev
```

Open the Vite URL (normally `http://localhost:5173`). The API is at `http://127.0.0.1:8000`; interactive API docs are at `http://127.0.0.1:8000/docs`. The Vite development server proxies `/api` requests to the API.

## Test

Run all automated backend tests:

```powershell
.\.venv\Scripts\python.exe -m pytest
```

The suite covers API operations, queue retries/lease recovery, extraction, evaluation, upload/query security boundaries, concurrent API reads, mixed digital/scanned PDF routing, multipage TIFF handling, multi-sheet workbooks, corrupt PDFs, and 1,000-page digital PDFs. Real Tesseract integration tests cover generated images, scanned PDFs, and a degraded low-resolution image. **Current result: 25 passed.**

### Extraction evaluation

Run the included labeled fixture evaluation:

```powershell
.\.venv\Scripts\python.exe -m backend.app.evaluation --output evaluation\baseline_report.json
```

Custom JSONL records need `id`, `text`, and `expected` values for all nine invoice fields. The included three examples are synthetic hand-labeled smoke fixtures only.

### Live API load check

Start the API first, then run:

```powershell
.\.venv\Scripts\python.exe -m backend.app.load_test --base-url http://127.0.0.1:8000 --requests 100 --concurrency 10 --max-p95-ms 2000 --output evaluation\load_baseline.json
```

This checks concurrent `GET /api/health` and `GET /api/documents` requests. It does **not** measure OCR, worker throughput, semantic retrieval capacity, or production-scale performance.

## Measured prototype baselines

| Report | Result | Scope and caveat |
|---|---|---|
| [Extraction evaluation](evaluation/baseline_report.json) | 100% exact field match (27/27), 100% processing success, 0% failures; average 1.36 ms and p95 3.51 ms | Three synthetic plain-text invoices; excludes OCR/file parsing; not representative business accuracy |
| [API load check](evaluation/load_baseline.json) | 100/100 successful at concurrency 10; p50 7.22 ms, p95 226.45 ms, about 331 requests/second | Local loopback, empty demo store, health/list requests only; not a capacity claim |

These are reproducible smoke baselines, not service-level objectives or production benchmarks.

## API endpoints

- `GET /api/health`
- `POST /api/documents` — multi-file multipart upload; field name `files`
- `GET /api/documents` — latest 100 documents
- `GET /api/documents/{id}/status` — document/job status and retry information
- `GET /api/documents/{id}` — extracted text and processing history
- `POST /api/documents/{id}/reprocess`
- `POST /api/documents/{id}/extract` and `GET /api/documents/{id}/extract-status`
- `GET /api/documents/{id}/duplicates`
- `GET /api/documents/{id}/compare/{other_id}`
- `GET /api/documents/search?q=...`
- `GET /api/documents/semantic-search?q=...&limit=10`
- `POST /api/documents/{id}/semantic-reindex`
- `PATCH /api/documents/{id}/corrections`

## Known gaps and pending deliverables

- **Representative evaluation data:** obtain a consented, diverse labeled invoice set and rerun quality, timing, success, and failure measurements. The current perfect score is only on three synthetic examples.
- **OCR/edge-case validation:** generated image/PDF tests now confirm OCR operation, including one degraded synthetic image. This is a smoke baseline only; quality on representative scanned invoices, handwriting, and genuinely poor-quality scans still needs evaluation.
- **Production security:** there is no built-in authentication or rate limiting. Keep the API private or place it behind an authenticated TLS reverse proxy before external access. Restrict data-directory permissions.
- **Production scalability:** current SQLite storage and Python vector scan are single-node prototype choices. Measure realistic upload/worker/search workloads before production sizing.
- **Recorded walkthrough:** not yet recorded. Use [docs/walkthrough-script.md](docs/walkthrough-script.md) as the recording checklist.
- **Git submission:** a local Git repository is initialized. Create the initial commit, configure a remote, and publish it when ready.

## AI use and disclosure

The invoice extraction implementation uses deterministic rules and has no LLM prompt/API. AI assistance was used during development. No prompt artifact is applicable to the current extraction pipeline.

# Walkthrough recording script

Target length: 3–4 minutes. Use a disposable demo dataset; do not record
real invoices or personal/business data.

1. **Show the application** (20 seconds): explain that the React interface
   talks to the FastAPI API, while a separate worker handles document
   processing.
2. **Upload** (40 seconds): upload a sample CSV invoice and point out that the
   API returns an ID while processing is queued.
3. **Show background processing** (40 seconds): show the status changing to
   completed and open the extracted text and processing history.
4. **Review extraction and validation** (50 seconds): open invoice fields,
   explain missing values and validation warnings, then correct a value and
   show recalculated validation.
5. **Search** (40 seconds): search by keyword, then switch to semantic search.
   Explain that text embeddings run locally and that the current vector scan
   is intended for prototype-sized datasets.
6. **Show operational pieces** (30 seconds): point to the separate worker
   command, architecture/schema diagrams, automated security/concurrency
   tests, and synthetic-only evaluation report.
7. **Close with limitations** (20 seconds): disclose heuristic extraction,
   synthetic evaluation data, absence of built-in auth/rate limits, and that
   production scale and OCR quality need representative testing.

Start the API, worker, and frontend using the commands in the README. Use
`evaluation/labeled_invoices.jsonl` only as synthetic demo data. Do not state
its perfect smoke-fixture score as production accuracy.

This file is a recording guide, not a video recording.

import { useCallback, useEffect, useState } from "react";

const ACCEPTED_FILES = ".pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv";
const TEXT_FIELDS = [
  "invoice_number",
  "invoice_date",
  "supplier_name",
  "customer_name",
  "currency",
];
const NUMERIC_FIELDS = ["subtotal", "tax", "total"];

async function getDocuments() {
  const response = await fetch("/api/documents");
  if (!response.ok) throw new Error("Could not load documents");
  return (await response.json()).documents;
}

export default function App() {
  const [documents, setDocuments] = useState([]);
  const [selected, setSelected] = useState(null);
  const [files, setFiles] = useState([]);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [leftDocumentId, setLeftDocumentId] = useState("");
  const [rightDocumentId, setRightDocumentId] = useState("");
  const [comparison, setComparison] = useState(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchMode, setSearchMode] = useState("keyword");
  const [searchResults, setSearchResults] = useState(null);
  const [correctionDraft, setCorrectionDraft] = useState({});
  const [lineItemsDraft, setLineItemsDraft] = useState("[]");

  const refresh = useCallback(async () => {
    try {
      setDocuments(await getDocuments());
      setError("");
    } catch (requestError) {
      setError(requestError.message);
    }
  }, []);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, 3000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  async function upload(event) {
    event.preventDefault();
    if (!files.length) return;
    setMessage("");
    setError("");
    const formData = new FormData();
    files.forEach((file) => formData.append("files", file));
    try {
      const response = await fetch("/api/documents", {
        method: "POST",
        body: formData,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Upload failed");
      setMessage(`${result.documents.length} document(s) queued for processing.`);
      setFiles([]);
      event.target.reset();
      await refresh();
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function inspect(document) {
    try {
      const response = await fetch(`/api/documents/${document.id}`);
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not load document");
      setSelected(result);
      setCorrectionDraft(
        Object.fromEntries(
          [...TEXT_FIELDS, ...NUMERIC_FIELDS].map((field) => [
            field,
            result.extracted_data[field] ?? "",
          ]),
        ),
      );
      setLineItemsDraft(JSON.stringify(result.extracted_data.line_items || [], null, 2));
      setError("");
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function reprocess(document) {
    try {
      const response = await fetch(`/api/documents/${document.id}/reprocess`, {
        method: "POST",
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not reprocess document");
      setMessage("Document queued for reprocessing.");
      await refresh();
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function extractInvoice(document) {
    try {
      const response = await fetch(`/api/documents/${document.id}/extract`, {
        method: "POST",
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not extract invoice data");
      setMessage("Invoice extraction queued.");
      await refresh();
      await inspect(document);
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function reindexSemantics(document) {
    try {
      const response = await fetch(
        `/api/documents/${document.id}/semantic-reindex`,
        { method: "POST" },
      );
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not queue semantic indexing");
      setMessage("Semantic indexing queued.");
      await refresh();
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function compareDocuments(event) {
    event.preventDefault();
    if (!leftDocumentId || !rightDocumentId) return;
    try {
      const response = await fetch(
        `/api/documents/${leftDocumentId}/compare/${rightDocumentId}`,
      );
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not compare documents");
      setComparison(result);
      setError("");
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function search(event) {
    event.preventDefault();
    try {
      const response = await fetch(
        `/api/documents/${searchMode === "semantic" ? "semantic-search" : "search"}?q=${encodeURIComponent(searchQuery)}`,
      );
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Search failed");
      setSearchResults(result.documents);
      setError("");
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function saveCorrections(event) {
    event.preventDefault();
    if (!selected) return;
    try {
      const correctedData = {};
      TEXT_FIELDS.forEach((field) => {
        const value = correctionDraft[field];
        correctedData[field] = value === "" ? null : value;
      });
      NUMERIC_FIELDS.forEach((field) => {
        const value = correctionDraft[field];
        if (value === "") {
          correctedData[field] = null;
        } else {
          const parsed = Number(value);
          if (!Number.isFinite(parsed)) throw new Error(`${field} must be a valid number`);
          correctedData[field] = parsed;
        }
      });
      correctedData.line_items = JSON.parse(lineItemsDraft);
      if (!Array.isArray(correctedData.line_items)) {
        throw new Error("Line items must be a JSON array");
      }

      const response = await fetch(`/api/documents/${selected.id}/corrections`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(correctedData),
      });
      const result = await response.json();
      if (!response.ok) {
        const detail = Array.isArray(result.detail)
          ? result.detail.map((item) => item.msg).join("; ")
          : result.detail;
        throw new Error(detail || "Could not save corrections");
      }
      setMessage("Corrections saved and validation refreshed.");
      await inspect({ id: selected.id });
      await refresh();
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  const extractedDocuments = documents.filter(
    (document) => document.extraction_status === "completed",
  );
  const visibleDocuments = searchResults ?? documents;

  return (
    <main className="shell">
      <header className="topbar">
        <div className="brand-mark">DI</div>
        <div>
          <p className="eyebrow">DOCUMENT OPERATIONS</p>
          <h1>Document Intelligence</h1>
        </div>
        <span className="environment">LOCAL WORKSPACE</span>
      </header>

      <section className="intro">
        <div>
          <p className="eyebrow">PROCESSING WORKSPACE</p>
          <h2>Turn documents into usable data.</h2>
          <p className="muted">
            Upload invoices and supporting files. Follow processing and inspect
            the extracted text.
          </p>
        </div>
        <div className="metric">
          <strong>{documents.length}</strong>
          <span>recent documents</span>
        </div>
      </section>

      <section className="panel upload-panel">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">01 / INGEST</p>
            <h3>Upload documents</h3>
          </div>
          <span className="hint">Up to 20 files · 25 MB each</span>
        </div>
        <form onSubmit={upload}>
          <label className="dropzone">
            <input
              type="file"
              multiple
              accept={ACCEPTED_FILES}
              onChange={(event) => setFiles(Array.from(event.target.files || []))}
            />
            <span className="upload-icon">↑</span>
            <strong>Choose files to process</strong>
            <span className="muted">PDF, image, Excel, or CSV</span>
          </label>
          {files.length > 0 && (
            <p className="selected-files">{files.map((file) => file.name).join(", ")}</p>
          )}
          <div className="form-footer">
            <span className="muted">Files are stored locally for this prototype.</span>
            <button type="submit" disabled={!files.length}>
              Upload and process <span aria-hidden="true">→</span>
            </button>
          </div>
        </form>
        {message && <p className="notice">{message}</p>}
        {error && <p className="error">{error}</p>}
      </section>

      <section className="panel">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">02 / SEARCH</p>
            <h3>Find processed documents</h3>
          </div>
        </div>
        <form className="search-form" onSubmit={search}>
          <input
            aria-label="Search documents"
            placeholder="Search filename, extracted text, or invoice values"
            value={searchQuery}
            onChange={(event) => setSearchQuery(event.target.value)}
          />
          <select
            aria-label="Search type"
            value={searchMode}
            onChange={(event) => setSearchMode(event.target.value)}
          >
            <option value="keyword">Keyword</option>
            <option value="semantic">Semantic</option>
          </select>
          <button type="submit" disabled={!searchQuery.trim()}>
            {searchMode === "semantic" ? "Find similar" : "Search"}
          </button>
          {searchResults !== null && (
            <button
              className="secondary-button"
              onClick={() => {
                setSearchResults(null);
                setSearchQuery("");
              }}
              type="button"
            >
              Clear
            </button>
          )}
        </form>
      </section>

      <section className="panel">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">03 / REVIEW</p>
            <h3>Recent documents</h3>
          </div>
          <button className="secondary-button" onClick={refresh} type="button">
            Refresh
          </button>
        </div>
        {visibleDocuments.length === 0 ? (
          <div className="empty-state">
            {searchResults ? "No documents matched your search." : "Your processed documents will appear here."}
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>File</th>
                  <th>Status</th>
                  {searchResults !== null && searchMode === "semantic" && (
                    <th>Similarity</th>
                  )}
                  <th>Last updated</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {visibleDocuments.map((document) => (
                  <tr key={document.id}>
                    <td className="filename">{document.filename}</td>
                    <td>
                      <span className={`status status-${document.status}`}>
                        <span className="status-dot" />
                        {document.status}
                      </span>
                      {document.error_message && (
                        <p className="row-error">{document.error_message}</p>
                      )}
                      {document.status === "completed" && (
                        <p className="row-substatus">
                          Search index: {document.semantic_status}
                          {document.semantic_error && ` · ${document.semantic_error}`}
                        </p>
                      )}
                    </td>
                    {searchResults !== null && searchMode === "semantic" && (
                      <td className="muted">
                        {typeof document.similarity === "number"
                          ? document.similarity.toFixed(3)
                          : "—"}
                      </td>
                    )}
                    <td className="muted">
                      {new Date(document.updated_at).toLocaleString()}
                    </td>
                    <td className="actions">
                      <button
                        className="text-button"
                        onClick={() => inspect(document)}
                        type="button"
                      >
                        Inspect
                      </button>
                      {document.status === "completed" &&
                        document.extraction_status !== "completed" && (
                          <button
                            className="text-button"
                            onClick={() => extractInvoice(document)}
                            type="button"
                          >
                            Extract
                          </button>
                        )}
                      {document.status === "completed" &&
                        !["queued", "processing"].includes(document.semantic_status) && (
                          <button
                            className="text-button"
                            onClick={() => reindexSemantics(document)}
                            type="button"
                          >
                            Reindex
                          </button>
                        )}
                      {document.status === "failed" && (
                        <button
                          className="text-button"
                          onClick={() => reprocess(document)}
                          type="button"
                        >
                          Retry
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="panel">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">04 / VERIFY</p>
            <h3>Compare extracted invoices</h3>
          </div>
          <span className="hint">PDF, Excel, or other processed documents</span>
        </div>
        <form className="compare-form" onSubmit={compareDocuments}>
          <label>
            First document
            <select
              value={leftDocumentId}
              onChange={(event) => setLeftDocumentId(event.target.value)}
            >
              <option value="">Select a document</option>
              {extractedDocuments.map((document) => (
                <option key={document.id} value={document.id}>
                  {document.filename}
                </option>
              ))}
            </select>
          </label>
          <label>
            Second document
            <select
              value={rightDocumentId}
              onChange={(event) => setRightDocumentId(event.target.value)}
            >
              <option value="">Select a document</option>
              {extractedDocuments.map((document) => (
                <option key={document.id} value={document.id}>
                  {document.filename}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" disabled={!leftDocumentId || !rightDocumentId}>
            Compare documents
          </button>
        </form>
        {comparison && (
          <div className="comparison-result">
            <p>
              Comparison: <strong className={`comparison-${comparison.status}`}>
                {comparison.status.replace("_", " ")}
              </strong>
            </p>
            <p className="muted">
              Compared: {comparison.compared_fields.join(", ") || "none"}
              {comparison.skipped_fields.length > 0 &&
                ` · Missing on one or both: ${comparison.skipped_fields.join(", ")}`}
            </p>
            {comparison.mismatches.length > 0 && (
              <ul>
                {comparison.mismatches.map((mismatch) => (
                  <li key={mismatch.field}>
                    <strong>{mismatch.field}:</strong>{" "}
                    {String(mismatch.left_value)} vs {String(mismatch.right_value)}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </section>

      {selected && (
        <section className="panel detail-panel">
          <div className="panel-heading">
            <div>
              <p className="eyebrow">DOCUMENT DETAIL</p>
              <h3>{selected.filename}</h3>
            </div>
            <button
              className="secondary-button"
              onClick={() => setSelected(null)}
              type="button"
            >
              Close
            </button>
          </div>
          <p className="detail-meta">
            Status: <strong>{selected.status}</strong>
            {selected.error_message && ` · ${selected.error_message}`}
            {" · Invoice extraction: "}
            <strong>{selected.extraction_status}</strong>
            {selected.extraction_error && ` · ${selected.extraction_error}`}
            {" · Semantic index: "}
            <strong>{selected.semantic_status}</strong>
            {selected.semantic_error && ` · ${selected.semantic_error}`}
          </p>
          {selected.extraction_status === "completed" && (
            <>
              <h4>Extracted invoice fields</h4>
              <form className="correction-form" onSubmit={saveCorrections}>
                <div className="invoice-fields">
                  {[...TEXT_FIELDS, ...NUMERIC_FIELDS].map((field) => (
                    <label key={field}>
                      <span>{field.replaceAll("_", " ")}</span>
                      <input
                        type={NUMERIC_FIELDS.includes(field) ? "number" : "text"}
                        step={NUMERIC_FIELDS.includes(field) ? "0.01" : undefined}
                        value={correctionDraft[field] ?? ""}
                        onChange={(event) =>
                          setCorrectionDraft({
                            ...correctionDraft,
                            [field]: event.target.value,
                          })
                        }
                      />
                    </label>
                  ))}
                </div>
                <label className="line-items-editor">
                  Line items (JSON)
                  <textarea
                    rows="5"
                    value={lineItemsDraft}
                    onChange={(event) => setLineItemsDraft(event.target.value)}
                  />
                </label>
                <button type="submit">Save corrections</button>
              </form>
              {selected.validation_errors.length > 0 && (
                <div className="validation-list">
                  <h4>Needs review</h4>
                  <ul>
                    {selected.validation_errors.map((validation, index) => (
                      <li key={`${validation.field}-${index}`}>
                        <strong>{validation.field}:</strong> {validation.message}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
          <h4>Extracted text</h4>
          <pre className="extracted-text">
            {selected.extracted_text || "No text has been extracted yet."}
          </pre>
        </section>
      )}
      <footer>Document Intelligence · Prototype</footer>
    </main>
  );
}

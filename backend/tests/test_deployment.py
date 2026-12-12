from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from fastapi.testclient import TestClient

from backend.app import main as main_module
from backend.app.load_test import run_load_test
from backend.app.main import app, connect


def test_upload_limits_and_untrusted_filename_are_enforced(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))

    with TestClient(app) as client:
        too_many_files = client.post(
            "/api/documents",
            files=[
                ("files", (f"invoice-{index}.csv", b"a,b\n1,2", "text/csv"))
                for index in range(main_module.MAX_FILES_PER_UPLOAD + 1)
            ],
        )
        assert too_many_files.status_code == 400

        oversized_file = client.post(
            "/api/documents",
            files={
                "files": (
                    "large.csv",
                    b"x" * (main_module.MAX_FILE_SIZE + 1),
                    "text/csv",
                )
            },
        )
        assert oversized_file.status_code == 413
        assert client.get("/api/documents").json()["documents"] == []

        upload = client.post(
            "/api/documents",
            files={
                "files": (
                    "..\\..\\outside.csv",
                    b"invoice,total\nINV-1,12.50",
                    "text/csv",
                )
            },
        )
        assert upload.status_code == 202
        assert upload.json()["documents"][0]["filename"] == "outside.csv"

        with connect() as connection:
            stored_path = connection.execute(
                "SELECT file_path FROM documents"
            ).fetchone()["file_path"]
        assert main_module.Path(stored_path).parent == tmp_path / "uploads"
        assert not (tmp_path / "outside.csv").exists()


def test_search_inputs_are_bounded_and_parameterized(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))

    with TestClient(app) as client:
        upload = client.post(
            "/api/documents",
            files={
                "files": (
                    "invoice.csv",
                    b"invoice,total\nINV-1,12.50",
                    "text/csv",
                )
            },
        )
        assert upload.status_code == 202

        injection_like_query = client.get(
            "/api/documents/search",
            params={"q": "' OR 1=1 --"},
        )
        assert injection_like_query.status_code == 200
        assert injection_like_query.json()["documents"] == []

        long_keyword_query = client.get(
            "/api/documents/search",
            params={"q": "x" * 201},
        )
        assert long_keyword_query.status_code == 422

        excessive_semantic_limit = client.get(
            "/api/documents/semantic-search",
            params={"q": "invoice", "limit": 51},
        )
        assert excessive_semantic_limit.status_code == 422


def test_concurrent_health_and_document_reads(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))
    request_count = 40

    with TestClient(app) as client:
        def request(index: int) -> int:
            path = "/api/health" if index % 2 == 0 else "/api/documents"
            return client.get(path).status_code

        with ThreadPoolExecutor(max_workers=8) as executor:
            statuses = list(executor.map(request, range(request_count)))

    assert statuses == [200] * request_count


def test_load_check_reports_concurrent_http_metrics():
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        report = run_load_test(
            f"http://127.0.0.1:{server.server_port}",
            request_count=12,
            concurrency=4,
            timeout=2,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert report["successful_requests"] == 12
    assert report["failure_count"] == 0
    assert report["status_counts"] == {"200": 12}
    assert report["endpoint_counts"] == {
        "/api/health": 6,
        "/api/documents": 6,
    }
    assert 0 <= report["latency_ms"]["p50"] <= report["latency_ms"]["p95"]

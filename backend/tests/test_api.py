from io import BytesIO

import fitz
from openpyxl import Workbook
from fastapi.testclient import TestClient

from backend.app.main import app, connect
from backend.app.worker import run_one_job
from backend.app import main as main_module


def test_upload_process_and_read_csv(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))

    with TestClient(app) as client:
        response = client.post(
            "/api/documents",
            files={"files": ("invoice.csv", b"invoice,total\nINV-1,12.50", "text/csv")},
        )
        assert response.status_code == 202
        document_id = response.json()["documents"][0]["id"]

        assert run_one_job(worker_id="test-worker")
        result = client.get(f"/api/documents/{document_id}")
        assert result.status_code == 200
        assert result.json()["status"] == "completed"
        assert "INV-1" in result.json()["extracted_text"]
        assert [event["status"] for event in result.json()["processing_history"]] == [
            "queued",
            "processing",
            "completed",
            "semantic_queued",
        ]


def test_upload_rejects_unsupported_file(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))

    with TestClient(app) as client:
        response = client.post(
            "/api/documents",
            files={"files": ("invoice.docx", b"not supported", "application/octet-stream")},
        )
    assert response.status_code == 415


def test_database_connections_close_after_api_requests(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))

    with TestClient(app) as client:
        assert client.get("/api/documents").status_code == 200

    database_file = tmp_path / "documents.sqlite3"
    assert database_file.exists()
    database_file.unlink()
    assert not database_file.exists()


def test_invoice_extraction_endpoint_queues_and_persists_results(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))

    with TestClient(app) as client:
        upload = client.post(
            "/api/documents",
            files={
                "files": (
                    "invoice.csv",
                    b"field\n"
                    b"Invoice Number: INV-9\n"
                    b"Invoice Date: 2024-02-01\n"
                    b"Supplier: Example Supplier\n"
                    b"Subtotal: $100.00\n"
                    b"Tax: $10.00\n"
                    b"Total: $110.00",
                    "text/csv",
                )
            },
        )
        document_id = upload.json()["documents"][0]["id"]

        assert run_one_job(worker_id="test-worker")
        response = client.post(f"/api/documents/{document_id}/extract")
        assert response.status_code == 202
        assert response.json() == {
            "id": document_id,
            "extraction_status": "queued",
        }

        assert run_one_job(worker_id="test-worker")
        assert run_one_job(worker_id="test-worker")
        status = client.get(f"/api/documents/{document_id}/extract-status")
        assert status.status_code == 200
        assert status.json()["status"] == "completed"
        assert status.json()["extracted_data"]["invoice_number"] == "INV-9"


def test_pdf_excel_comparison_and_duplicate_detection(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))

    pdf_text = (
        "Invoice Number: INV-77\n"
        "Invoice Date: 2024-03-15\n"
        "Supplier: Example Supplier\n"
        "Subtotal: $100.00\n"
        "Tax: $10.00\n"
        "Total: $110.00"
    )
    pdf = fitz.open()
    pdf.new_page().insert_textbox(fitz.Rect(36, 36, 560, 760), pdf_text)
    pdf_content = pdf.tobytes()
    pdf.close()

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(
        ["invoice_number", "invoice_date", "supplier_name", "subtotal", "tax", "total"]
    )
    sheet.append(["INV-77", "2024-03-15", "Example Supplier", 100, 10, 115])
    excel_content = BytesIO()
    workbook.save(excel_content)

    with TestClient(app) as client:
        uploaded_ids = []
        for filename, content, media_type in (
            ("invoice.pdf", pdf_content, "application/pdf"),
            (
                "invoice.xlsx",
                excel_content.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ),
        ):
            upload = client.post(
                "/api/documents",
                files={"files": (filename, content, media_type)},
            )
            assert upload.status_code == 202
            document_id = upload.json()["documents"][0]["id"]
            uploaded_ids.append(document_id)
            assert run_one_job(worker_id="test-worker")
            extraction = client.post(f"/api/documents/{document_id}/extract")
            assert extraction.status_code == 202
            assert run_one_job(worker_id="test-worker")
            assert run_one_job(worker_id="test-worker")

        pdf_id, excel_id = uploaded_ids
        comparison = client.get(
            f"/api/documents/{pdf_id}/compare/{excel_id}"
        )
        assert comparison.status_code == 200
        assert comparison.json()["status"] == "mismatch"
        assert {
            mismatch["field"]: (
                mismatch["left_value"],
                mismatch["right_value"],
            )
            for mismatch in comparison.json()["mismatches"]
        }["total"] == (110.0, 115.0)

        duplicates = client.get(f"/api/documents/{pdf_id}/duplicates")
        assert duplicates.status_code == 200
        assert [document["id"] for document in duplicates.json()["duplicates"]] == [
            excel_id
        ]
        excel = client.get(f"/api/documents/{excel_id}")
        assert any(
            error["field"] == "duplicate_invoice"
            for error in excel.json()["validation_errors"]
        )


def test_keyword_search_and_manual_corrections(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))

    with TestClient(app) as client:
        upload = client.post(
            "/api/documents",
            files={
                "files": (
                    "invoice.csv",
                    b"field\n"
                    b"Invoice Number: INV-9\n"
                    b"Invoice Date: 2024-02-01\n"
                    b"Supplier: Example Supplier\n"
                    b"Subtotal: $100.00\n"
                    b"Tax: $10.00\n"
                    b"Total: $110.00",
                    "text/csv",
                )
            },
        )
        document_id = upload.json()["documents"][0]["id"]
        assert run_one_job(worker_id="test-worker")
        client.post(f"/api/documents/{document_id}/extract")
        assert run_one_job(worker_id="test-worker")
        assert run_one_job(worker_id="test-worker")

        search = client.get("/api/documents/search", params={"q": "INV-9"})
        assert search.status_code == 200
        assert [document["id"] for document in search.json()["documents"]] == [
            document_id
        ]
        literal_wildcard = client.get(
            "/api/documents/search", params={"q": "INV%"}
        )
        assert literal_wildcard.json()["documents"] == []

        correction = client.patch(
            f"/api/documents/{document_id}/corrections",
            json={"total": 115},
        )
        assert correction.status_code == 200
        assert correction.json()["extracted_data"]["total"] == 115.0
        assert any(
            error["field"] == "numeric_consistency"
            for error in correction.json()["validation_errors"]
        )

        detail = client.get(f"/api/documents/{document_id}")
        assert detail.status_code == 200
        assert any(
            event["status"] == "manual_correction"
            for event in detail.json()["processing_history"]
        )


def test_worker_retries_transient_processing_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))

    def fail_extraction(_path):
        raise OSError("Temporary storage error")

    with TestClient(app) as client:
        upload = client.post(
            "/api/documents",
            files={"files": ("invoice.csv", b"invoice,total\nINV-1,12.50", "text/csv")},
        )
        document_id = upload.json()["documents"][0]["id"]
        monkeypatch.setattr(main_module, "extract_text", fail_extraction)

        assert run_one_job(worker_id="retry-test-worker", retry_delay_seconds=0)
        failed_attempt = client.get(f"/api/documents/{document_id}/status").json()
        assert failed_attempt["status"] == "queued"
        assert failed_attempt["latest_job"]["status"] == "queued"
        assert failed_attempt["latest_job"]["attempts"] == 1

        monkeypatch.setattr(main_module, "extract_text", lambda _path: "Invoice: INV-1")
        assert run_one_job(worker_id="retry-test-worker", retry_delay_seconds=0)
        completed = client.get(f"/api/documents/{document_id}/status").json()
        assert completed["status"] == "completed"
        with connect() as connection:
            document_job = connection.execute(
                """
                SELECT status, attempts FROM processing_jobs
                WHERE document_id = ? AND job_type = 'document'
                """,
                (document_id,),
            ).fetchone()
        assert document_job["status"] == "completed"
        assert document_job["attempts"] == 2


def test_worker_recovers_job_with_expired_lease(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))

    with TestClient(app) as client:
        upload = client.post(
            "/api/documents",
            files={"files": ("invoice.csv", b"invoice,total\nINV-1,12.50", "text/csv")},
        )
        document_id = upload.json()["documents"][0]["id"]
        with connect() as connection:
            connection.execute(
                """
                UPDATE processing_jobs
                SET status = 'running', attempts = 1, worker_id = 'stopped-worker',
                    locked_until = '2000-01-01T00:00:00+00:00'
                WHERE document_id = ?
                """,
                (document_id,),
            )
            connection.execute(
                "UPDATE documents SET status = 'processing' WHERE id = ?",
                (document_id,),
            )

        assert run_one_job(worker_id="recovery-worker")
        status = client.get(f"/api/documents/{document_id}/status").json()
        assert status["status"] == "completed"
        with connect() as connection:
            document_job = connection.execute(
                """
                SELECT attempts FROM processing_jobs
                WHERE document_id = ? AND job_type = 'document'
                """,
                (document_id,),
            ).fetchone()
        assert document_job["attempts"] == 2
        detail = client.get(f"/api/documents/{document_id}").json()
        assert any(
            event["status"] == "job_recovered"
            for event in detail["processing_history"]
        )


def test_semantic_search_ranks_similar_document_first(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCUMENT_INTEL_DATA_DIR", str(tmp_path))

    with TestClient(app) as client:
        uploaded_ids = []
        for filename, contents in (
            ("chairs.csv", b"description\nOffice chair and desk seat"),
            ("servers.csv", b"description\nNetwork server equipment"),
        ):
            upload = client.post(
                "/api/documents",
                files={"files": (filename, contents, "text/csv")},
            )
            uploaded_ids.append(upload.json()["documents"][0]["id"])

        for _ in range(4):
            assert run_one_job(worker_id="semantic-test-worker")

        status = client.get(f"/api/documents/{uploaded_ids[0]}/status").json()
        assert status["semantic_status"] == "completed"
        search = client.get(
            "/api/documents/semantic-search", params={"q": "seat for working"}
        )
        assert search.status_code == 200
        assert search.json()["documents"][0]["id"] == uploaded_ids[0]

        queued = client.post(
            f"/api/documents/{uploaded_ids[0]}/semantic-reindex"
        )
        assert queued.status_code == 202
        assert run_one_job(worker_id="semantic-test-worker")
        status = client.get(f"/api/documents/{uploaded_ids[0]}/status").json()
        assert status["semantic_status"] == "completed"

from pathlib import Path

import fitz
from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFilter, ImageFont
import pytest
import pytesseract
from pypdf.errors import PdfReadError

from backend.app import processor


def test_mixed_pdf_extracts_digital_text_and_ocr_for_scanned_page(
    tmp_path, monkeypatch
):
    pdf_path = tmp_path / "mixed.pdf"
    document = fitz.open()
    document.new_page().insert_text((72, 72), "Digital page text")
    document.new_page()
    document.save(pdf_path)
    document.close()
    calls = []

    def fake_ocr(image):
        calls.append(image)
        return "Scanned page text"

    monkeypatch.setattr(processor.pytesseract, "image_to_string", fake_ocr)

    result = processor.extract_text(pdf_path)

    assert "Page 1\nDigital page text" in result
    assert "Page 2\nScanned page text" in result
    assert len(calls) == 1


def test_multipage_tiff_ocr_extracts_every_frame(tmp_path, monkeypatch):
    image_path = tmp_path / "multipage.tiff"
    first = Image.new("RGB", (20, 20), "white")
    second = Image.new("RGB", (20, 20), "white")
    first.save(image_path, save_all=True, append_images=[second])
    results = iter(("First frame text", "Second frame text"))
    calls = []

    def fake_ocr(image):
        calls.append(image)
        return next(results)

    monkeypatch.setattr(processor.pytesseract, "image_to_string", fake_ocr)

    assert processor.extract_text(image_path) == (
        "First frame text\n\nSecond frame text"
    )
    assert len(calls) == 2


def test_xlsx_extracts_content_from_multiple_sheets(tmp_path):
    workbook = Workbook()
    invoice = workbook.active
    invoice.title = "Invoice"
    invoice.append(["field", "value"])
    invoice.append(["Invoice Number", "INV-100"])
    details = workbook.create_sheet("Details")
    details.append(["description", "quantity"])
    details.append(["Office chair", 2])
    path = tmp_path / "multiple-sheets.xlsx"
    workbook.save(path)

    text = processor.extract_text(path)

    assert "Sheet: Invoice" in text
    assert "invoice number: INV-100" in text
    assert "Sheet: Details" in text
    assert "Office chair" in text


def test_corrupt_pdf_fails_with_a_parse_error(tmp_path):
    path = tmp_path / "corrupt.pdf"
    path.write_bytes(b"not a PDF file")

    with pytest.raises(PdfReadError):
        processor.extract_text(path)


def test_digital_pdf_with_one_thousand_pages_extracts_every_page(tmp_path):
    path = tmp_path / "one-thousand-pages.pdf"
    document = fitz.open()
    for page_number in range(1, 1001):
        document.new_page().insert_text((72, 72), f"Invoice page {page_number}")
    document.save(path)
    document.close()

    text = processor.extract_text(path)

    page_headers = [
        line for line in text.splitlines() if line.startswith("Page ")
    ]
    assert len(page_headers) == 1000
    assert "Invoice page 1000" in text


def _tesseract_is_available() -> bool:
    try:
        pytesseract.get_tesseract_version()
    except pytesseract.TesseractNotFoundError:
        return False
    return True


@pytest.mark.skipif(
    not _tesseract_is_available(),
    reason="Native Tesseract executable is required for this integration test",
)
def test_real_tesseract_recognizes_generated_invoice_image(tmp_path):
    image = Image.new("RGB", (1200, 180), "white")
    draw = ImageDraw.Draw(image)
    draw.text(
        (40, 45),
        "INVOICE OCR 2026 12345",
        fill="black",
        font=ImageFont.load_default(size=64),
    )
    path = Path(tmp_path) / "invoice.png"
    image.save(path)

    result = processor.extract_text(path).upper()

    assert "INVOICE" in result
    assert "12345" in result


@pytest.mark.skipif(
    not _tesseract_is_available(),
    reason="Native Tesseract executable is required for this integration test",
)
def test_real_tesseract_extracts_text_from_scanned_pdf(tmp_path):
    image = Image.new("RGB", (1200, 180), "white")
    ImageDraw.Draw(image).text(
        (40, 45),
        "INVOICE OCR 2026 12345",
        fill="black",
        font=ImageFont.load_default(size=64),
    )
    image_path = Path(tmp_path) / "invoice.png"
    image.save(image_path)

    pdf_path = Path(tmp_path) / "scanned-invoice.pdf"
    document = fitz.open()
    page = document.new_page(width=1200, height=180)
    page.insert_image(page.rect, filename=str(image_path))
    document.save(pdf_path)
    document.close()

    result = processor.extract_text(pdf_path).upper()

    assert "INVOICE" in result
    assert "12345" in result


@pytest.mark.skipif(
    not _tesseract_is_available(),
    reason="Native Tesseract executable is required for this integration test",
)
def test_real_tesseract_reads_a_degraded_low_resolution_image(tmp_path):
    image = Image.new("RGB", (1200, 180), "white")
    ImageDraw.Draw(image).text(
        (40, 45),
        "INVOICE OCR 2026 12345",
        fill="black",
        font=ImageFont.load_default(size=64),
    )
    image = image.resize((240, 36), Image.Resampling.LANCZOS)
    image = image.resize((1200, 180), Image.Resampling.NEAREST)
    image = image.filter(ImageFilter.GaussianBlur(radius=0.6))
    path = Path(tmp_path) / "degraded-invoice.png"
    image.save(path)

    result = processor.extract_text(path).upper()

    assert "INVOICE" in result
    assert "12345" in result

import logging
import os
from pathlib import Path

import pandas as pd
import pytesseract
from PIL import Image, ImageSequence
from pypdf import PdfReader

logger = logging.getLogger(__name__)

configured_tesseract = os.environ.get("TESSERACT_CMD")
if configured_tesseract:
    pytesseract.pytesseract.tesseract_cmd = configured_tesseract
elif os.name == "nt":
    for program_files in (
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
    ):
        if not program_files:
            continue
        bundled_tesseract = Path(program_files) / "Tesseract-OCR" / "tesseract.exe"
        if bundled_tesseract.is_file():
            pytesseract.pytesseract.tesseract_cmd = str(bundled_tesseract)
            break

INVOICE_FIELD_ALIASES = {
    "invoice number": ("invoice number", "invoice no", "invoice #", "inv number"),
    "invoice date": ("invoice date", "date"),
    "supplier": ("supplier", "supplier name", "vendor", "vendor name", "from"),
    "customer": ("customer", "customer name", "bill to"),
    "subtotal": ("subtotal", "sub total", "net amount"),
    "tax": ("tax", "vat", "gst"),
    "total": ("total", "invoice total", "grand total", "amount due", "total due"),
    "currency": ("currency",),
}


def _normalized_label(value: object) -> str:
    return " ".join(str(value).lower().replace("_", " ").replace("-", " ").split())


def _invoice_label(value: object) -> str | None:
    label = _normalized_label(value)
    for canonical, aliases in INVOICE_FIELD_ALIASES.items():
        if label in aliases:
            return canonical
    return None


def _format_table(name: str, frame: pd.DataFrame) -> str:
    lines = [f"Sheet: {name}"]
    if frame.shape[1] == 2:
        left_header, right_header = (_normalized_label(value) for value in frame.columns)
        if left_header in {"field", "label", "name", "key"} and right_header in {
            "value",
            "amount",
            "data",
        }:
            for _, row in frame.iterrows():
                label = _invoice_label(row.iloc[0])
                value = str(row.iloc[1]).strip()
                if label and value:
                    lines.append(f"{label}: {value}")

    column_labels = [_invoice_label(column) for column in frame.columns]
    if len(frame.index) == 1 and any(column_labels):
        row = frame.iloc[0]
        for column, label in zip(frame.columns, column_labels):
            value = str(row[column]).strip()
            if label and value:
                lines.append(f"{label}: {value}")

    lines.append(frame.to_string(index=False))
    return "\n".join(lines)


def _extract_pdf(path: Path) -> str:
    """Extract text from PDF - digital text first, OCR for scanned pages."""
    reader = PdfReader(path)
    pages = [(page.extract_text() or "").strip() for page in reader.pages]
    
    # If all pages have text, it's a digital PDF
    if all(pages):
        return "\n\n".join(
            f"Page {page_number}\n{text}"
            for page_number, text in enumerate(pages, start=1)
        )
    
    # Mix of text and/or scanned pages - use PyMuPDF + Tesseract
    import fitz
    
    output = []
    with fitz.open(path) as document:
        for page_number, text in enumerate(pages, start=1):
            if text:
                output.append(f"Page {page_number}\n{text}")
                continue
            page = document.load_page(page_number - 1)
            pixmap = page.get_pixmap(dpi=200, alpha=False)
            image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
            ocr_text = pytesseract.image_to_string(image)
            output.append(f"Page {page_number}\n{ocr_text.strip()}")
    return "\n\n".join(output)


def _extract_image(path: Path) -> str:
    """Extract text from image using OCR."""
    with Image.open(path) as image:
        # Handle multi-frame images (e.g., GIFs)
        texts = []
        for frame in ImageSequence.Iterator(image):
            ocr_text = pytesseract.image_to_string(frame.copy())
            if ocr_text.strip():
                texts.append(ocr_text.strip())
        return "\n\n".join(texts)


def _extract_spreadsheet(path: Path) -> str:
    """Extract text from spreadsheet (XLSX, XLS, CSV)."""
    sheets = pd.read_excel(path, sheet_name=None, dtype=str, keep_default_na=False)
    return "\n\n".join(
        _format_table(sheet_name, frame)
        for sheet_name, frame in sheets.items()
    )


def _extract_csv(path: Path) -> str:
    """Extract text from CSV file."""
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    return _format_table("CSV", frame)


def extract_text(path: Path) -> str:
    """Extract text from document based on file type."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _extract_pdf(path)
    if suffix in {".jpg", ".jpeg", ".png", ".tif", ".tiff"}:
        return _extract_image(path)
    if suffix in {".xlsx", ".xls"}:
        return _extract_spreadsheet(path)
    if suffix == ".csv":
        return _extract_csv(path)
    raise ValueError(f"Unsupported document format: {suffix or '(no extension)'}")

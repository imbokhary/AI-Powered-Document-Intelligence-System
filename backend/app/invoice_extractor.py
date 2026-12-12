"""Invoice information extraction module.

Extracts structured invoice data from extracted document text.
Handles missing/uncertain information without inventing values.
"""
import re
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class InvoiceData:
    """Structured invoice data container."""

    def __init__(
        self,
        invoice_number: Optional[str] = None,
        invoice_date: Optional[str] = None,
        supplier_name: Optional[str] = None,
        customer_name: Optional[str] = None,
        subtotal: Optional[float] = None,
        tax: Optional[float] = None,
        total: Optional[float] = None,
        currency: Optional[str] = None,
        line_items: Optional[List[Dict[str, Any]]] = None,
        raw_text: Optional[str] = None,
    ):
        self.invoice_number = invoice_number
        self.invoice_date = invoice_date
        self.supplier_name = supplier_name
        self.customer_name = customer_name
        self.subtotal = subtotal
        self.tax = tax
        self.total = total
        self.currency = currency
        self.line_items = line_items or []
        self.raw_text = raw_text

    def to_dict(self) -> Dict[str, Any]:
        """Convert to a stable schema, leaving unavailable fields as null."""
        return {
            "invoice_number": self.invoice_number,
            "invoice_date": self.invoice_date,
            "supplier_name": self.supplier_name,
            "customer_name": self.customer_name,
            "subtotal": self.subtotal,
            "tax": self.tax,
            "total": self.total,
            "currency": self.currency,
            "line_items": self.line_items,
        }

    def to_json(self) -> str:
        """Convert to JSON string."""
        import json
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    def __str__(self) -> str:
        return self.to_json()


def extract_invoice_number(text: str) -> Optional[str]:
    """Extract invoice number from text."""
    labeled_patterns = (
        r"\b(?:invoice\s*(?:number|no\.?|#)|bill\s*(?:number|no\.?|#))"
        r"\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9\-/]*)",
        r"\binvoice\s*[:#]\s*([A-Za-z0-9][A-Za-z0-9\-/]*)",
    )
    for pattern in labeled_patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1).strip()

    match = re.search(r"\b(INV-[A-Za-z0-9][A-Za-z0-9\-/]*)\b", text, re.IGNORECASE)
    if match:
        return match.group(1)

    # Try to find any line that looks like an invoice number
    lines = text.split("\n")
    for line in lines:
        # Invoice numbers often contain dashes and alphanumeric chars
        if re.match(r"^[A-Z0-9\-/]{5,30}$", line.strip(), re.IGNORECASE):
            # Skip lines that are clearly totals, dates, etc.
            if not re.search(r"(total|subtotal|tax|date|page)", line, re.IGNORECASE):
                return line.strip()

    return None


def extract_invoice_date(text: str) -> Optional[str]:
    """Extract an explicitly labeled, valid date without guessing ambiguous formats."""
    date_pattern = re.compile(
        r"\b("
        r"\d{4}[-/]\d{1,2}[-/]\d{1,2}"
        r"|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}"
        r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4}"
        r"|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4}"
        r")\b",
        re.IGNORECASE,
    )
    date_lines = [
        line for line in text.splitlines()
        if re.search(r"\b(?:invoice\s+date|date)\b", line, re.IGNORECASE)
    ]
    for line in date_lines:
        match = date_pattern.search(line)
        if not match:
            continue
        value = match.group(1)
        formats = (
            ("%Y-%m-%d", "%Y/%m/%d")
            if re.match(r"^\d{4}", value)
            else ("%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y",
                  "%d %B %Y", "%d %b %Y")
        )
        if re.match(r"^\d{1,2}[-/]\d{1,2}[-/]\d{2,4}$", value):
            first, second, _ = re.split(r"[-/]", value)
            if int(first) <= 12 and int(second) <= 12:
                return None
            formats = ("%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%m-%d-%y")
            if int(first) > 12:
                formats = ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y")
        for date_format in formats:
            try:
                return datetime.strptime(value, date_format).date().isoformat()
            except ValueError:
                continue
    return None


def extract_supplier_name(text: str) -> Optional[str]:
    """Extract supplier/vendor name from text."""
    patterns = [
        r"^\s*(?:from|supplier|vendor|sold\s+by)\s*:\s*([^\r\n]{2,80})",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if match:
            name = match.group(1).strip()
            if 2 <= len(name) <= 50 and not re.search(r"\d{5,}", name):
                return name
    return None


def extract_customer_name(text: str) -> Optional[str]:
    """Extract customer name from text."""
    patterns = [
        r"^\s*(?:bill\s+to|customer|sold\s+to)\s*:\s*([^\r\n]{2,80})",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if match:
            name = match.group(1).strip()
            if 2 <= len(name) <= 50:
                return name
    return None


def extract_line_items(text: str) -> List[Dict[str, Any]]:
    """Extract line items from invoice text."""
    line_items = []
    lines = text.split("\n")
    amount = r"(?:[$€£]\s*)?(\d[\d,]*(?:\.\d{1,2})?)"
    for line in lines:
        parts = [part.strip() for part in line.split("|")]
        if len(parts) >= 4:
            has_item_number = len(parts) >= 5 and parts[2].isdigit()
            description_index = 1 if has_item_number else 0
            quantity_index = description_index + 1
            unit_index = quantity_index + 1
            total_index = unit_index + 1
            if not parts[quantity_index].isdigit() or total_index >= len(parts):
                continue
            description = parts[description_index]
            unit_match = re.fullmatch(amount, parts[unit_index])
            total_match = re.fullmatch(amount, parts[total_index])
            if description and unit_match and total_match:
                line_items.append({
                    "description": description[:100],
                    "quantity": int(parts[quantity_index]),
                    "unit_price": round(float(unit_match.group(1).replace(",", "")), 2),
                    "total_price": round(float(total_match.group(1).replace(",", "")), 2),
                })
                continue

        match = re.search(
            rf"^\s*(.+?)\s+(\d+)\s*(?:x|ea|each|pcs|pieces)?\s+{amount}\s+{amount}\s*$",
            line,
            re.IGNORECASE,
        )
        if match:
            description, quantity, unit_price, total_price = match.groups()
            line_items.append({
                "description": description.strip()[:100],
                "quantity": int(quantity),
                "unit_price": round(float(unit_price.replace(",", "")), 2),
                "total_price": round(float(total_price.replace(",", "")), 2),
            })
    return line_items


_MONEY_PATTERN = re.compile(r"(?:[$€£]\s*)?(-?\d[\d,]*(?:\.\d{1,2})?)")


def _extract_labeled_amount(text: str, labels: str) -> Optional[float]:
    for line in text.splitlines():
        match = re.search(rf"\b(?:{labels})\b\s*[:=]?\s*", line, re.IGNORECASE)
        if not match:
            continue
        amount_match = _MONEY_PATTERN.search(line, match.end())
        if amount_match:
            try:
                return round(float(amount_match.group(1).replace(",", "")), 2)
            except ValueError:
                continue
    return None


def extract_subtotal(text: str) -> Optional[float]:
    return _extract_labeled_amount(text, r"sub[\s-]?total|net\s+amount")


def extract_tax(text: str) -> Optional[float]:
    return _extract_labeled_amount(text, r"tax|vat|gst")


def extract_total(text: str) -> Optional[float]:
    return _extract_labeled_amount(text, r"grand\s+total|amount\s+due|total\s+due|total")


def extract_currency(text: str) -> Optional[str]:
    currencies = (
        (r"\bUSD\b|US\s*\$", "USD"),
        (r"\bEUR\b|€", "EUR"),
        (r"\bGBP\b|£", "GBP"),
        (r"\bCAD\b|CA\s*\$", "CAD"),
        (r"\bAUD\b|AU\s*\$", "AUD"),
        (r"\bJPY\b|¥", "JPY"),
        (r"\bINR\b|₹", "INR"),
    )
    for pattern, currency in currencies:
        if re.search(pattern, text, re.IGNORECASE):
            return currency
    return None


def validate_extraction(invoice_data: InvoiceData) -> List[Dict[str, str]]:
    """Validate extracted invoice data and return list of validation errors."""
    errors = []
    
    # Check required fields
    if not invoice_data.invoice_number:
        errors.append({"field": "invoice_number", "message": "Invoice number not found"})
    
    if not invoice_data.invoice_date:
        errors.append({"field": "invoice_date", "message": "Invoice date not found"})
    
    if not invoice_data.supplier_name:
        errors.append({"field": "supplier_name", "message": "Supplier name not found"})
    
    # Validate numeric consistency
    if invoice_data.subtotal is not None and invoice_data.total is not None:
        expected_total = invoice_data.subtotal + (invoice_data.tax or 0)
        if abs(expected_total - invoice_data.total) > 0.01:
            errors.append({
                "field": "numeric_consistency",
                "message": f"Subtotal (${invoice_data.subtotal}) + Tax (${invoice_data.tax}) = ${expected_total:.2f} ≠ Total (${invoice_data.total})",
            })
    
    # Check for missing fields
    if invoice_data.subtotal is None:
        errors.append({"field": "subtotal", "message": "Subtotal not found - may affect validation"})
    
    if invoice_data.total is None:
        errors.append({"field": "total", "message": "Total amount not found - cannot validate"})
    
    # Check line items
    if not invoice_data.line_items:
        errors.append({"field": "line_items", "message": "No line items found"})
    elif invoice_data.subtotal is not None:
        items_total = sum(item["total_price"] for item in invoice_data.line_items)
        if abs(items_total - invoice_data.subtotal) > 0.01:
            errors.append({
                "field": "line_items",
                "message": f"Line items sum to {items_total:.2f}, which differs from subtotal {invoice_data.subtotal:.2f}",
            })
    
    return errors


def extract_invoice_data(raw_text: str) -> Dict[str, Any]:
    """Extract all invoice data from raw text and return structured result.
    
    Returns dict with extracted data and validation errors.
    Handles missing/uncertain information without inventing values.
    """
    # Extract all fields
    invoice_number = extract_invoice_number(raw_text)
    invoice_date = extract_invoice_date(raw_text)
    supplier_name = extract_supplier_name(raw_text)
    customer_name = extract_customer_name(raw_text)
    subtotal = extract_subtotal(raw_text)
    tax = extract_tax(raw_text)
    total = extract_total(raw_text)
    currency = extract_currency(raw_text)
    line_items = extract_line_items(raw_text)
    
    # Create InvoiceData object
    invoice_data = InvoiceData(
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        supplier_name=supplier_name,
        customer_name=customer_name,
        subtotal=subtotal,
        tax=tax,
        total=total,
        currency=currency,
        line_items=line_items,
        raw_text=raw_text,
    )
    
    # Validate and get errors
    validation_errors = validate_extraction(invoice_data)
    
    # Convert to dict, including fields even if None for completeness
    result = {
        "extracted_data": invoice_data.to_dict(),
        "validation_errors": validation_errors,
        "has_sufficient_data": (
            invoice_data.invoice_number is not None
            and invoice_data.supplier_name is not None
            and invoice_data.total is not None
        ),
    }
    
    return result


def extract_financial_amount(text: str, label: str = "") -> Optional[float]:
    """Extract monetary amount from text near a specific label."""
    if label:
        return _extract_labeled_amount(text, re.escape(label))
    match = _MONEY_PATTERN.search(text)
    return round(float(match.group(1).replace(",", "")), 2) if match else None
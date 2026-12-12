from backend.app.invoice_extractor import extract_invoice_data, extract_invoice_date


SAMPLE_INVOICE = """
INVOICE #INV-2024-001
Invoice Date: January 15, 2024
From: Acme Supplies Inc.
Bill To: XYZ Corporation
SUBTOTAL: $1,250.00
TAX: $125.00
TOTAL: $1,375.00
USD
Item | Description | Quantity | Price | Total
1 | Office chairs | 10 | $125.00 | $1,250.00
"""


def test_extracts_labeled_invoice_fields_without_guessing():
    result = extract_invoice_data(SAMPLE_INVOICE)

    assert result["extracted_data"] == {
        "invoice_number": "INV-2024-001",
        "invoice_date": "2024-01-15",
        "supplier_name": "Acme Supplies Inc.",
        "customer_name": "XYZ Corporation",
        "subtotal": 1250.0,
        "tax": 125.0,
        "total": 1375.0,
        "currency": "USD",
        "line_items": [
            {
                "description": "Office chairs",
                "quantity": 10,
                "unit_price": 125.0,
                "total_price": 1250.0,
            }
        ],
    }
    assert result["validation_errors"] == []
    assert result["has_sufficient_data"] is True


def test_ambiguous_numeric_date_is_not_guessed():
    assert extract_invoice_date("Invoice Date: 03/04/2024") is None


def test_missing_invoice_values_remain_null():
    result = extract_invoice_data("Invoice document")

    assert result["extracted_data"]["invoice_number"] is None
    assert result["extracted_data"]["total"] is None
    assert result["has_sufficient_data"] is False

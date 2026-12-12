from backend.app.evaluation import DEFAULT_DATASET, evaluate_dataset


def test_synthetic_evaluation_reports_all_fields_and_documents():
    report = evaluate_dataset(DEFAULT_DATASET)

    assert report["dataset_size"] == 3
    assert 0 <= report["metrics"]["field_exact_match_accuracy"] <= 1
    assert report["metrics"]["processing_success_rate"] == 1
    assert report["metrics"]["processing_failure_rate"] == 0
    assert set(report["metrics"]["per_field_accuracy"]) == {
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "subtotal",
        "tax",
        "total",
        "currency",
        "line_items",
    }

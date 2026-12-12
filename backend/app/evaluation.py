import argparse
import json
import math
import statistics
import time
from pathlib import Path
from typing import Any

from .invoice_extractor import extract_invoice_data

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = PROJECT_ROOT / "evaluation" / "labeled_invoices.jsonl"
INVOICE_FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
    "line_items",
)


def _values_match(actual: Any, expected: Any) -> bool:
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return math.isclose(actual, expected, rel_tol=0, abs_tol=0.01)
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _values_match(actual_item, expected_item)
            for actual_item, expected_item in zip(actual, expected)
        )
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _values_match(actual[key], expected[key]) for key in expected
        )
    return actual == expected


def load_dataset(path: Path) -> list[dict]:
    samples = []
    with path.open(encoding="utf-8") as dataset_file:
        for line_number, line in enumerate(dataset_file, start=1):
            if not line.strip():
                continue
            sample = json.loads(line)
            if not isinstance(sample.get("text"), str) or not isinstance(
                sample.get("expected"), dict
            ):
                raise ValueError(f"Invalid dataset record on line {line_number}")
            missing = set(INVOICE_FIELDS) - sample["expected"].keys()
            if missing:
                raise ValueError(
                    f"Dataset record on line {line_number} is missing labels: "
                    + ", ".join(sorted(missing))
                )
            samples.append(sample)
    if not samples:
        raise ValueError(f"Evaluation dataset is empty: {path}")
    return samples


def evaluate_dataset(path: Path = DEFAULT_DATASET) -> dict:
    samples = load_dataset(path)
    field_totals = {field: 0 for field in INVOICE_FIELDS}
    field_correct = {field: 0 for field in INVOICE_FIELDS}
    durations = []
    successful = 0
    sufficient = 0
    failures = []
    document_results = []

    for sample in samples:
        started = time.perf_counter()
        try:
            result = extract_invoice_data(sample["text"])
        except Exception as error:
            duration = time.perf_counter() - started
            durations.append(duration)
            failures.append({
                "id": sample.get("id"),
                "error": f"{error.__class__.__name__}: {error}",
            })
            document_results.append({
                "id": sample.get("id"),
                "success": False,
                "elapsed_seconds": duration,
            })
            for field in INVOICE_FIELDS:
                field_totals[field] += 1
            continue

        duration = time.perf_counter() - started
        durations.append(duration)
        successful += 1
        sufficient += int(result["has_sufficient_data"])
        actual = result["extracted_data"]
        correct_fields = []
        incorrect_fields = []
        for field in INVOICE_FIELDS:
            field_totals[field] += 1
            if _values_match(actual.get(field), sample["expected"][field]):
                field_correct[field] += 1
                correct_fields.append(field)
            else:
                incorrect_fields.append(field)
        document_results.append({
            "id": sample.get("id"),
            "success": True,
            "has_sufficient_data": result["has_sufficient_data"],
            "elapsed_seconds": duration,
            "correct_fields": correct_fields,
            "incorrect_fields": incorrect_fields,
        })

    total_fields = sum(field_totals.values())
    correct_fields_count = sum(field_correct.values())
    sorted_durations = sorted(durations)
    p95_index = max(0, math.ceil(len(sorted_durations) * 0.95) - 1)
    return {
        "dataset": str(path),
        "dataset_size": len(samples),
        "dataset_origin": "Synthetic, hand-labeled smoke fixtures; not representative business data.",
        "measurement_scope": (
            "Heuristic invoice extraction from labeled plain text; excludes file "
            "parsing, OCR, embedding, and network/model startup."
        ),
        "metrics": {
            "field_exact_match_accuracy": (
                correct_fields_count / total_fields if total_fields else 0
            ),
            "per_field_accuracy": {
                field: {
                    "correct": field_correct[field],
                    "total": field_totals[field],
                    "accuracy": (
                        field_correct[field] / field_totals[field]
                        if field_totals[field]
                        else 0
                    ),
                }
                for field in INVOICE_FIELDS
            },
            "processing_success_rate": successful / len(samples),
            "processing_failure_rate": len(failures) / len(samples),
            "sufficient_data_rate": sufficient / len(samples),
            "average_extraction_seconds": statistics.mean(durations),
            "p95_extraction_seconds": sorted_durations[p95_index],
        },
        "failures": failures,
        "documents": document_results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate invoice extraction on JSONL labels.")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()

    report = evaluate_dataset(arguments.dataset)
    output = json.dumps(report, indent=2)
    if arguments.output:
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        arguments.output.write_text(output + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()

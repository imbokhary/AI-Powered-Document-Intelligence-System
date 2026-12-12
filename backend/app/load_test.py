"""Small, repeatable HTTP load check for a running deployment."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import urlopen


def _request(base_url: str, index: int, timeout: float) -> dict:
    endpoint = "/api/health" if index % 2 == 0 else "/api/documents"
    started = perf_counter()
    status = None
    error = None
    try:
        with urlopen(f"{base_url}{endpoint}", timeout=timeout) as response:
            status = response.status
            response.read()
    except HTTPError as exception:
        status = exception.code
        error = exception.__class__.__name__
    except (TimeoutError, URLError, OSError) as exception:
        error = exception.__class__.__name__
    return {
        "endpoint": endpoint,
        "status": status,
        "error": error,
        "elapsed_ms": (perf_counter() - started) * 1000,
    }


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(percentile * len(ordered)) - 1)]


def run_load_test(
    base_url: str,
    request_count: int,
    concurrency: int,
    timeout: float,
) -> dict:
    parsed_url = urlsplit(base_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ValueError("base_url must be an absolute http:// or https:// URL")
    if parsed_url.username or parsed_url.password or parsed_url.query or parsed_url.fragment:
        raise ValueError("base_url must not contain credentials, query, or fragment")
    if not 1 <= request_count <= 10000:
        raise ValueError("request_count must be between 1 and 10000")
    if not 1 <= concurrency <= 200:
        raise ValueError("concurrency must be between 1 and 200")
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    normalized_url = base_url.rstrip("/")
    started = perf_counter()
    results = []
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = [
            executor.submit(_request, normalized_url, index, timeout)
            for index in range(request_count)
        ]
        for future in as_completed(futures):
            results.append(future.result())
    elapsed_seconds = perf_counter() - started

    latencies = [result["elapsed_ms"] for result in results]
    status_counts: dict[str, int] = {}
    endpoint_counts: dict[str, int] = {}
    for result in results:
        status_key = str(result["status"]) if result["status"] is not None else "error"
        status_counts[status_key] = status_counts.get(status_key, 0) + 1
        endpoint_counts[result["endpoint"]] = endpoint_counts.get(result["endpoint"], 0) + 1
    failures = sum(
        result["status"] is None or not 200 <= result["status"] < 300
        for result in results
    )
    return {
        "base_url": normalized_url,
        "requests": request_count,
        "concurrency": concurrency,
        "successful_requests": request_count - failures,
        "failure_count": failures,
        "failure_rate": failures / request_count,
        "elapsed_seconds": elapsed_seconds,
        "throughput_requests_per_second": request_count / elapsed_seconds,
        "latency_ms": {
            "p50": _percentile(latencies, 0.50),
            "p95": _percentile(latencies, 0.95),
            "max": max(latencies),
        },
        "status_counts": status_counts,
        "endpoint_counts": endpoint_counts,
        "errors": sorted(
            {result["error"] for result in results if result["error"] is not None}
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--max-p95-ms", type=float)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.max_p95_ms is not None and args.max_p95_ms <= 0:
        parser.error("--max-p95-ms must be positive")

    try:
        report = run_load_test(
            args.base_url,
            args.requests,
            args.concurrency,
            args.timeout,
        )
    except ValueError as error:
        parser.error(str(error))
    report["scope"] = (
        "Concurrent GET requests to /api/health and /api/documents only; "
        "does not measure worker, OCR, embeddings, or production-scale capacity."
    )
    report["configured_max_p95_ms"] = args.max_p95_ms
    formatted_report = json.dumps(report, indent=2)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(formatted_report + "\n", encoding="utf-8")
    print(formatted_report)
    if report["failure_rate"] > 0:
        return 1
    if (
        args.max_p95_ms is not None
        and report["latency_ms"]["p95"] > args.max_p95_ms
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

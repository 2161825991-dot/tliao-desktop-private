#!/usr/bin/env python3
import argparse
import concurrent.futures
import json
import math
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request


def percentile(values, fraction):
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * fraction) - 1))
    return ordered[index]


def request_once(url, token, timeout):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    request = urllib.request.Request(url, headers=headers, method="GET")
    started = time.perf_counter()
    try:
        # The CLI rejects non-HTTP(S) base URLs before requests are scheduled.
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310
            response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        error.read()
        status = error.code
    except Exception:
        status = 0
    return status, (time.perf_counter() - started) * 1000


def main():
    parser = argparse.ArgumentParser(description="Fixed-rate t聊 HTTP load probe.")
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--token", default="")
    parser.add_argument("--path", default="/status")
    parser.add_argument("--rps", type=int, default=200)
    parser.add_argument("--duration", type=int, default=10)
    parser.add_argument("--workers", type=int, default=256)
    parser.add_argument("--timeout", type=float, default=5)
    parser.add_argument("--p95-limit-ms", type=float, default=500)
    parser.add_argument("--error-rate-limit", type=float, default=0.001)
    args = parser.parse_args()

    parsed = urllib.parse.urlsplit(args.base_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise SystemExit("--base-url must be an http(s) origin")
    total = args.rps * args.duration
    interval = 1.0 / args.rps
    url = args.base_url.rstrip("/") + args.path
    futures = []
    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        for index in range(total):
            target = started + index * interval
            delay = target - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            futures.append(pool.submit(request_once, url, args.token, args.timeout))
        results = [future.result() for future in futures]
    elapsed = time.perf_counter() - started
    latencies = [latency for _status, latency in results]
    errors = sum(1 for status, _latency in results if status < 200 or status >= 400)
    error_rate = errors / max(1, len(results))
    summary = {
        "requests": len(results),
        "elapsed_seconds": round(elapsed, 3),
        "achieved_rps": round(len(results) / elapsed, 2),
        "p50_ms": round(statistics.median(latencies), 2),
        "p95_ms": round(percentile(latencies, 0.95), 2),
        "p99_ms": round(percentile(latencies, 0.99), 2),
        "errors": errors,
        "error_rate": round(error_rate, 6),
    }
    print(json.dumps(summary, ensure_ascii=False))
    if summary["p95_ms"] > args.p95_limit_ms or error_rate > args.error_rate_limit:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

import threading
from bisect import bisect_left


_BUCKETS = (0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 2.0, 3.0, 5.0, 10.0, 30.0)
_results = dict.fromkeys(("LIKELY_VALID", "LIKELY_INVALID", "NEEDS_MANUAL_REVIEW", "ERROR"), 0)
_duration_counts = [0] * (len(_BUCKETS) + 1)
_duration_sum = 0.0
_lock = threading.Lock()


def record_analysis(outcome: str, seconds: float) -> None:
    global _duration_sum
    with _lock:
        _results[outcome if outcome in _results else "ERROR"] += 1
        _duration_counts[bisect_left(_BUCKETS, seconds)] += 1
        _duration_sum += seconds


def analysis_metrics() -> str:
    with _lock:
        results = _results.copy()
        duration_counts = _duration_counts.copy()
        duration_sum = _duration_sum
    prefix = "compost_ml_analysis_duration_seconds"
    lines = [
        "# HELP compost_ml_analysis_results_total Completed ML analysis attempts by outcome.",
        "# TYPE compost_ml_analysis_results_total counter",
        *(f'compost_ml_analysis_results_total{{result="{result}"}} {count}' for result, count in results.items()),
        f"# HELP {prefix} ML analysis request duration including photo loading.",
        f"# TYPE {prefix} histogram",
    ]
    cumulative = 0
    for limit, count in zip((*_BUCKETS, "+Inf"), duration_counts, strict=True):
        cumulative += count
        lines.append(f'{prefix}_bucket{{le="{limit}"}} {cumulative}')
    lines.extend((f"{prefix}_sum {duration_sum}", f"{prefix}_count {cumulative}"))
    return "\n".join(lines) + "\n"

"""Throttle-aware maps batch runner with slowdown, zero-result, and failure stop rules."""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Callable, Sequence

EXIT_OK = 0
EXIT_STOPPED_ZERO_RESULTS = 2
EXIT_STOPPED_SLOWDOWN = 3
EXIT_STOPPED_FAILED_JOBS = 4
EXIT_CONFIG_ERROR = 5
EXIT_INTERRUPTED = 130


@dataclass(frozen=True)
class MapsBatchConfig:
    """Stop thresholds protecting local IP and avoiding quiet throttle truncation."""

    max_consecutive_zero: int = 3
    max_failed_jobs: int = 3
    slowdown_factor: float = 3.0
    min_baseline_batches: int = 2


@dataclass(frozen=True)
class BatchTelemetry:
    """Observed timing and row count for one executed maps batch query."""

    batch_id: str
    query: str
    rows_found: int
    duration_seconds: float
    failed: bool = False
    error: str = ""


@dataclass(frozen=True)
class MapsBatchReport:
    """Structured exit report from run_maps_batches."""

    exit_code: int
    stop_reason: str
    batches_completed: int
    total_rows: int
    telemetry: list[BatchTelemetry] = field(default_factory=list)


def _validate_config(cfg: MapsBatchConfig) -> str | None:
    if cfg.max_consecutive_zero < 1:
        return "max_consecutive_zero must be >= 1"
    if cfg.max_failed_jobs < 1:
        return "max_failed_jobs must be >= 1"
    if cfg.slowdown_factor <= 1.0:
        return "slowdown_factor must be > 1.0"
    if cfg.min_baseline_batches < 1:
        return "min_baseline_batches must be >= 1"
    return None


def run_maps_batches(
    queries: Sequence[str],
    executor: Callable[[str], BatchTelemetry],
    config: MapsBatchConfig | None = None,
) -> MapsBatchReport:
    """Run maps queries sequentially and halt immediately on throttle or failure signals."""
    cfg = config if config is not None else MapsBatchConfig()
    cfg_err = _validate_config(cfg)
    if cfg_err is not None:
        return MapsBatchReport(
            exit_code=EXIT_CONFIG_ERROR,
            stop_reason=cfg_err,
            batches_completed=0,
            total_rows=0,
            telemetry=[],
        )

    telemetry: list[BatchTelemetry] = []
    total_rows = 0
    consecutive_zero = 0
    failed_jobs = 0
    baseline_samples: list[float] = []
    baseline_median: float | None = None

    for query in queries:
        try:
            result = executor(query)
        except KeyboardInterrupt:
            return MapsBatchReport(
                exit_code=EXIT_INTERRUPTED,
                stop_reason=f"interrupted while running query {query!r}",
                batches_completed=len(telemetry),
                total_rows=total_rows,
                telemetry=telemetry,
            )

        telemetry.append(result)
        total_rows += max(0, int(result.rows_found))

        if result.failed:
            failed_jobs += 1
            if failed_jobs >= cfg.max_failed_jobs:
                return MapsBatchReport(
                    exit_code=EXIT_STOPPED_FAILED_JOBS,
                    stop_reason=(
                        f"failed jobs limit reached ({failed_jobs}/{cfg.max_failed_jobs})"
                    ),
                    batches_completed=len(telemetry),
                    total_rows=total_rows,
                    telemetry=telemetry,
                )
            continue

        if result.rows_found <= 0:
            consecutive_zero += 1
            if consecutive_zero >= cfg.max_consecutive_zero:
                return MapsBatchReport(
                    exit_code=EXIT_STOPPED_ZERO_RESULTS,
                    stop_reason=(
                        f"consecutive zero-result batches reached "
                        f"({consecutive_zero}/{cfg.max_consecutive_zero})"
                    ),
                    batches_completed=len(telemetry),
                    total_rows=total_rows,
                    telemetry=telemetry,
                )
        else:
            consecutive_zero = 0

        if result.duration_seconds > 0.0:
            if baseline_median is None:
                baseline_samples.append(result.duration_seconds)
                if len(baseline_samples) >= cfg.min_baseline_batches:
                    baseline_median = statistics.median(baseline_samples)
            elif result.duration_seconds >= cfg.slowdown_factor * baseline_median:
                return MapsBatchReport(
                    exit_code=EXIT_STOPPED_SLOWDOWN,
                    stop_reason=(
                        f"batch slowdown detected ({result.duration_seconds:.2f}s >= "
                        f"{cfg.slowdown_factor:g}x baseline {baseline_median:.2f}s)"
                    ),
                    batches_completed=len(telemetry),
                    total_rows=total_rows,
                    telemetry=telemetry,
                )

    return MapsBatchReport(
        exit_code=EXIT_OK,
        stop_reason="complete",
        batches_completed=len(telemetry),
        total_rows=total_rows,
        telemetry=telemetry,
    )

"""Strict validator for canonical 6-status Envelope payloads."""

from __future__ import annotations

import math
from typing import Any
from urllib.parse import urlsplit

from openprospect.contracts import (
    VALID_CONFIDENCE_BANDS,
    VALID_METHODS,
    VALID_SOURCE_TIERS,
    VALID_STATUSES,
    Envelope,
    band_for_confidence,
    canonicalize_url,
)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_SCHEMA_ERROR = 3
EXIT_INVARIANT_ERROR = 4

_REQUIRED_KEYS: tuple[str, ...] = (
    "task",
    "subject_id",
    "status",
    "method",
    "confidence",
    "confidence_band",
    "value",
    "evidence",
    "notes",
)

_EMPTY_OUTCOME_STATUSES: frozenset[str] = frozenset(
    {
        "not_found",
        "insufficient_input",
        "provider_failure",
        "budget_exhausted",
    }
)


def _is_canonical_http_url(url: str) -> tuple[bool, str]:
    raw = url.strip()
    if not raw or raw != url:
        return False, "URL has leading or trailing whitespace or is empty"
    if "#" in raw:
        return False, f"URL contains fragment: {raw!r}"
    try:
        canonical = canonicalize_url(raw)
    except ValueError as exc:
        return False, str(exc)

    if raw == canonical:
        return True, ""

    parsed = urlsplit(raw)
    if parsed.path == "" and not parsed.query and f"{raw}/" == canonical:
        return True, ""

    return False, f"URL is not canonical (expected {canonical!r}, got {raw!r})"


def validate_envelope_dict(raw: dict[str, Any]) -> tuple[int, list[str]]:
    """Validate a serialized Envelope dict against schema and semantic invariants."""
    if not isinstance(raw, dict):
        return EXIT_USAGE, ["envelope payload must be a mapping"]

    schema_errors: list[str] = []
    for key in _REQUIRED_KEYS:
        if key not in raw:
            schema_errors.append(f"missing required key: {key}")
    if schema_errors:
        return EXIT_SCHEMA_ERROR, schema_errors

    task = raw["task"]
    subject_id = raw["subject_id"]
    status = raw["status"]
    method = raw["method"]
    confidence = raw["confidence"]
    confidence_band = raw["confidence_band"]
    evidence = raw["evidence"]
    notes = raw["notes"]
    refusals = raw.get("refusals", [])
    provider_errors = raw.get("provider_errors", [])
    provenance = raw.get("provenance", {})

    if not isinstance(task, str) or not task.strip():
        schema_errors.append("task must be a non-empty string")
    if not isinstance(subject_id, str) or not subject_id.strip():
        schema_errors.append("subject_id must be a non-empty string")
    if not isinstance(status, str) or status not in VALID_STATUSES:
        schema_errors.append(f"invalid status: {status!r}")
    if not isinstance(method, str) or method not in VALID_METHODS:
        schema_errors.append(f"invalid method: {method!r}")
    if not isinstance(confidence_band, str) or confidence_band not in VALID_CONFIDENCE_BANDS:
        schema_errors.append(f"invalid confidence_band: {confidence_band!r}")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        schema_errors.append("confidence must be numeric")
    if not isinstance(evidence, list):
        schema_errors.append("evidence must be a list")
    if not isinstance(notes, str):
        schema_errors.append("notes must be a string")
    if not isinstance(refusals, list):
        schema_errors.append("refusals must be a list")
    if not isinstance(provider_errors, list) or not all(
        isinstance(err, str) for err in provider_errors
    ):
        schema_errors.append("provider_errors must be a list of strings")
    if not isinstance(provenance, dict):
        schema_errors.append("provenance must be a dict")

    if isinstance(evidence, list):
        for idx, item in enumerate(evidence):
            if not isinstance(item, dict):
                schema_errors.append(f"evidence[{idx}] must be a dict")
                continue
            if not isinstance(item.get("url"), str):
                schema_errors.append(f"evidence[{idx}].url must be a string")
            if not isinstance(item.get("shows"), str):
                schema_errors.append(f"evidence[{idx}].shows must be a string")
            tier = item.get("source_tier", "first_party_page")
            if not isinstance(tier, str) or tier not in VALID_SOURCE_TIERS:
                schema_errors.append(f"evidence[{idx}].source_tier invalid: {tier!r}")

    if schema_errors:
        return EXIT_SCHEMA_ERROR, schema_errors

    invariant_errors: list[str] = []
    conf_val = float(confidence)
    value = raw["value"]
    estimated_value = raw.get("estimated_value")

    if not math.isfinite(conf_val) or not (0.0 <= conf_val <= 1.0):
        invariant_errors.append(f"confidence must be within [0.0, 1.0], got {conf_val}")
    else:
        expected_band = band_for_confidence(conf_val)
        if confidence_band != expected_band:
            invariant_errors.append(
                f"confidence_band {confidence_band!r} does not match "
                f"confidence {conf_val} (expected {expected_band!r})"
            )

    if status == "resolved":
        if not evidence:
            invariant_errors.append("resolved envelope requires non-empty evidence")
        if method == "none":
            invariant_errors.append("resolved envelope requires non-'none' method")
        if conf_val <= 0.0:
            invariant_errors.append("resolved envelope requires confidence > 0.0")
        if method == "estimated":
            if value is not None:
                invariant_errors.append(
                    "resolved envelope with method='estimated' must set value to None"
                )
            if estimated_value is None:
                invariant_errors.append(
                    "resolved envelope with method='estimated' requires estimated_value"
                )
            if conf_val > 0.59:
                invariant_errors.append(
                    f"method='estimated' confidence must be <= 0.59 (got {conf_val})"
                )
        else:
            if value is None:
                invariant_errors.append(
                    f"resolved envelope with method={method!r} requires non-None value"
                )
    elif status == "held":
        if value is not None:
            invariant_errors.append("held envelope must have value=None")
        if method != "none":
            invariant_errors.append("held envelope must have method='none'")
    elif status in _EMPTY_OUTCOME_STATUSES:
        if value is not None:
            invariant_errors.append(f"{status} envelope must have value=None")
        if estimated_value is not None:
            invariant_errors.append(f"{status} envelope must have estimated_value=None")
        if conf_val != 0.0:
            invariant_errors.append(f"{status} envelope must have confidence == 0.0")
        if method != "none":
            invariant_errors.append(f"{status} envelope must have method == 'none'")
        if status == "provider_failure":
            non_empty_errors = [err for err in provider_errors if err.strip()]
            if not non_empty_errors:
                invariant_errors.append(
                    "provider_failure envelope requires non-empty provider_errors"
                )

    tiers: list[str] = []
    snippet_flags: list[bool] = []
    for idx, item in enumerate(evidence):
        url_str = str(item["url"])
        shows_str = str(item["shows"])
        tier = str(item.get("source_tier", "first_party_page"))
        is_snippet = bool(item.get("is_snippet", tier == "search_snippet"))

        ok_url, url_reason = _is_canonical_http_url(url_str)
        if not ok_url:
            invariant_errors.append(f"evidence[{idx}].url invalid: {url_reason}")
        if not shows_str.strip():
            invariant_errors.append(f"evidence[{idx}].shows must be non-empty")

        tiers.append(tier)
        snippet_flags.append(is_snippet or tier == "search_snippet")

    if evidence:
        if all(tier == "historical_archive" for tier in tiers) and conf_val > 0.59:
            invariant_errors.append(
                f"historical_archive-only evidence capped at confidence <= 0.59, got {conf_val}"
            )
        if all(snippet_flags) and conf_val > 0.65:
            invariant_errors.append(
                f"search-snippet-only evidence capped at confidence <= 0.65, got {conf_val}"
            )

    if invariant_errors:
        return EXIT_INVARIANT_ERROR, invariant_errors
    return EXIT_OK, []


def validate_envelope(env: Envelope) -> tuple[int, list[str]]:
    """Validate an Envelope instance against all schema and semantic invariants."""
    return validate_envelope_dict(env.to_dict())

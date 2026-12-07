"""Deterministic domain guards for validation, identity binding, extraction, and recovery."""

from openprospect.guards.anecdote_guard import AnecdoteCandidate, filter_anecdotes
from openprospect.guards.email_patterns import (
    PATTERN_DIRECTORY_HOSTS,
    PATTERN_NAMES,
    CoworkerEmail,
    infer_pattern,
    learn_domain_pattern,
    recover_email,
    render_pattern,
)
from openprospect.guards.envelope_validator import (
    EXIT_INVARIANT_ERROR,
    EXIT_OK,
    EXIT_SCHEMA_ERROR,
    EXIT_USAGE,
    validate_envelope,
    validate_envelope_dict,
)
from openprospect.guards.linkedin_matcher import LinkedInMatch, match_linkedin_hits
from openprospect.guards.person_guard import (
    ExtractedPerson,
    extract_people_from_page,
    is_demo_roster_page,
    is_plausible_person_name,
    is_praise_or_testimonial_context,
)
from openprospect.guards.stack_fingerprinter import (
    DEFAULT_SIGNATURES,
    SignalKind,
    StackCategory,
    StackDetection,
    StackSignature,
    fingerprint_stack,
)
from openprospect.guards.unit_guards import MetricExtraction, extract_sizing_metric
from openprospect.guards.website_binder import (
    DIRECTORY_HOSTS,
    AccountSeed,
    CandidateSite,
    bind_website,
    extract_json_ld_website,
    is_directory_host,
)

__all__ = [
    "AccountSeed",
    "AnecdoteCandidate",
    "CandidateSite",
    "CoworkerEmail",
    "DEFAULT_SIGNATURES",
    "DIRECTORY_HOSTS",
    "EXIT_INVARIANT_ERROR",
    "EXIT_OK",
    "EXIT_SCHEMA_ERROR",
    "EXIT_USAGE",
    "ExtractedPerson",
    "LinkedInMatch",
    "MetricExtraction",
    "PATTERN_DIRECTORY_HOSTS",
    "PATTERN_NAMES",
    "SignalKind",
    "StackCategory",
    "StackDetection",
    "StackSignature",
    "bind_website",
    "extract_json_ld_website",
    "extract_people_from_page",
    "extract_sizing_metric",
    "filter_anecdotes",
    "fingerprint_stack",
    "infer_pattern",
    "is_demo_roster_page",
    "is_directory_host",
    "is_plausible_person_name",
    "is_praise_or_testimonial_context",
    "learn_domain_pattern",
    "match_linkedin_hits",
    "recover_email",
    "render_pattern",
    "validate_envelope",
    "validate_envelope_dict",
]

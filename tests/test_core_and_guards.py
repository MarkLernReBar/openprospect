"""Comprehensive offline unit tests for core contracts, guards, and maps batch runner."""

from __future__ import annotations

from typing import Any

import pytest

from openprospect.contracts import (
    ContactsContract,
    Envelope,
    EvidenceItem,
    ICPContract,
    MeterBreachError,
    MeterLedger,
    MetersContract,
    RefusalReceipt,
    SizingMetricContract,
    ThresholdsContract,
    sha256_text,
)
from openprospect.dialect import DialectProber, QueryIntent, compile_ladder, compile_query
from openprospect.guards import (
    EXIT_INVARIANT_ERROR,
    EXIT_OK,
    EXIT_SCHEMA_ERROR,
    EXIT_USAGE,
    PATTERN_NAMES,
    AccountSeed,
    AnecdoteCandidate,
    CandidateSite,
    CoworkerEmail,
    bind_website,
    extract_json_ld_website,
    extract_people_from_page,
    extract_sizing_metric,
    filter_anecdotes,
    infer_pattern,
    is_demo_roster_page,
    is_directory_host,
    is_plausible_person_name,
    is_praise_or_testimonial_context,
    learn_domain_pattern,
    match_linkedin_hits,
    recover_email,
    render_pattern,
    validate_envelope,
    validate_envelope_dict,
)
from openprospect.maps_batch import (
    EXIT_CONFIG_ERROR,
    EXIT_INTERRUPTED,
    EXIT_STOPPED_FAILED_JOBS,
    EXIT_STOPPED_SLOWDOWN,
    EXIT_STOPPED_ZERO_RESULTS,
    BatchTelemetry,
    MapsBatchConfig,
    run_maps_batches,
)
from openprospect.maps_batch import (
    EXIT_OK as MAPS_EXIT_OK,
)
from openprospect.ports import (
    MailboxVerdict,
    MailTopology,
    PhoneVerdict,
    QuestionSpec,
    RetainedPage,
    SearchHit,
    SearchOutcome,
    Verdict,
)
from openprospect.spine import IdentifierSpine


def _make_page(
    url: str,
    markdown: str,
    *,
    source_tier: str = "first_party_page",
) -> RetainedPage:
    return RetainedPage(
        requested_url=url,
        final_url=url,
        status_code=200,
        transport_status="ok",
        sha256=sha256_text(markdown),
        markdown=markdown,
        source_tier=source_tier,  # type: ignore[arg-type]
    )


class _StubVerifyPort:
    def __init__(
        self,
        topologies: dict[str, MailTopology],
        verdicts: dict[str, MailboxVerdict] | None = None,
    ) -> None:
        self._topologies = topologies
        self._verdicts = verdicts or {}
        self.calls: list[tuple[str, str]] = []

    def probe_domain(self, domain: str) -> MailTopology:
        self.calls.append(("probe_domain", domain))
        return self._topologies.get(domain, MailTopology(domain=domain, mx_hosts=["mx.example"]))

    def verify_email(self, email: str) -> MailboxVerdict:
        self.calls.append(("verify_email", email))
        return self._verdicts.get(
            email,
            MailboxVerdict(email=email, status="unknown", provider="stub"),
        )

    def verify_phone(self, e164: str, full_name: str | None = None) -> PhoneVerdict:
        self.calls.append(("verify_phone", e164))
        return PhoneVerdict(phone_e164=e164, line_type="landline", provider="stub")


class _StubJudgePort:
    provider_name = "stub-judge"
    model_name = "stub-v1"

    def __init__(self, scores: dict[str, float]) -> None:
        self._scores = scores

    def judge_batch(
        self,
        items: list[dict[str, Any]],
        questions: dict[str, QuestionSpec],
    ) -> list[Verdict]:
        out: list[Verdict] = []
        for item in items:
            claim = str(item.get("claim", ""))
            score = self._scores.get(claim, 0.92)
            for q_name, spec in questions.items():
                out.append(
                    Verdict(
                        item_id=str(item["id"]),
                        question=q_name,
                        kind=spec.kind,
                        probability=score,
                        confidence=score,
                        provider=self.provider_name,
                        model=self.model_name,
                    )
                )
        return out


# ------------------------------------------------------------------ Envelope Validator


def test_envelope_validator_accepts_all_canonical_statuses() -> None:
    ev = [EvidenceItem(url="https://northstarhvac.example/about", shows="Founded 2012")]
    envelopes = [
        Envelope.resolved(
            task="website_binding",
            subject_id="acc-1",
            value="northstarhvac.example",
            method="corroborated",
            confidence=0.90,
            evidence=ev,
        ),
        Envelope.resolved(
            task="sizing",
            subject_id="acc-1",
            value=140,
            method="estimated",
            confidence=0.55,
            evidence=ev,
        ),
        Envelope.held(task="website_binding", subject_id="acc-1", notes="needs second key"),
        Envelope.not_found(task="website_binding", subject_id="acc-1", notes="none found"),
        Envelope.insufficient_input(task="website_binding", subject_id="acc-1", notes="blank"),
        Envelope.provider_failure(
            task="website_binding",
            subject_id="acc-1",
            errors=["upstream timeout"],
        ),
        Envelope.budget_exhausted(task="website_binding", subject_id="acc-1", notes="max fetches"),
    ]
    for env in envelopes:
        code, errors = validate_envelope(env)
        assert code == EXIT_OK, f"Unexpected errors for {env.status}: {errors}"
        assert errors == []


def test_envelope_validator_enforces_schema_and_invariants() -> None:
    assert validate_envelope_dict("not-a-dict")[0] == EXIT_USAGE  # type: ignore[arg-type]

    code, errs = validate_envelope_dict({"task": "x"})
    assert code == EXIT_SCHEMA_ERROR
    assert any("missing required key" in e for e in errs)

    # Estimated value must keep value=None and confidence <= 0.59.
    bad_est = Envelope.resolved(
        task="sizing",
        subject_id="acc-1",
        value=120,
        method="estimated",
        confidence=0.55,
        evidence=[EvidenceItem(url="https://northstarhvac.example/fleet", shows="120 trucks")],
    ).to_dict()
    bad_est["value"] = 120
    code, errs = validate_envelope_dict(bad_est)
    assert code == EXIT_INVARIANT_ERROR
    assert any("method='estimated'" in e for e in errs)

    over_est = Envelope.resolved(
        task="sizing",
        subject_id="acc-1",
        value=120,
        method="estimated",
        confidence=0.80,
        evidence=[EvidenceItem(url="https://northstarhvac.example/fleet", shows="120 trucks")],
    )
    code, errs = validate_envelope(over_est)
    assert code == EXIT_INVARIANT_ERROR
    assert any("<= 0.59" in e for e in errs)

    # Confidence band mismatch.
    bad_band = Envelope.resolved(
        task="sizing",
        subject_id="acc-1",
        value=50,
        method="explicit",
        confidence=0.90,
        evidence=[EvidenceItem(url="https://northstarhvac.example/fleet", shows="50 trucks")],
    ).to_dict()
    bad_band["confidence_band"] = "medium"
    assert validate_envelope_dict(bad_band)[0] == EXIT_INVARIANT_ERROR

    # Tracking params and fragments rejected.
    bad_url = Envelope.resolved(
        task="sizing",
        subject_id="acc-1",
        value=50,
        method="explicit",
        confidence=0.90,
        evidence=[
            EvidenceItem(
                url="https://northstarhvac.example/fleet?utm_source=ad#top",
                shows="50 trucks",
            )
        ],
    )
    assert validate_envelope(bad_url)[0] == EXIT_INVARIANT_ERROR

    # Search-snippet-only cap <= 0.65.
    over_snippet = Envelope.resolved(
        task="linkedin_match",
        subject_id="c-1",
        value={"url": "https://www.linkedin.com/in/elena-vance"},
        method="corroborated",
        confidence=0.70,
        evidence=[
            EvidenceItem(
                url="https://www.linkedin.com/in/elena-vance",
                shows="Elena Vance at Northstar",
                source_tier="search_snippet",
                is_snippet=True,
            )
        ],
    )
    assert validate_envelope(over_snippet)[0] == EXIT_INVARIANT_ERROR

    # Historical-archive-only cap <= 0.59.
    over_archive = Envelope.resolved(
        task="sizing",
        subject_id="acc-1",
        value=50,
        method="explicit",
        confidence=0.62,
        evidence=[
            EvidenceItem(
                url="https://web.archive.org/web/2021/https://northstarhvac.example/",
                shows="50 trucks",
                source_tier="historical_archive",
            )
        ],
    )
    assert validate_envelope(over_archive)[0] == EXIT_INVARIANT_ERROR

    # provider_failure requires non-empty provider_errors.
    bad_pf = Envelope.provider_failure(task="fetch", subject_id="acc-1", errors=[])
    assert validate_envelope(bad_pf)[0] == EXIT_INVARIANT_ERROR

    # not_found with value or non-zero confidence rejected.
    bad_nf = Envelope.not_found(task="fetch", subject_id="acc-1").to_dict()
    bad_nf["confidence"] = 0.2
    bad_nf["confidence_band"] = "low"
    assert validate_envelope_dict(bad_nf)[0] == EXIT_INVARIANT_ERROR


# ------------------------------------------------------------------ Website Binder


def test_website_binder_local_phone_first_and_directory_bridge() -> None:
    contract = ICPContract(campaign="industrial-hvac")
    spine = IdentifierSpine(":memory:")
    seed = AccountSeed(
        subject_id="acc-northstar",
        name="Northstar Industrial HVAC LLC",
        phone="(512) 555-0148",
        city="Austin",
        region="TX",
    )

    dir_site = CandidateSite(
        url="https://www.yelp.com/biz/northstar-industrial-hvac",
        page_text="Northstar Industrial HVAC Austin TX (512) 555-0148",
        json_ld=[
            {
                "@type": "LocalBusiness",
                "name": "Northstar Industrial HVAC",
                "url": "https://northstarhvac.example/?utm_source=yelp",
            }
        ],
        source_tier="third_party_directory",
    )
    name_only_site = CandidateSite(
        url="https://northstar-mechanical.example/",
        page_text="Northstar Mechanical serves Austin TX commercial clients.",
    )
    local_phone_site = CandidateSite(
        url="https://northstarhvac.example/contact",
        page_text="Northstar Industrial HVAC. Call our Austin office at 512-555-0148.",
    )

    assert is_directory_host("https://www.yelp.com/biz/foo") is True
    assert is_directory_host("northstarhvac.example") is False
    assert (
        extract_json_ld_website(dir_site.json_ld)
        == "https://northstarhvac.example/"
    )

    env = bind_website(seed, [dir_site, name_only_site, local_phone_site], contract, spine=spine)
    assert validate_envelope(env)[0] == EXIT_OK
    assert env.status == "resolved"
    assert env.value == "northstarhvac.example"
    assert env.provenance["phone_matched"] is True
    assert "https://northstarhvac.example/" in env.provenance["json_ld_bridges"]
    assert any(r.reason == "directory_domain_only" for r in env.refusals)
    assert spine.get_refusal("acc-northstar", "yelp.com") is not None


def test_website_binder_toll_free_generic_collision_and_refusal_block() -> None:
    contract = ICPContract(campaign="generic-check")
    spine = IdentifierSpine(":memory:")

    # Toll-free phone is refused and skipped; generic name cannot bind without hard pair.
    generic_seed = AccountSeed(
        subject_id="acc-generic",
        name="Premier Industrial Services LLC",
        phone="800-555-0199",
        city="Columbus",
        region="OH",
    )
    weak_site = CandidateSite(
        url="https://premierindustrialservices.example/",
        page_text="Premier Industrial Services in Columbus OH. Call 800-555-0199.",
    )
    env = bind_website(generic_seed, [weak_site], contract, spine=spine)
    assert validate_envelope(env)[0] == EXIT_OK
    assert env.status == "held"
    reasons = {r.reason for r in env.refusals}
    assert "toll_free_switchboard" in reasons
    assert "generic_brand_collision" in reasons
    assert spine.get_refusal("acc-generic", "+18005550199") is not None

    # Pre-recorded refusal receipt in spine blocks re-binding even on matching page.
    spine.record_refusal(
        RefusalReceipt(
            subject_id="acc-blocked",
            candidate_value="wrongnorthstar.example",
            reason="same_name_different_firm",
        )
    )
    blocked_seed = AccountSeed(
        subject_id="acc-blocked",
        name="Northstar Industrial HVAC",
        phone="512-555-0148",
    )
    blocked_site = CandidateSite(
        url="https://wrongnorthstar.example/",
        page_text="Northstar Industrial HVAC 512-555-0148",
    )
    env_blocked = bind_website(blocked_seed, [blocked_site], contract, spine=spine)
    assert env_blocked.status == "held"
    assert any(r.reason == "same_name_different_firm" for r in env_blocked.refusals)

    # Authoritative filing binds with >=1 authoritative edge.
    filing_seed = AccountSeed(
        subject_id="acc-filing",
        name="Harborview Logistics",
        registry_id="DOT-448912",
    )
    filing_site = CandidateSite(
        url="https://registry.example/carriers/448912",
        page_text="Carrier Harborview Logistics, Filing ID DOT-448912.",
        source_tier="authoritative_filing",
    )
    env_auth = bind_website(filing_seed, [filing_site], contract, spine=spine)
    assert validate_envelope(env_auth)[0] == EXIT_OK
    assert env_auth.status == "resolved"
    assert env_auth.method == "explicit"


# ------------------------------------------------------------------ Person Guard


def test_person_guard_plausibility_testimonials_demo_and_extraction() -> None:
    assert is_plausible_person_name("Elena Vance")[0] is True
    assert is_plausible_person_name("Chase Campbell")[0] is True
    assert is_plausible_person_name("Chase Bank")[0] is False
    assert is_plausible_person_name("Chief Executive Officer")[0] is False
    assert is_plausible_person_name("Schedule Free")[0] is False
    assert is_plausible_person_name("Srinivas Subramanian", structured_pipe=False)[0] is False
    assert is_plausible_person_name("Srinivas Subramanian", structured_pipe=True)[0] is True

    assert is_praise_or_testimonial_context(
        '"Northstar saved us during the freeze! Best decision we made." - Carlos Vega, CEO'
    )
    assert not is_praise_or_testimonial_context("Elena Vance founded Northstar in 2012.")

    assert is_demo_roster_page("https://northstarhvac.example/demo/team", "Team page") is True
    assert is_demo_roster_page("https://northstarhvac.example/team", "Lorem ipsum dolor") is True
    assert is_demo_roster_page("https://northstarhvac.example/team", "Elena Vance | CEO") is False

    page = _make_page(
        "https://northstarhvac.example/team",
        """
        # Leadership Team

        ### Elena Vance
        Chief Executive Officer

        Srinivas Subramanian | VP Operations
        Marcus Ortiz - General Manager
        Hannah Brooks | Receptionist

        ## Client Testimonials
        > "Northstar saved our plant in the storm. Highly recommend!" - Carlos Vega, President
        """,
    )
    titles = ("Chief Executive Officer", "VP Operations", "General Manager", "President")
    people, refusals = extract_people_from_page(page, titles)
    names = {p.full_name for p in people}
    assert names == {"Elena Vance", "Srinivas Subramanian", "Marcus Ortiz"}
    assert "Carlos Vega" not in names
    assert "Hannah Brooks" not in names
    assert any(
        r.reason == "praise_quote_not_employment" and r.candidate_value == "Carlos Vega"
        for r in refusals
    )

    front_desk_page = _make_page(
        "https://harborviewlogistics.example/contact",
        "Hannah Brooks | Receptionist\nClaire Bennett | Front Desk Coordinator",
    )
    fd_people, fd_refusals = extract_people_from_page(front_desk_page, titles)
    assert fd_people == []
    assert any(r.reason == "front_desk_only" for r in fd_refusals)


# ------------------------------------------------------------------ Unit / Sizing Guards


def test_unit_guards_rejects_false_positives_and_uses_undercount_floor() -> None:
    sizing = SizingMetricContract(
        field="active_trucks",
        role="filter",
        min_value=20,
        max_plausible=5000,
        nouns=("trucks", "vehicles", "units"),
    )
    noisy_page = _make_page(
        "https://harborviewlogistics.example/fleet",
        """
        Established in 1998 units served across Texas 78701 units.
        Call 512-555-0199 units dispatch desk.
        Property ID: 496 units. Unit #1234 trucks.
        Maintenance deposit $250 trucks. Rated 5/5 stars trucks from 310 reviews trucks.
        Total capacity 99999 units nationwide.
        Our regional depot runs 45 trucks daily, with 120+ trucks across partner terminals.
        """,
    )
    env = extract_sizing_metric(noisy_page, sizing)
    assert validate_envelope(env)[0] == EXIT_OK
    assert env.status == "resolved"
    assert env.value == 45
    assert env.provenance["candidate_values"] == [45, 120]

    only_noise_page = _make_page(
        "https://harborviewlogistics.example/about",
        "Founded 2024 units in Austin TX 78701 units. Breakage fee $350 units. ID 420 units.",
    )
    env_none = extract_sizing_metric(only_noise_page, sizing)
    assert validate_envelope(env_none)[0] == EXIT_OK
    assert env_none.status == "not_found"


# ------------------------------------------------------------------ Email Patterns


def test_email_patterns_infer_render_and_source_policy() -> None:
    assert set(PATTERN_NAMES) == {
        "first.last",
        "flast",
        "first_last",
        "first",
        "firstl",
        "last.first",
        "f.last",
    }
    for pat in PATTERN_NAMES:
        addr = render_pattern("Elena", "Vance", "northstarhvac.example", pat)
        assert infer_pattern("Elena", "Vance", addr) == pat

    dir_samples = [
        CoworkerEmail(
            "Marcus",
            "Ortiz",
            "m.ortiz@northstarhvac.example",
            "https://rocketreach.co/northstar",
            source_tier="third_party_directory",
        ),
        CoworkerEmail(
            "Priya",
            "Patel",
            "p.patel@northstarhvac.example",
            "https://apollo.io/northstar",
            source_tier="third_party_directory",
        ),
    ]
    pat_fp, _, ref_fp = learn_domain_pattern(
        "northstarhvac.example", dir_samples, "first_party_only"
    )
    assert pat_fp is None
    assert any(r.reason == "directory_domain_only" for r in ref_fp)

    pat_dir, sup_dir, _ = learn_domain_pattern(
        "northstarhvac.example", dir_samples, "allow_pattern_directories"
    )
    assert pat_dir == "f.last"
    assert len(sup_dir) == 2


def test_recover_email_priority_probe_order_and_catch_all_policy() -> None:
    contract_strict = ICPContract(
        campaign="c1",
        contacts=ContactsContract(accept_catch_all=False),
    )
    contract_allow_ca = ICPContract(
        campaign="c2",
        contacts=ContactsContract(accept_catch_all=True),
    )
    emp = [
        EvidenceItem(
            url="https://northstarhvac.example/team",
            shows="Elena Vance, Chief Executive Officer",
        )
    ]
    coworkers = [
        CoworkerEmail("Marcus", "Ortiz", "marcus.ortiz@northstarhvac.example", "https://northstarhvac.example/team"),
        CoworkerEmail("Priya", "Patel", "priya.patel@northstarhvac.example", "https://northstarhvac.example/team"),
    ]

    # 1. published_exact short-circuits without touching verify_port.
    stub_pub = _StubVerifyPort({})
    env_pub = recover_email(
        subject_id="c-elena",
        first_name="Elena",
        last_name="Vance",
        domain="northstarhvac.example",
        published_emails=[
            EvidenceItem(
                url="https://northstarhvac.example/contact",
                shows="Contact Elena Vance at elena.vance@northstarhvac.example",
            )
        ],
        coworker_samples=coworkers,
        employment_evidence=emp,
        verify_port=stub_pub,
        contract=contract_strict,
    )
    assert validate_envelope(env_pub)[0] == EXIT_OK
    assert env_pub.status == "resolved"
    assert env_pub.value["label"] == "published_exact"
    assert stub_pub.calls == []

    # 2. null_mx -> not_found without calling verify_email.
    stub_null = _StubVerifyPort(
        {"northstarhvac.example": MailTopology(domain="northstarhvac.example", null_mx=True)}
    )
    env_null = recover_email(
        subject_id="c-elena",
        first_name="Elena",
        last_name="Vance",
        domain="northstarhvac.example",
        published_emails=[],
        coworker_samples=coworkers,
        employment_evidence=emp,
        verify_port=stub_null,
        contract=contract_strict,
    )
    assert validate_envelope(env_null)[0] == EXIT_OK
    assert env_null.status == "not_found"
    assert stub_null.calls == [("probe_domain", "northstarhvac.example")]

    # 3. catch_all=True -> held when accept_catch_all=False; pattern_verified when True.
    stub_ca = _StubVerifyPort(
        {"northstarhvac.example": MailTopology(domain="northstarhvac.example", catch_all=True)}
    )
    env_ca_held = recover_email(
        subject_id="c-elena",
        first_name="Elena",
        last_name="Vance",
        domain="northstarhvac.example",
        published_emails=[],
        coworker_samples=coworkers,
        employment_evidence=emp,
        verify_port=stub_ca,
        contract=contract_strict,
    )
    assert validate_envelope(env_ca_held)[0] == EXIT_OK
    assert env_ca_held.status == "held"
    assert any(r.reason == "catch_all_domain" for r in env_ca_held.refusals)
    assert all(call[0] == "probe_domain" for call in stub_ca.calls)

    env_ca_ok = recover_email(
        subject_id="c-elena",
        first_name="Elena",
        last_name="Vance",
        domain="northstarhvac.example",
        published_emails=[],
        coworker_samples=coworkers,
        employment_evidence=emp,
        verify_port=stub_ca,
        contract=contract_allow_ca,
    )
    assert validate_envelope(env_ca_ok)[0] == EXIT_OK
    assert env_ca_ok.status == "resolved"
    assert env_ca_ok.value["label"] == "pattern_verified"
    assert any(r.reason == "catch_all_domain" for r in env_ca_ok.refusals)

    # 4. Non-catch-all calls probe_domain BEFORE verify_email -> valid / invalid / provider_error.
    for status, expected_env_status, expected_label in (
        ("valid", "resolved", "verified"),
        ("invalid", "not_found", None),
        ("provider_error", "provider_failure", None),
    ):
        topo = MailTopology(domain="northstarhvac.example", catch_all=False)
        stub = _StubVerifyPort(
            {"northstarhvac.example": topo},
            {
                "elena.vance@northstarhvac.example": MailboxVerdict(
                    email="elena.vance@northstarhvac.example",
                    status=status,  # type: ignore[arg-type]
                    provider="stub",
                    detail="simulated failure" if status == "provider_error" else "",
                )
            },
        )
        env_v = recover_email(
            subject_id="c-elena",
            first_name="Elena",
            last_name="Vance",
            domain="northstarhvac.example",
            published_emails=[],
            coworker_samples=coworkers,
            employment_evidence=emp,
            verify_port=stub,
            contract=contract_strict,
        )
        assert validate_envelope(env_v)[0] == EXIT_OK
        assert env_v.status == expected_env_status
        assert stub.calls == [
            ("probe_domain", "northstarhvac.example"),
            ("verify_email", "elena.vance@northstarhvac.example"),
        ]
        if expected_label is not None:
            assert env_v.value["label"] == expected_label


# ------------------------------------------------------------------ LinkedIn & Anecdotes


def test_linkedin_matcher_verified_and_same_name_different_firm_refusal() -> None:
    hits = [
        SearchHit(
            url="https://www.linkedin.com/company/northstar-industrial-hvac",
            title="Northstar Industrial HVAC | LinkedIn",
            snippet="Company page",
            rank=1,
        ),
        SearchHit(
            url="https://www.linkedin.com/in/elena-vance-other/?trk=public",
            title="Elena Vance - Director at Bluebell Bakery",
            snippet="Leads commercial baking operations.",
            rank=2,
        ),
        SearchHit(
            url="https://www.linkedin.com/in/elena-vance-austin/?utm_source=web",
            title="Elena Vance - CEO at Northstar Industrial HVAC",
            snippet="Leading Northstar Industrial HVAC (northstarhvac.example) in Austin.",
            rank=3,
        ),
    ]
    env = match_linkedin_hits(
        subject_id="c-elena",
        full_name="Elena Vance",
        company="Northstar Industrial HVAC",
        domain="northstarhvac.example",
        hits=hits,
    )
    assert validate_envelope(env)[0] == EXIT_OK
    assert env.status == "resolved"
    assert env.confidence <= 0.65
    assert env.value["url"] == "https://www.linkedin.com/in/elena-vance-austin"
    assert env.value["tier"] == "verified"
    assert any(r.reason == "same_name_different_firm" for r in env.refusals)


def test_anecdote_guard_zero_forced_fill_and_judge_gate() -> None:
    contract = ICPContract(
        campaign="anec-test",
        thresholds=ThresholdsContract(anecdote_safety=0.85),
    )
    safe_claim = "Elena Vance opened Northstar's second cold-chain depot in San Antonio in 2025."
    unsafe_claim = "Elena Vance spoke at a private family event last summer."
    judge = _StubJudgePort({safe_claim: 0.93, unsafe_claim: 0.40})

    candidates = [
        AnecdoteCandidate("professional", "Missing URL claim with enough text.", ""),
        AnecdoteCandidate(
            "professional",
            "Elena Vance is passionate about customer-first operations.",
            "https://northstarhvac.example/about",
        ),
        AnecdoteCandidate(
            "professional",
            "Snippet-only mention of expansion across Texas.",
            "https://news.example/snippet",
            source_tier="search_snippet",
        ),
        AnecdoteCandidate(
            "personal",
            "Archived 2014 club roster mention for Elena Vance.",
            "https://web.archive.org/web/2014/https://club.example/roster",
            source_tier="historical_archive",
        ),
        AnecdoteCandidate(
            "personal",
            unsafe_claim,
            "https://blog.example/post",
            source_tier="first_party_page",
        ),
        AnecdoteCandidate(
            "professional",
            safe_claim,
            "https://northstarhvac.example/news/san-antonio?utm_source=feed",
            source_tier="first_party_page",
        ),
    ]
    env = filter_anecdotes(
        subject_id="c-elena",
        candidates=candidates,
        contract=contract,
        judge_port=judge,
    )
    assert validate_envelope(env)[0] == EXIT_OK
    assert env.status == "resolved"
    assert len(env.value) == 1
    assert env.value[0]["claim"] == safe_claim
    assert env.value[0]["source_url"] == "https://northstarhvac.example/news/san-antonio"

    # Zero survivors must return held (strict zero forced-fill).
    env_held = filter_anecdotes(
        subject_id="c-elena",
        candidates=candidates[:-1],
        contract=contract,
        judge_port=judge,
    )
    assert validate_envelope(env_held)[0] == EXIT_OK
    assert env_held.status == "held"
    assert env_held.value is None


# ------------------------------------------------------------------ Maps Batch Runner


def test_maps_batch_stop_rules_and_exit_codes() -> None:
    # 1. Clean completion.
    report_ok = run_maps_batches(
        ["hvac austin", "hvac dallas", "hvac houston"],
        lambda q: BatchTelemetry(batch_id=q, query=q, rows_found=15, duration_seconds=2.0),
    )
    assert report_ok.exit_code == MAPS_EXIT_OK
    assert report_ok.batches_completed == 3
    assert report_ok.total_rows == 45

    # 2. Consecutive zero results stop.
    report_zero = run_maps_batches(
        ["q1", "q2", "q3", "q4"],
        lambda q: BatchTelemetry(batch_id=q, query=q, rows_found=0, duration_seconds=1.5),
        config=MapsBatchConfig(max_consecutive_zero=3),
    )
    assert report_zero.exit_code == EXIT_STOPPED_ZERO_RESULTS
    assert report_zero.batches_completed == 3

    # 3. Slowdown detection after baseline established.
    durations = iter([1.0, 1.0, 4.2, 1.0])
    report_slow = run_maps_batches(
        ["q1", "q2", "q3", "q4"],
        lambda q: BatchTelemetry(
            batch_id=q, query=q, rows_found=10, duration_seconds=next(durations)
        ),
        config=MapsBatchConfig(slowdown_factor=3.0, min_baseline_batches=2),
    )
    assert report_slow.exit_code == EXIT_STOPPED_SLOWDOWN
    assert report_slow.batches_completed == 3

    # 4. Failed jobs stop.
    report_fail = run_maps_batches(
        ["q1", "q2", "q3"],
        lambda q: BatchTelemetry(
            batch_id=q, query=q, rows_found=0, duration_seconds=0.5, failed=True, error="boom"
        ),
        config=MapsBatchConfig(max_failed_jobs=2),
    )
    assert report_fail.exit_code == EXIT_STOPPED_FAILED_JOBS
    assert report_fail.batches_completed == 2

    # 5. Config validation error.
    report_cfg = run_maps_batches(
        ["q1"],
        lambda q: BatchTelemetry(batch_id=q, query=q, rows_found=1, duration_seconds=1.0),
        config=MapsBatchConfig(slowdown_factor=0.5),
    )
    assert report_cfg.exit_code == EXIT_CONFIG_ERROR

    # 6. KeyboardInterrupt returns EXIT_INTERRUPTED with partial telemetry.
    def _interrupt_on_second(q: str) -> BatchTelemetry:
        if q == "q2":
            raise KeyboardInterrupt
        return BatchTelemetry(batch_id=q, query=q, rows_found=12, duration_seconds=1.2)

    report_int = run_maps_batches(["q1", "q2", "q3"], _interrupt_on_second)
    assert report_int.exit_code == EXIT_INTERRUPTED
    assert report_int.batches_completed == 1
    assert report_int.total_rows == 12


# ------------------------------------------------------------------ Dialect & Meters Sanity


def test_dialect_and_meter_ledger_core_invariants() -> None:
    class _StubSearch:
        provider_name = "stub-bow"
        dialect_hint = "auto"

        def search(self, query: str, max_results: int = 10) -> SearchOutcome:
            return SearchOutcome(
                query=query,
                status="ok",
                hits=[SearchHit(url="https://unrelated.example/info", title="x", snippet="y")],
            )

    dialect = DialectProber().detect(_StubSearch())  # type: ignore[arg-type]
    assert dialect == "dialect_b"
    q = compile_query(
        QueryIntent(
            kind="person_profile",
            person_name="Elena Vance",
            domain="northstarhvac.example",
        ),
        dialect,
    )
    assert "site:" not in q and '"' not in q
    ladder = compile_ladder(
        QueryIntent(kind="website_phone", company="Northstar", phone="512-555-0148", city="Austin"),
        "dialect_a",
    )
    assert len(ladder) >= 2

    ledger = MeterLedger(limits=MetersContract(max_fetches=1))
    ledger.charge(fetches=1)
    with pytest.raises(MeterBreachError):
        ledger.charge(fetches=1)

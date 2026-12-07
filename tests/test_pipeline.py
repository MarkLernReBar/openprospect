"""Offline end-to-end tests for openprospect.pipeline (Stages 1-6) with fake ports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from openprospect.contracts import (
    CapsLedger,
    ContactsContract,
    ICPContract,
    MeterLedger,
    MetersContract,
    SizingMetricContract,
    ThresholdsContract,
    canonicalize_url,
    sha256_text,
)
from openprospect.dialect import SearchDialect
from openprospect.guards import EXIT_OK, validate_envelope_dict
from openprospect.pipeline import CampaignBundle, render_value_first_report, run_tam_campaign
from openprospect.ports import (
    MailboxVerdict,
    MailTopology,
    PhoneVerdict,
    QuestionSpec,
    RenderMode,
    RetainedPage,
    SearchHit,
    SearchOutcome,
    Verdict,
    WriteReport,
)
from openprospect.spine import IdentifierSpine


class FakeSearchPort:
    def __init__(
        self,
        responses: dict[str, SearchOutcome],
        *,
        provider_name: str = "fake-search",
        dialect_hint: SearchDialect | Literal["auto"] = "dialect_a",
    ) -> None:
        self.provider_name = provider_name
        self.dialect_hint = dialect_hint
        self._responses = responses
        self.queries: list[str] = []

    def search(self, query: str, max_results: int = 10) -> SearchOutcome:
        self.queries.append(query)
        low = query.lower()
        for needle, outcome in self._responses.items():
            if needle.lower() in low:
                return SearchOutcome(
                    query=query,
                    status=outcome.status,
                    hits=outcome.hits[:max_results],
                    provider=self.provider_name,
                    error=outcome.error,
                )
        return SearchOutcome(
            query=query,
            status="empty_verified",
            hits=[],
            provider=self.provider_name,
        )


class FakeFetchPort:
    provider_name = "fake-fetch"

    def __init__(
        self,
        pages: dict[str, RetainedPage],
        sitemaps: dict[str, list[str]] | None = None,
    ) -> None:
        self._pages = {canonicalize_url(url): page for url, page in pages.items()}
        self._sitemaps = {canonicalize_url(k): v for k, v in (sitemaps or {}).items()}
        self.fetch_calls: list[str] = []

    def map_site(self, url: str, filter_regex: str | None = None) -> list[str]:
        canon = canonicalize_url(url)
        return list(self._sitemaps.get(canon, []))

    def fetch(self, url: str, mode: RenderMode = "http") -> RetainedPage:
        canon = canonicalize_url(url)
        self.fetch_calls.append(canon)
        if canon in self._pages:
            return self._pages[canon]
        return RetainedPage(
            requested_url=canon,
            final_url=canon,
            status_code=404,
            transport_status="http_error",
            sha256="",
            markdown="",
            error="404 not found",
        )


class MemoryPageBank:
    def __init__(self) -> None:
        self._store: dict[tuple[str, RenderMode], RetainedPage] = {}
        self.flushed = 0

    def get(self, canonical_url: str, render_mode: RenderMode = "http") -> RetainedPage | None:
        return self._store.get((canonical_url, render_mode))

    def put(self, page: RetainedPage) -> None:
        canon = canonicalize_url(page.requested_url)
        self._store[(canon, page.render_mode)] = page

    def count(self) -> int:
        return len(self._store)

    def flush(self) -> None:
        self.flushed += 1


class FakeJudgePort:
    provider_name = "fake-judge"
    model_name = "fake-v1"

    def __init__(self, *, bm_scores: dict[str, float] | None = None) -> None:
        self._bm_scores = bm_scores or {}

    def judge_batch(
        self,
        items: list[dict[str, Any]],
        questions: dict[str, QuestionSpec],
    ) -> list[Verdict]:
        out: list[Verdict] = []
        for item in items:
            item_id = str(item["id"])
            for q_name, spec in questions.items():
                if q_name == "business_model_fit":
                    score = self._bm_scores.get(item_id, 0.92)
                else:
                    claim = str(item.get("claim", "")).lower()
                    has_signal = "opened" in claim or "award" in claim or "board" in claim
                    score = 0.91 if has_signal else 0.35
                out.append(
                    Verdict(
                        item_id=item_id,
                        question=q_name,
                        kind=spec.kind,
                        probability=score,
                        confidence=score,
                        provider=self.provider_name,
                        model=self.model_name,
                    )
                )
        return out


class FakeVerifyPort:
    def __init__(
        self,
        topologies: dict[str, MailTopology],
        verdicts: dict[str, MailboxVerdict],
    ) -> None:
        self._topologies = topologies
        self._verdicts = verdicts
        self.probe_calls: list[str] = []
        self.verify_calls: list[str] = []

    def probe_domain(self, domain: str) -> MailTopology:
        self.probe_calls.append(domain)
        return self._topologies.get(domain, MailTopology(domain=domain, mx_hosts=["mx.example"]))

    def verify_email(self, email: str) -> MailboxVerdict:
        self.verify_calls.append(email)
        return self._verdicts.get(
            email,
            MailboxVerdict(email=email, status="invalid", provider="fake-verify"),
        )

    def verify_phone(self, e164: str, full_name: str | None = None) -> PhoneVerdict:
        return PhoneVerdict(phone_e164=e164, line_type="landline", provider="fake-verify")


class MemorySinkPort:
    def __init__(self) -> None:
        self._tables: dict[str, dict[str, dict[str, Any]]] = {}

    def upsert_rows(
        self,
        table: str,
        rows: list[dict[str, Any]],
        key_field: str,
    ) -> WriteReport:
        bucket = self._tables.setdefault(table, {})
        inserted = 0
        updated = 0
        for row in rows:
            key = str(row[key_field])
            if key in bucket:
                merged = dict(bucket[key])
                for k, v in row.items():
                    if v not in ("", None, []):
                        merged[k] = v
                bucket[key] = merged
                updated += 1
            else:
                bucket[key] = dict(row)
                inserted += 1
        return WriteReport(
            destination=f"memory://{table}",
            inserted=inserted,
            updated=updated,
            deleted=0,
            readback_count=len(bucket),
        )

    def read_rows(self, table: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self._tables.get(table, {}).values()]


def _page(
    url: str,
    markdown: str,
    *,
    json_ld: list[dict[str, Any]] | None = None,
    source_tier: str = "first_party_page",
) -> RetainedPage:
    canon = canonicalize_url(url)
    return RetainedPage(
        requested_url=canon,
        final_url=canon,
        status_code=200,
        transport_status="ok",
        sha256=sha256_text(markdown),
        markdown=markdown,
        json_ld=list(json_ld or []),
        source_tier=source_tier,  # type: ignore[arg-type]
    )


def _build_fixture_bundle(
    *,
    meters: MetersContract | None = None,
    page_bank: MemoryPageBank | None = None,
    sink: MemorySinkPort | None = None,
    search_override: FakeSearchPort | None = None,
) -> tuple[CampaignBundle, FakeFetchPort, FakeVerifyPort]:
    pages = {
        "https://northstarhvac.example/": _page(
            "https://northstarhvac.example/",
            """
            # Northstar Industrial HVAC
            Serving commercial plants from Austin, TX. Call (512) 555-0148.
            We operate 48 service trucks across Central Texas.
            """,
        ),
        "https://northstarhvac.example/team": _page(
            "https://northstarhvac.example/team",
            """
            # Leadership
            ### Elena Vance
            Chief Executive Officer
            Elena Vance opened Northstar's San Antonio cold-chain depot in 2025.

            Marcus Ortiz | VP Operations | marcus.ortiz@northstarhvac.example
            Priya Patel | Director of Finance | priya.patel@northstarhvac.example

            ## Client Testimonials
            > "Northstar saved us during the freeze! Highly recommend!" - Carlos Vega, President
            """,
        ),
        "https://www.yelp.com/biz/meridian-cold-storage": _page(
            "https://www.yelp.com/biz/meridian-cold-storage",
            "Meridian Cold Storage in Tacoma WA (253) 555-0174.",
            json_ld=[
                {
                    "@type": "LocalBusiness",
                    "name": "Meridian Cold Storage",
                    "website": "https://meridiancold.example/",
                }
            ],
            source_tier="third_party_directory",
        ),
        "https://meridiancold.example/": _page(
            "https://meridiancold.example/",
            """
            # Meridian Cold Storage
            Refrigerated distribution in Tacoma, WA. Phone: 253-555-0174.
            Fleet size: 32 refrigerated trucks.
            ### David Morales
            President
            Reach David Morales directly at david.morales@meridiancold.example.
            """,
        ),
        "https://harborviewlogistics.example/": _page(
            "https://harborviewlogistics.example/",
            """
            # Harborview Logistics
            Local drayage in Savannah, GA. Phone 912-555-0133.
            Our fleet has 8 trucks.
            """,
        ),
    }
    sitemaps = {
        "https://northstarhvac.example/": [
            "https://northstarhvac.example/",
            "https://northstarhvac.example/team",
        ],
        "https://meridiancold.example/": [
            "https://meridiancold.example/",
        ],
    }

    search = search_override or FakeSearchPort(
        responses={
            "512-555-0148": SearchOutcome(
                query="512-555-0148",
                status="ok",
                hits=[
                    SearchHit(
                        url="https://northstarhvac.example/",
                        title="Northstar Industrial HVAC",
                        snippet="Commercial HVAC in Austin TX",
                        rank=1,
                    )
                ],
            ),
            "253-555-0174": SearchOutcome(
                query="253-555-0174",
                status="ok",
                hits=[
                    SearchHit(
                        url="https://www.yelp.com/biz/meridian-cold-storage",
                        title="Meridian Cold Storage - Yelp",
                        snippet="Directory listing",
                        rank=1,
                    )
                ],
            ),
            "912-555-0133": SearchOutcome(
                query="912-555-0133",
                status="ok",
                hits=[
                    SearchHit(
                        url="https://harborviewlogistics.example/",
                        title="Harborview Logistics",
                        snippet="Drayage in Savannah GA",
                        rank=1,
                    )
                ],
            ),
            "elena vance": SearchOutcome(
                query="elena vance",
                status="ok",
                hits=[
                    SearchHit(
                        url="https://www.linkedin.com/in/elena-vance-hvac?trk=abc",
                        title="Elena Vance - Chief Executive Officer - Northstar Industrial HVAC",
                        snippet="Leading Northstar Industrial HVAC (northstarhvac.example)",
                        rank=1,
                    )
                ],
            ),
            "david morales": SearchOutcome(
                query="david morales",
                status="ok",
                hits=[
                    SearchHit(
                        url="https://www.linkedin.com/in/david-morales-other",
                        title="David Morales - Owner at Sunrise Bakery",
                        snippet="Artisan bakery in Oregon",
                        rank=1,
                    )
                ],
            ),
        }
    )

    fetch = FakeFetchPort(pages, sitemaps=sitemaps)
    verify = FakeVerifyPort(
        topologies={
            "northstarhvac.example": MailTopology(
                domain="northstarhvac.example",
                mx_hosts=["mx.northstarhvac.example"],
                catch_all=False,
            ),
            "meridiancold.example": MailTopology(
                domain="meridiancold.example", mx_hosts=["mx.meridiancold.example"], catch_all=False
            ),
        },
        verdicts={
            "elena.vance@northstarhvac.example": MailboxVerdict(
                email="elena.vance@northstarhvac.example",
                status="valid",
                provider="fake-verify",
            )
        },
    )
    contract = ICPContract(
        campaign="industrial-fleet-q4",
        business_model_qualify="Commercial industrial operator running its own service fleet",
        sizing_metric=SizingMetricContract(
            field="active_trucks",
            role="filter",
            min_value=20,
            max_plausible=2000,
            nouns=("trucks", "vehicles"),
        ),
        thresholds=ThresholdsContract(anecdote_safety=0.85, same_entity=0.80),
        contacts=ContactsContract(
            decision_maker_titles=("Chief Executive Officer", "VP Operations", "President"),
            accept_catch_all=False,
        ),
        meters=meters or MetersContract(),
    )
    bundle = CampaignBundle(
        contract=contract,
        search=search,
        fetch=fetch,
        page_bank=page_bank or MemoryPageBank(),
        judge=FakeJudgePort(),
        verify=verify,
        sink=sink or MemorySinkPort(),
        spine=IdentifierSpine(":memory:"),
        meters=MeterLedger(limits=contract.meters),
        caps=CapsLedger(),
    )
    return bundle, fetch, verify


def test_run_tam_campaign_end_to_end_bank_once_and_live_readback(tmp_path: Path) -> None:
    seeds = [
        {
            "subject_id": "acc-northstar",
            "name": "Northstar Industrial HVAC",
            "phone": "(512) 555-0148",
            "city": "Austin",
            "region": "TX",
        },
        {
            "subject_id": "acc-meridian",
            "name": "Meridian Cold Storage",
            "phone": "253-555-0174",
            "city": "Tacoma",
            "region": "WA",
        },
        {
            "subject_id": "acc-harborview",
            "name": "Harborview Logistics",
            "phone": "912-555-0133",
            "city": "Savannah",
            "region": "GA",
        },
    ]

    bundle, fetch, verify = _build_fixture_bundle()
    result = run_tam_campaign(seeds, bundle, state_dir=tmp_path)

    assert result.campaign == "industrial-fleet-q4"
    assert result.dialect == "dialect_a"
    assert len(result.stages) == 6
    assert result.write_report.deleted == 0
    assert result.write_report.readback_count == len(result.accounts) + len(result.contacts)

    by_acct = {row["subject_id"]: row for row in result.accounts}
    assert by_acct["acc-northstar"]["domain"] == "northstarhvac.example"
    assert by_acct["acc-northstar"]["sizing_value"] == 48
    assert by_acct["acc-northstar"]["icp_qualified"] is True

    # Meridian bound via Yelp JSON-LD bridge -> meridiancold.example!
    assert by_acct["acc-meridian"]["domain"] == "meridiancold.example"
    assert by_acct["acc-meridian"]["sizing_value"] == 32
    assert by_acct["acc-meridian"]["icp_qualified"] is True

    # Harborview had only 8 trucks (< min_value=20), so excluded in Stage 2!
    assert by_acct["acc-harborview"]["domain"] == "harborviewlogistics.example"
    assert by_acct["acc-harborview"]["sizing_value"] == 8
    assert by_acct["acc-harborview"]["icp_qualified"] is False

    by_contact = {row["full_name"]: row for row in result.contacts}
    # Carlos Vega testimonial excluded!
    assert "Carlos Vega" not in by_contact
    assert "Elena Vance" in by_contact
    assert by_contact["Elena Vance"]["email"] == "elena.vance@northstarhvac.example"
    assert by_contact["Elena Vance"]["email_label"] == "verified"
    assert by_contact["Elena Vance"]["linkedin_url"] == "https://www.linkedin.com/in/elena-vance-hvac"
    assert by_contact["Elena Vance"]["anecdote_count"] == 1

    # David Morales had published_exact (zero verify_email call) and rejected wrong-firm LinkedIn.
    assert "David Morales" in by_contact
    assert by_contact["David Morales"]["email"] == "david.morales@meridiancold.example"
    assert by_contact["David Morales"]["email_label"] == "published_exact"
    assert by_contact["David Morales"]["linkedin_url"] == ""
    assert by_contact["David Morales"]["anecdote_count"] == 0

    # Bank-once check: no URL fetched twice!
    assert len(fetch.fetch_calls) == len(set(fetch.fetch_calls))
    assert bundle.meters.fetches == len(fetch.fetch_calls)
    # Only Elena Vance spent a verify_email credit (Marcus/David were published_exact).
    assert verify.verify_calls == ["elena.vance@northstarhvac.example"]
    assert bundle.meters.verify_credits == 1

    # Every emitted JSONL envelope passes strict envelope_validator!
    jsonl_files = sorted(tmp_path.glob("stage_*.jsonl"))
    assert len(jsonl_files) == 6
    for jf in jsonl_files:
        for line in jf.read_text(encoding="utf-8").splitlines():
            code, errs = validate_envelope_dict(json.loads(line))
            assert code == EXIT_OK, f"{jf.name} failed validation: {errs}"

    # Executive report reflects live sink readback.
    assert "Live rows verified in sink: 3" in result.executive_report_md
    assert "ICP-qualified accounts: 2" in result.executive_report_md
    assert "stage_1_website_binding" in result.executive_report_md

    # Rerun with the SAME PageBank and Sink: 0 new fetches charged and merge-only updates.
    rerun_bundle, rerun_fetch, _ = _build_fixture_bundle(
        page_bank=bundle.page_bank,  # type: ignore[arg-type]
        sink=bundle.sink,  # type: ignore[arg-type]
    )
    rerun_result = run_tam_campaign(seeds, rerun_bundle)
    assert rerun_fetch.fetch_calls == []
    assert rerun_bundle.meters.fetches == 0
    assert rerun_result.write_report.deleted == 0
    assert len(rerun_result.accounts) == 3


def test_run_tam_campaign_handles_meter_breach_gracefully() -> None:
    seeds = [
        {
            "subject_id": "acc-northstar",
            "name": "Northstar Industrial HVAC",
            "phone": "(512) 555-0148",
            "city": "Austin",
            "region": "TX",
        },
        {
            "subject_id": "acc-harborview",
            "name": "Harborview Logistics",
            "phone": "912-555-0133",
            "city": "Savannah",
            "region": "GA",
        },
    ]
    tight_meters = MetersContract(max_fetches=1, max_judge_usd=0.0005, max_verify_credits=0)
    bundle, _, _ = _build_fixture_bundle(meters=tight_meters)

    result = run_tam_campaign(seeds, bundle)
    stage_by_name = {s.stage: s for s in result.stages}
    assert stage_by_name["stage_1_website_binding"].budget_exhausted == 1
    assert stage_by_name["stage_2_qualification_sizing"].budget_exhausted == 1
    assert any(cap["budget_exhausted"] > 0 for cap in result.caps)
    assert "Honest caps and gaps" in result.executive_report_md


def test_run_tam_campaign_surfaces_provider_failure_distinct_from_not_found() -> None:
    failing_search = FakeSearchPort(
        responses={
            "512-555-0148": SearchOutcome(
                query="512-555-0148",
                status="rate_limited",
                hits=[],
                error="HTTP 429 rate limit exceeded",
            ),
            "northstar": SearchOutcome(
                query="northstar",
                status="rate_limited",
                hits=[],
                error="HTTP 429 rate limit exceeded",
            ),
        }
    )
    bundle, _, _ = _build_fixture_bundle(search_override=failing_search)
    result = run_tam_campaign(
        [
            {
                "subject_id": "acc-northstar",
                "name": "Northstar Industrial HVAC",
                "phone": "(512) 555-0148",
                "city": "Austin",
                "region": "TX",
            }
        ],
        bundle,
    )
    stage1 = result.stages[0]
    assert stage1.provider_failure == 1
    assert stage1.not_found == 0
    assert result.accounts[0]["website_status"] == "provider_failure"


def test_render_value_first_report_formats_empty_caps() -> None:
    live = [
        {
            "subject_id": "a1",
            "domain": "northstarhvac.example",
            "icp_qualified": True,
            "verified_email_count": 2,
        }
    ]
    md = render_value_first_report(
        "clean-campaign",
        [],
        live,
        {"usage": {"fetches": 2}, "limits": {"max_fetches": 100}},
        [],
    )
    assert "Live rows verified in sink: 1" in md
    assert "Verified or pattern-verified emails: 2" in md
    assert "No stage caps or unresolved gaps triggered." in md

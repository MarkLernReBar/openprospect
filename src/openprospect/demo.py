"""Self-contained 100% offline cassette demonstration of openprospect end-to-end."""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any

from openprospect.adapters import (
    CassetteFetchAdapter,
    CassetteSearchAdapter,
    ChunkedDiskPageBank,
    CompositeVerifyAdapter,
    DeterministicJudgeAdapter,
    MockVerifyAdapter,
    SQLitePageBank,
    SQLiteSink,
    SQLiteVerdictCache,
)
from openprospect.contracts import (
    ContactsContract,
    EvidenceItem,
    ICPContract,
    RefusalReceipt,
    SizingMetricContract,
    sha256_text,
)
from openprospect.dialect import DialectProber, QueryIntent, compile_query
from openprospect.guards.anecdote_guard import AnecdoteCandidate, filter_anecdotes
from openprospect.guards.email_patterns import CoworkerEmail, recover_email
from openprospect.guards.envelope_validator import validate_envelope
from openprospect.guards.person_guard import extract_people_from_page, is_demo_roster_page
from openprospect.guards.stack_fingerprinter import fingerprint_stack
from openprospect.guards.unit_guards import extract_sizing_metric
from openprospect.guards.website_binder import AccountSeed, CandidateSite, bind_website
from openprospect.ports import RetainedPage, SearchHit
from openprospect.spine import IdentifierSpine


def _page(
    url: str,
    markdown: str,
    *,
    html_excerpt: str = "",
    links: list[str] | None = None,
    json_ld: list[dict[str, Any]] | None = None,
) -> RetainedPage:
    return RetainedPage(
        requested_url=url,
        final_url=url,
        status_code=200,
        transport_status="ok",
        sha256=sha256_text(markdown or html_excerpt),
        markdown=markdown,
        html_excerpt=html_excerpt,
        links=list(links or []),
        json_ld=list(json_ld or []),
    )


def _format_value_first_report(rows: list[dict[str, Any]], summary: dict[str, Any]) -> str:
    lines = [
        "=== Value-First Executive Report (Live Readback) ===",
        f"Campaign: {summary['campaign']}",
        f"Sink readback rows: {len(rows)} | Elapsed: {summary['elapsed_ms']} ms",
        "",
    ]
    for row in rows:
        lines.append(
            f"- {row['company']} ({row['domain']}) | Size: {row['sizing_metric']} "
            f"| DM: {row['decision_maker']} ({row['title']}) "
            f"| Email: {row['email']} [{row['email_label']}]"
        )
    lines.extend(
        [
            "",
            "Guard highlights:",
            f"  - PageBank cache hits saved network calls: {summary['page_bank_fetch_calls']} "
            "fetch call(s) across 2 reads",
            f"  - Toll-free switchboard rejected: {summary['toll_free_rejected']}",
            f"  - Directory JSON-LD bridge discovered: {summary['json_ld_bridge']}",
            f"  - Generic brand collision held: {summary['generic_brand_status']}",
            f"  - Sizing guard extracted: {summary['sizing_value']} vehicles "
            "(rejected year 2018 & ZIP 43215)",
            f"  - Testimonial quote refused: {summary['praise_refusal_reasons']}",
            f"  - Demo roster rejected: {summary['demo_roster_rejected']}",
            f"  - Email labels: verified={summary['verified_email_label']}, "
            f"catch_all={summary['catch_all_email_label']}",
            f"  - Forced-fill anecdote status: {summary['anecdote_forced_fill_status']}",
            f"  - Spine pass-2 refusal blocked: {summary['spine_pass2_blocked']}",
            (
                "  - Merge-only preserved email after blank upsert: "
                f"{summary['merge_preserved_email']}"
            ),
            (
                f"  - Stack fingerprinter detected: {summary['detected_stack_vendors']} "
                f"(prose-only blog status={summary['prose_only_stack_status']})"
            ),
        ]
    )
    return "\n".join(lines)


def run_demo(output_dir: Path | None = None, *, verbose: bool = True) -> dict[str, Any]:
    """Run all 10 openprospect guard and adapter demonstrations completely offline."""
    started = time.monotonic()
    temp_ctx = tempfile.TemporaryDirectory() if output_dir is None else None
    work_dir = Path(temp_ctx.name) if temp_ctx is not None else Path(output_dir)  # type: ignore[arg-type]
    work_dir.mkdir(parents=True, exist_ok=True)

    try:
        contract = ICPContract(
            campaign="regional-industrial-operators",
            entity_noun="operator",
            source_policy="first_party_only",
            sizing_metric=SizingMetricContract(
                field="active_vehicles",
                role="filter",
                min_value=15,
                max_plausible=2000,
                nouns=("vehicles", "trucks", "units"),
            ),
            contacts=ContactsContract(
                decision_maker_titles=(
                    "Owner",
                    "President",
                    "CEO",
                    "VP Operations",
                    "General Manager",
                ),
                accept_catch_all=False,
                require_same_page_name_and_title=True,
            ),
        )

        # 1. Dialect A vs Dialect B compilation and prober detection.
        intent = QueryIntent(
            kind="person_profile",
            person_name="Elena Vance",
            company="Northstar Industrial HVAC",
            domain="northstarhvac.example",
            title="VP Operations",
        )
        query_a = compile_query(intent, "dialect_a")
        query_b = compile_query(intent, "dialect_b")

        prober = DialectProber()
        cassette_a = CassetteSearchAdapter(
            responses={
                DialectProber.PROBE_QUERY: [
                    SearchHit(
                        url="https://www.iana.org/domains/reserved",
                        title="IANA-managed Reserved Domains",
                        snippet="Example domains reserved for documentation.",
                        rank=1,
                        host="www.iana.org",
                    )
                ]
            },
            provider_name="cassette-op",
        )
        cassette_b = CassetteSearchAdapter(
            responses={
                DialectProber.PROBE_QUERY: [
                    SearchHit(
                        url="https://unrelated.example/blog",
                        title="Random Post",
                        snippet="Did not obey site operator.",
                        rank=1,
                        host="unrelated.example",
                    )
                ]
            },
            provider_name="cassette-bow",
        )
        detected_a = prober.detect(cassette_a)
        detected_b = prober.detect(cassette_b)

        # 2. PageBank cache hit (SQLite + ChunkedDiskPageBank) so 2nd fetch costs 0 calls.
        team_md = (
            "# Northstar Industrial HVAC Leadership\n"
            "Serving Columbus, OH 43215 since 2018. Call 614-555-0142.\n"
            "We operate 42 vehicles across central Ohio (55 vehicles peak seasonal capacity).\n\n"
            "## Executive Team\n"
            "Elena Vance | VP Operations\n"
            "Marcus Chen | Operations Manager\n\n"
            "## Client Testimonials\n"
            '"Northstar saved our cold plant!" Highly recommend their crew. '
            "David Mercer, President\n"
        )
        team_html = (
            "<html><body>"
            '<iframe src="https://scheduler.servicetitan.com/northstar-oh"></iframe>'
            '<a href="https://billing.stripe.com/p/login/northstar">Pay Invoice</a>'
            '<a href="https://boards.greenhouse.io/northstarhvac">Careers</a>'
            "</body></html>"
        )
        team_url = "https://northstarhvac.example/team"
        sqlite_bank = SQLitePageBank(work_dir / "pages.sqlite")
        fetcher = CassetteFetchAdapter(
            pages={
                team_url: _page(
                    team_url,
                    team_md,
                    html_excerpt=team_html,
                    links=[
                        "https://billing.stripe.com/p/login/northstar",
                        "https://boards.greenhouse.io/northstarhvac",
                    ],
                )
            },
            page_bank=sqlite_bank,
        )
        first_fetch = fetcher.fetch(team_url)
        second_fetch = fetcher.fetch(team_url)
        assert fetcher.fetch_calls == 1
        assert first_fetch.from_cache is False
        assert second_fetch.from_cache is True

        chunk_bank = ChunkedDiskPageBank(work_dir / "page_chunks", chunk_flush_size=1)
        chunk_bank.put(first_fetch)
        reloaded_chunk_bank = ChunkedDiskPageBank(work_dir / "page_chunks", chunk_flush_size=1)
        assert reloaded_chunk_bank.get(team_url) is not None

        # 3. Website binding: local phone, toll-free refusal, Yelp JSON-LD bridge, generic held.
        spine = IdentifierSpine(work_dir / "spine.sqlite")

        northstar_seed = AccountSeed(
            subject_id="acct_northstar",
            name="Northstar Industrial HVAC",
            phone="(614) 555-0142",
            city="Columbus",
            region="OH",
        )
        northstar_bind = bind_website(
            northstar_seed,
            [
                CandidateSite(
                    url="https://northstarhvac.example/about",
                    page_text=team_md,
                ),
                CandidateSite(
                    url="https://wrongnorthstar.example/contact",
                    page_text="Unrelated residential contractor in Miami FL 33101.",
                ),
            ],
            contract,
            spine=spine,
        )
        assert validate_envelope(northstar_bind)[0] == 0

        toll_free_seed = AccountSeed(
            subject_id="acct_crestline",
            name="Crestline Fleet Services",
            phone="800-555-0199",
            city="Toledo",
            region="OH",
        )
        toll_free_bind = bind_website(
            toll_free_seed,
            [
                CandidateSite(
                    url="https://crestlinefleet.example/",
                    page_text="Crestline Fleet Services in Toledo, OH. Call 800-555-0199.",
                )
            ],
            contract,
            spine=spine,
        )
        toll_free_refused = any(
            r.reason == "toll_free_switchboard" for r in toll_free_bind.refusals
        )

        harborview_seed = AccountSeed(
            subject_id="acct_harborview",
            name="Harborview Cold Storage",
            phone="216-555-0188",
            city="Cleveland",
            region="OH",
        )
        harborview_bind = bind_website(
            harborview_seed,
            [
                CandidateSite(
                    url="https://www.yelp.com/biz/harborview-cold-storage-cleveland",
                    page_text="Harborview Cold Storage directory listing in Cleveland, OH.",
                    json_ld=[{"@type": "LocalBusiness", "website": "https://harborviewcold.example"}],
                    source_tier="third_party_directory",
                ),
                CandidateSite(
                    url="https://harborviewcold.example/",
                    page_text="Harborview Cold Storage Cleveland OH. Phone 216-555-0188.",
                ),
            ],
            contract,
            spine=spine,
        )
        json_ld_bridges = list(harborview_bind.provenance.get("json_ld_bridges") or [])

        generic_seed = AccountSeed(
            subject_id="acct_generic",
            name="American Services LLC",
            city="Austin",
            region="TX",
        )
        generic_bind = bind_website(
            generic_seed,
            [
                CandidateSite(
                    url="https://americanservices.example/",
                    page_text="American Services LLC serving Austin TX.",
                )
            ],
            contract,
            spine=spine,
        )

        # 4. Qualification sizing guard: rejects year 2018 & ZIP 43215, extracts conservative 42.
        sizing_env = extract_sizing_metric(first_fetch, contract.sizing_metric)
        assert validate_envelope(sizing_env)[0] == 0

        # 5. Decision-maker guard: real VP Operations kept, praise quote & demo roster rejected.
        people, people_refusals = extract_people_from_page(
            first_fetch,
            contract.contacts.decision_maker_titles,
            require_same_page_name_and_title=True,
        )
        demo_roster_page = _page(
            "https://northstarhvac.example/team-template",
            "Jane Doe | CEO\nJohn Doe | President\nLorem ipsum dolor sit amet placeholder bio.",
        )
        demo_roster_flagged = is_demo_roster_page(
            demo_roster_page.final_url,
            demo_roster_page.markdown,
        )
        demo_people, _demo_refs = extract_people_from_page(
            demo_roster_page,
            contract.contacts.decision_maker_titles,
        )

        # 6. Two-proof email recovery: rejects directory sample, learns from 2 first-party samples,
        # probes catch-all first, and distinguishes verified vs pattern_verified honestly.
        mock_backend = MockVerifyAdapter(
            emails={"elena.vance@northstarhvac.example": "valid"},
            catch_all_domains={"harborviewcold.example"},
        )
        verdict_cache = SQLiteVerdictCache(work_dir / "verdicts.sqlite")
        verifier = CompositeVerifyAdapter(
            dns_backend=mock_backend,
            email_backend=mock_backend,
            phone_backend=mock_backend,
            cache=verdict_cache,
            probe_catch_all_first=True,
        )
        employment_ev = [
            EvidenceItem(
                url=team_url,
                shows="Elena Vance listed as VP Operations on Northstar team page",
                source_tier="first_party_page",
            )
        ]
        coworker_samples = [
            CoworkerEmail(
                first_name="Liam",
                last_name="Brooks",
                email="lbrooks@northstarhvac.example",
                source_url="https://rocketreach.co/northstar-email-format",
                source_tier="third_party_directory",
            ),
            CoworkerEmail(
                first_name="Marcus",
                last_name="Chen",
                email="marcus.chen@northstarhvac.example",
                source_url="https://northstarhvac.example/press",
                source_tier="first_party_page",
            ),
            CoworkerEmail(
                first_name="Priya",
                last_name="Patel",
                email="priya.patel@northstarhvac.example",
                source_url="https://northstarhvac.example/contact",
                source_tier="first_party_page",
            ),
        ]
        verified_email_env = recover_email(
            subject_id="dm_elena_vance",
            first_name="Elena",
            last_name="Vance",
            domain="northstarhvac.example",
            published_emails=[],
            coworker_samples=coworker_samples,
            employment_evidence=employment_ev,
            verify_port=verifier,
            contract=contract,
        )
        assert validate_envelope(verified_email_env)[0] == 0

        # Show catch-all domain labeled honestly as pattern_verified when contract allows catch-all.
        catch_all_contract = ICPContract(
            campaign="regional-industrial-operators",
            source_policy="first_party_only",
            contacts=ContactsContract(accept_catch_all=True),
        )
        catch_all_email_env = recover_email(
            subject_id="dm_owen_reed",
            first_name="Owen",
            last_name="Reed",
            domain="harborviewcold.example",
            published_emails=[],
            coworker_samples=[
                CoworkerEmail(
                    first_name="Nora",
                    last_name="Kim",
                    email="nora.kim@harborviewcold.example",
                    source_url="https://harborviewcold.example/team",
                ),
                CoworkerEmail(
                    first_name="Grant",
                    last_name="Shaw",
                    email="grant.shaw@harborviewcold.example",
                    source_url="https://harborviewcold.example/press",
                ),
            ],
            employment_evidence=[
                EvidenceItem(
                    url="https://harborviewcold.example/team",
                    shows="Owen Reed listed as General Manager",
                    source_tier="first_party_page",
                )
            ],
            verify_port=verifier,
            contract=catch_all_contract,
        )
        assert validate_envelope(catch_all_email_env)[0] == 0

        # 7. Anecdote guard: refuses forced-fill when only generic fluff exists.
        judge = DeterministicJudgeAdapter()
        anecdote_held_env = filter_anecdotes(
            subject_id="dm_elena_vance",
            candidates=[
                AnecdoteCandidate(
                    category="professional",
                    claim="Elena is passionate about customer-first HVAC solutions.",
                    source_url=team_url,
                )
            ],
            contract=contract,
            judge_port=judge,
        )
        assert validate_envelope(anecdote_held_env)[0] == 0

        # 8. Negative-constraint refusal persistence in IdentifierSpine.
        spine.record_refusal(
            RefusalReceipt(
                subject_id="acct_northstar",
                candidate_value="wrongnorthstar.example",
                reason="same_name_different_firm",
                detail="Confirmed unrelated firm in prior pass",
                source_url="https://wrongnorthstar.example/contact",
            )
        )
        pass2_refused = bind_website(
            northstar_seed,
            [
                CandidateSite(
                    url="https://wrongnorthstar.example/about",
                    page_text=(
                        "Northstar Industrial HVAC Columbus OH 614-555-0142 "
                        "attempting re-entry after prior refusal."
                    ),
                )
            ],
            contract,
            spine=spine,
        )
        spine_pass2_blocked = pass2_refused.status == "held" and any(
            r.candidate_value == "wrongnorthstar.example"
            and r.reason == "same_name_different_firm"
            for r in pass2_refused.refusals
        )

        # 9. Merge-only sink upsert + live-readback report.
        sink = SQLiteSink(work_dir / "ledger.sqlite")
        lead_email = str((verified_email_env.value or {}).get("email", ""))
        lead_label = str((verified_email_env.value or {}).get("label", ""))
        catch_all_label = str((catch_all_email_env.value or {}).get("label", ""))
        lead_person = people[0].full_name if people else ""
        lead_title = people[0].title if people else ""

        sink.upsert_rows(
            "qualified_leads",
            [
                {
                    "account_id": "acct_northstar",
                    "company": "Northstar Industrial HVAC",
                    "domain": str(northstar_bind.value or ""),
                    "sizing_metric": f"{sizing_env.value} vehicles",
                    "decision_maker": lead_person,
                    "title": lead_title,
                    "email": lead_email,
                    "email_label": lead_label,
                },
                {
                    "account_id": "acct_harborview",
                    "company": "Harborview Cold Storage",
                    "domain": str(harborview_bind.value or ""),
                    "sizing_metric": "28 facilities",
                    "decision_maker": "Owen Reed",
                    "title": "General Manager",
                    "email": str((catch_all_email_env.value or {}).get("email", "")),
                    "email_label": catch_all_label,
                },
            ],
            key_field="account_id",
        )
        # Merge-only proof: a follow-up upsert with blank email/None title preserves existing data.
        sink.upsert_rows(
            "qualified_leads",
            [
                {
                    "account_id": "acct_northstar",
                    "email": "",
                    "title": None,
                    "notes": "Follow-up merge left verified email intact",
                }
            ],
            key_field="account_id",
        )
        live_rows = sink.read_rows("qualified_leads")
        northstar_row = next(r for r in live_rows if r["account_id"] == "acct_northstar")

        # 10. Zero-LLM operational stack fingerprinter: real embeds/portals pass, prose ignored.
        stack_env = fingerprint_stack(first_fetch, subject_id="acct_northstar")
        assert validate_envelope(stack_env)[0] == 0
        prose_only_page = _page(
            "https://northstarhvac.example/blog/software-comparison",
            "Comparing ServiceTitan, Jobber, Stripe, Salesforce, and HubSpot for HVAC teams.",
        )
        prose_stack_env = fingerprint_stack(prose_only_page, subject_id="acct_northstar")
        assert validate_envelope(prose_stack_env)[0] == 0

        elapsed_ms = int((time.monotonic() - started) * 1000)
        summary: dict[str, Any] = {
            "campaign": contract.campaign,
            "elapsed_ms": elapsed_ms,
            "dialect_a_query": query_a,
            "dialect_b_query": query_b,
            "detected_dialects": {"operator": detected_a, "bow": detected_b},
            "page_bank_fetch_calls": fetcher.fetch_calls,
            "page_bank_second_from_cache": second_fetch.from_cache,
            "northstar_domain": northstar_bind.value,
            "toll_free_rejected": toll_free_refused,
            "json_ld_bridge": json_ld_bridges,
            "generic_brand_status": generic_bind.status,
            "sizing_value": sizing_env.value,
            "extracted_people": [p.full_name for p in people],
            "praise_refusal_reasons": [r.reason for r in people_refusals],
            "demo_roster_rejected": demo_roster_flagged and len(demo_people) == 0,
            "directory_sample_rejected": any(
                r.reason == "directory_domain_only" for r in verified_email_env.refusals
            ),
            "catch_all_probe_ran_first": (
                len(mock_backend.email_calls) >= 2
                and mock_backend.email_calls[0].startswith("prospect-nonexistent-probe-")
            ),
            "verified_email": lead_email,
            "verified_email_label": lead_label,
            "catch_all_email_label": catch_all_label,
            "anecdote_forced_fill_status": anecdote_held_env.status,
            "spine_pass2_blocked": spine_pass2_blocked,
            "merge_preserved_email": northstar_row["email"],
            "sink_readback_count": len(live_rows),
            "detected_stack_vendors": list((stack_env.value or {}).get("vendors", [])),
            "prose_only_stack_status": prose_stack_env.status,
        }

        report = _format_value_first_report(live_rows, summary)
        summary["report"] = report
        if verbose:
            print(f"Dialect A: {query_a}")
            print(f"Dialect B: {query_b}")
            print("")
            print(report)

        sqlite_bank.close()
        spine.close()
        verdict_cache.close()
        sink.close()
        return summary
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


def main() -> int:
    run_demo(verbose=True)
    return 0


__all__ = ["main", "run_demo"]

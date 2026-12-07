"""End-to-end provider-agnostic TAM research and enrichment pipeline (Stages 1-6)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Sequence

from openprospect.contracts import (
    CapEntry,
    CapsLedger,
    Envelope,
    EvidenceItem,
    ICPContract,
    MeterBreachError,
    MeterLedger,
    canonicalize_url,
    sha256_text,
)
from openprospect.dialect import (
    DialectProber,
    QueryIntent,
    SearchDialect,
    compile_ladder,
    compile_query,
)
from openprospect.guards.anecdote_guard import AnecdoteCandidate, filter_anecdotes
from openprospect.guards.email_patterns import CoworkerEmail, recover_email
from openprospect.guards.linkedin_matcher import match_linkedin_hits
from openprospect.guards.person_guard import ExtractedPerson, extract_people_from_page
from openprospect.guards.unit_guards import extract_sizing_metric
from openprospect.guards.website_binder import (
    AccountSeed,
    CandidateSite,
    bind_website,
    is_directory_host,
)
from openprospect.ports import (
    FetchPort,
    JudgePort,
    MailboxVerdict,
    MailTopology,
    PageBank,
    PhoneVerdict,
    QuestionSpec,
    RenderMode,
    RetainedPage,
    SearchPort,
    SinkPort,
    VerifyPort,
    WriteReport,
)
from openprospect.spine import (
    IdentifierSpine,
    is_toll_free_phone,
    normalize_domain,
    normalize_phone_e164,
)

_HIGH_VALUE_PATH_RE = re.compile(
    r"/(?:about|team|leadership|people|staff|contact|company|fleet|locations|facilities|services)",
    re.IGNORECASE,
)
_EMAIL_IN_TEXT_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_NAME_EMAIL_LINE_RE = re.compile(
    r"\b([A-Z][a-z]+)\s+([A-Z][a-z]+)\b[^\n@]{0,60}?"
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b"
)
_WS_RE = re.compile(r"\s+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_ANECDOTE_SIGNAL_RE = re.compile(
    r"\b(?:award|board|founded|expanded|launched|graduated|volunteer|coach|"
    r"chair|committee|marathon|certified|patent|speaker|podcast|migrated|opened)\b"
)
_PERSONAL_ANECDOTE_RE = re.compile(
    r"\b(?:volunteer|coach|marathon|graduated|board|community)\b"
)
_SLUG_RE = re.compile(r"[^a-z0-9-]+")


@dataclass
class CampaignBundle:
    """Dependency bundle wiring ports, ledgers, spine, and contract for a TAM run."""

    contract: ICPContract
    search: SearchPort
    fetch: FetchPort
    page_bank: PageBank
    judge: JudgePort
    verify: VerifyPort
    sink: SinkPort
    spine: IdentifierSpine
    meters: MeterLedger
    caps: CapsLedger
    dialect_override: SearchDialect | Literal["auto"] = "auto"


@dataclass(frozen=True)
class StageSummary:
    """Outcome counts recorded for one pipeline stage."""

    stage: str
    attempted: int
    resolved: int
    held: int
    not_found: int
    provider_failure: int
    budget_exhausted: int


@dataclass(frozen=True)
class CampaignResult:
    """Complete output of an end-to-end TAM campaign run."""

    campaign: str
    dialect: SearchDialect
    stages: list[StageSummary]
    accounts: list[dict[str, Any]]
    contacts: list[dict[str, Any]]
    write_report: WriteReport
    meters: dict[str, Any]
    caps: list[dict[str, Any]]
    executive_report_md: str


class _MeteredVerifyPort:
    """VerifyPort wrapper charging verify_credits only when verify_email executes."""

    def __init__(self, inner: VerifyPort, meters: MeterLedger) -> None:
        self._inner = inner
        self._meters = meters

    def probe_domain(self, domain: str) -> MailTopology:
        return self._inner.probe_domain(domain)

    def verify_email(self, email: str) -> MailboxVerdict:
        self._meters.charge(verify_credits=1)
        return self._inner.verify_email(email)

    def verify_phone(self, e164: str, full_name: str | None = None) -> PhoneVerdict:
        self._meters.charge(verify_credits=1)
        return self._inner.verify_phone(e164, full_name=full_name)


def _append_stage_log(state_dir: Path | None, stage: str, envelope: Envelope) -> None:
    if state_dir is None:
        return
    state_dir.mkdir(parents=True, exist_ok=True)
    log_path = state_dir / f"{stage}.jsonl"
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(envelope.to_dict(), sort_keys=False) + "\n")


def _summarize_stage(
    stage: str,
    envelopes: Sequence[Envelope],
    caps: CapsLedger,
) -> StageSummary:
    counts = {
        "resolved": 0,
        "held": 0,
        "not_found": 0,
        "provider_failure": 0,
        "budget_exhausted": 0,
    }
    reasons: list[str] = []
    for env in envelopes:
        if env.status in counts:
            counts[env.status] += 1
        if env.status != "resolved" and env.notes:
            if env.notes not in reasons and len(reasons) < 3:
                reasons.append(env.notes)

    summary = StageSummary(
        stage=stage,
        attempted=len(envelopes),
        resolved=counts["resolved"],
        held=counts["held"],
        not_found=counts["not_found"],
        provider_failure=counts["provider_failure"],
        budget_exhausted=counts["budget_exhausted"],
    )
    unresolved = (
        summary.held
        + summary.not_found
        + summary.provider_failure
        + summary.budget_exhausted
    )
    if unresolved > 0:
        caps.record(
            CapEntry(
                stage=stage,
                attempted=summary.attempted,
                resolved=summary.resolved,
                held=summary.held,
                not_found=summary.not_found,
                provider_failure=summary.provider_failure,
                budget_exhausted=summary.budget_exhausted,
                reason="; ".join(reasons) or f"{unresolved} unresolved record(s)",
                remaining_recoverable=(
                    summary.held + summary.budget_exhausted + summary.provider_failure
                ),
            )
        )
    return summary


def _fetch_once(
    url: str,
    bundle: CampaignBundle,
    *,
    mode: RenderMode = "http",
) -> RetainedPage:
    """Fetch a URL at most once by checking PageBank before charging meters."""
    canon = canonicalize_url(url)
    cached = bundle.page_bank.get(canon, render_mode=mode)
    if cached is not None:
        return cached
    bundle.meters.charge(fetches=1)
    page = bundle.fetch.fetch(canon, mode=mode)
    bundle.page_bank.put(page)
    return page


def _parse_seed(raw: dict[str, Any], index: int) -> AccountSeed:
    subject_id = str(
        raw.get("subject_id")
        or raw.get("account_id")
        or raw.get("id")
        or f"acct-{index:04d}"
    )
    return AccountSeed(
        subject_id=subject_id,
        name=str(raw.get("name") or raw.get("company") or ""),
        phone=str(raw.get("phone") or ""),
        city=str(raw.get("city") or ""),
        region=str(raw.get("region") or raw.get("state") or ""),
        address=str(raw.get("address") or ""),
        registry_id=str(raw.get("registry_id") or ""),
    )


def _seed_spine(seed: AccountSeed, spine: IdentifierSpine) -> None:
    seed_url = f"seed://{seed.subject_id}"
    if seed.name.strip():
        spine.add_observation(
            entity_id=seed.subject_id,
            key_type="entity_name",
            raw_value=seed.name,
            source_url=seed_url,
            source_tier="first_party_page",
        )
    if seed.phone.strip():
        e164 = normalize_phone_e164(seed.phone)
        if e164 and not is_toll_free_phone(e164):
            spine.add_observation(
                entity_id=seed.subject_id,
                key_type="phone",
                raw_value=e164,
                source_url=seed_url,
                source_tier="first_party_page",
            )
    if seed.address.strip():
        spine.add_observation(
            entity_id=seed.subject_id,
            key_type="address",
            raw_value=seed.address,
            source_url=seed_url,
            source_tier="first_party_page",
        )
    if seed.registry_id.strip():
        spine.add_observation(
            entity_id=seed.subject_id,
            key_type="registry_id",
            raw_value=seed.registry_id,
            source_url=seed_url,
            source_tier="authoritative_filing",
        )


def _harvest_page_emails(
    pages: Sequence[RetainedPage],
    domain: str,
) -> tuple[list[EvidenceItem], list[CoworkerEmail]]:
    """Extract published email evidence and named coworker samples from banked pages."""
    published: list[EvidenceItem] = []
    coworkers: list[CoworkerEmail] = []
    seen_coworkers: set[str] = set()

    for page in pages:
        raw_url = page.final_url or page.requested_url
        try:
            canon_url = canonicalize_url(raw_url)
        except ValueError:
            continue

        for email in _EMAIL_IN_TEXT_RE.findall(page.markdown):
            addr = email.lower()
            addr_dom = normalize_domain(addr.split("@", 1)[1]) or ""
            if addr_dom == domain:
                published.append(
                    EvidenceItem(
                        url=canon_url,
                        shows=f"Published email on page: {addr}",
                        source_tier=page.source_tier,
                        page_sha256=page.sha256 or sha256_text(page.markdown),
                        is_snippet=(page.source_tier == "search_snippet"),
                    )
                )

        for match in _NAME_EMAIL_LINE_RE.finditer(page.markdown):
            first, last, email = match.group(1), match.group(2), match.group(3).lower()
            addr_dom = normalize_domain(email.split("@", 1)[1]) or ""
            if addr_dom == domain and email not in seen_coworkers:
                seen_coworkers.add(email)
                coworkers.append(
                    CoworkerEmail(
                        first_name=first,
                        last_name=last,
                        email=email,
                        source_url=canon_url,
                        source_tier=page.source_tier,
                    )
                )

    return published, coworkers


def _seed_coworkers(raw_seed: dict[str, Any]) -> list[CoworkerEmail]:
    out: list[CoworkerEmail] = []
    for item in raw_seed.get("coworker_emails") or []:
        if isinstance(item, CoworkerEmail):
            out.append(item)
        elif isinstance(item, dict):
            out.append(
                CoworkerEmail(
                    first_name=str(item.get("first_name", "")),
                    last_name=str(item.get("last_name", "")),
                    email=str(item.get("email", "")),
                    source_url=str(item.get("source_url", "")),
                    source_tier=item.get("source_tier", "first_party_page"),
                )
            )
    return out


def _extract_bio_anecdotes(
    person_name: str,
    pages: Sequence[RetainedPage],
) -> list[AnecdoteCandidate]:
    """Extract concrete sentences mentioning a contact from banked full pages."""
    candidates: list[AnecdoteCandidate] = []
    name_parts = [part.lower() for part in person_name.split() if len(part) >= 2]
    if not name_parts:
        return candidates

    for page in pages:
        if page.source_tier in ("search_snippet", "historical_archive"):
            continue
        raw_url = page.final_url or page.requested_url
        try:
            canon_url = canonicalize_url(raw_url)
        except ValueError:
            continue

        for raw_line in page.markdown.splitlines():
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            sentences = _SENTENCE_SPLIT_RE.split(_WS_RE.sub(" ", stripped))
            for sentence in sentences:
                low = sentence.lower()
                if len(sentence) < 25 or len(sentence) > 260:
                    continue
                if person_name.lower() not in low and not all(p in low for p in name_parts[:2]):
                    continue
                if _ANECDOTE_SIGNAL_RE.search(low):
                    is_personal = bool(_PERSONAL_ANECDOTE_RE.search(low))
                    category: Literal["personal", "professional"] = (
                        "personal" if is_personal else "professional"
                    )
                    candidates.append(
                        AnecdoteCandidate(
                            category=category,
                            claim=sentence.strip(),
                            source_url=canon_url,
                            source_tier=page.source_tier,
                            excerpt=sentence.strip(),
                        )
                    )
    return candidates


def render_value_first_report(
    campaign: str,
    stages: Sequence[StageSummary],
    live_rows: Sequence[dict[str, Any]],
    meters: dict[str, Any],
    caps: Sequence[dict[str, Any]],
) -> str:
    """Render a Value-First Executive Report derived from live sink readback rows."""
    total_live = len(live_rows)
    bound_count = sum(1 for row in live_rows if row.get("domain"))
    qualified_count = sum(1 for row in live_rows if row.get("icp_qualified") is True)
    contactable_count = sum(
        1
        for row in live_rows
        if int(row.get("verified_email_count", 0) or 0) > 0 or bool(row.get("email"))
    )
    total_verified_emails = sum(int(row.get("verified_email_count", 0) or 0) for row in live_rows)

    lines: list[str] = [
        f"# {campaign} campaign report",
        "",
        "## Delivered outcomes (live sink readback)",
        "",
        f"- Live rows verified in sink: {total_live}",
        f"- Accounts with bound website: {bound_count}",
        f"- ICP-qualified accounts: {qualified_count}",
        f"- Accounts newly contactable: {contactable_count}",
        f"- Verified or pattern-verified emails: {total_verified_emails}",
        "",
        "## Stage funnel",
        "",
        "| Stage | Attempted | Resolved | Held | Not found | Provider failure | Budget exhausted |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for st in stages:
        lines.append(
            f"| {st.stage} | {st.attempted} | {st.resolved} | {st.held} | "
            f"{st.not_found} | {st.provider_failure} | {st.budget_exhausted} |"
        )

    lines.extend(["", "## Honest caps and gaps", ""])
    if not caps:
        lines.append("No stage caps or unresolved gaps triggered.")
    else:
        for cap in caps:
            lines.append(
                f"- {cap.get('stage', 'unknown')}: "
                f"{cap.get('resolved', 0)}/{cap.get('attempted', 0)} "
                f"resolved, held={cap.get('held', 0)}, not_found={cap.get('not_found', 0)}, "
                f"provider_failure={cap.get('provider_failure', 0)}, "
                f"budget_exhausted={cap.get('budget_exhausted', 0)}. "
                f"Reason: {cap.get('reason', '')}"
            )

    usage = meters.get("usage") or {}
    limits = meters.get("limits") or {}
    f_use, f_lim = usage.get("fetches", 0), limits.get("max_fetches", 0)
    j_use, j_lim = usage.get("judge_usd", 0.0), limits.get("max_judge_usd", 0.0)
    p_use, p_lim = usage.get("prose_usd", 0.0), limits.get("max_prose_usd", 0.0)
    v_use, v_lim = usage.get("verify_credits", 0), limits.get("max_verify_credits", 0)
    w_use, w_lim = usage.get("work_seconds", 0.0), limits.get("max_work_seconds", 0)
    lines.extend(
        [
            "",
            "## Resource meters",
            "",
            f"- Fetches: {f_use} / {f_lim}",
            f"- Judge spend (USD): {j_use} / {j_lim}",
            f"- Prose spend (USD): {p_use} / {p_lim}",
            f"- Verify credits: {v_use} / {v_lim}",
            f"- Work seconds: {w_use} / {w_lim}",
            "",
        ]
    )
    return "\n".join(lines)


def run_tam_campaign(
    seeds: Sequence[dict[str, Any]],
    bundle: CampaignBundle,
    *,
    state_dir: str | Path | None = None,
) -> CampaignResult:
    """Execute Stages 1-6 of a provider-agnostic TAM campaign using only port protocols."""
    state_path = Path(state_dir) if state_dir is not None else None
    dialect = DialectProber().detect(bundle.search, override=bundle.dialect_override)

    parsed_seeds: list[tuple[AccountSeed, dict[str, Any]]] = []
    for idx, raw_seed in enumerate(seeds, start=1):
        seed = _parse_seed(raw_seed, idx)
        _seed_spine(seed, bundle.spine)
        parsed_seeds.append((seed, raw_seed))

    account_pages: dict[str, list[RetainedPage]] = {seed.subject_id: [] for seed, _ in parsed_seeds}
    seen_page_urls: dict[str, set[str]] = {seed.subject_id: set() for seed, _ in parsed_seeds}
    account_state: dict[str, dict[str, Any]] = {}

    def _remember_page(subject_id: str, page: RetainedPage) -> None:
        raw_u = page.final_url or page.requested_url
        try:
            canon_u = canonicalize_url(raw_u)
        except ValueError:
            canon_u = raw_u
        if canon_u not in seen_page_urls[subject_id]:
            seen_page_urls[subject_id].add(canon_u)
            account_pages[subject_id].append(page)

    # ------------------------------------------------------------------ Stage 1: Website Binding
    stage1_envelopes: list[Envelope] = []
    for seed, raw_seed in parsed_seeds:
        account_state[seed.subject_id] = {
            "subject_id": seed.subject_id,
            "name": seed.name,
            "phone": seed.phone,
            "city": seed.city,
            "region": seed.region,
            "domain": "",
            "website_url": "",
            "website_status": "not_found",
            "sizing_value": None,
            "sizing_field": bundle.contract.sizing_metric.field,
            "icp_qualified": False,
            "contact_count": 0,
            "verified_email_count": 0,
            "evidence_urls": [],
            "refusal_count": 0,
        }

        direct_url_raw = str(raw_seed.get("website") or raw_seed.get("url") or "").strip()
        if not direct_url_raw and raw_seed.get("domain"):
            dom_raw = str(raw_seed["domain"]).strip()
            direct_url_raw = dom_raw if "://" in dom_raw else f"https://{dom_raw}"

        candidate_urls: list[str] = []
        directory_urls: list[str] = []
        provider_errors: list[str] = []

        if direct_url_raw:
            candidate_urls.append(direct_url_raw)
        else:
            local_phone = normalize_phone_e164(seed.phone) if seed.phone.strip() else None
            use_phone_intent = bool(local_phone and not is_toll_free_phone(local_phone))
            intent = QueryIntent(
                kind="website_phone" if use_phone_intent else "website_name_locality",
                company=seed.name,
                phone=seed.phone if use_phone_intent else "",
                city=seed.city,
                region=seed.region,
            )
            for query in compile_ladder(intent, dialect):
                outcome = bundle.search.search(query, max_results=5)
                if outcome.status in ("challenge", "rate_limited", "provider_error"):
                    provider_errors.append(
                        f"search {outcome.status}: {outcome.error or outcome.provider}"
                    )
                    continue
                for hit in outcome.hits:
                    if is_directory_host(hit.url):
                        if hit.url not in directory_urls and len(directory_urls) < 1:
                            directory_urls.append(hit.url)
                    elif hit.url not in candidate_urls and len(candidate_urls) < 2:
                        candidate_urls.append(hit.url)
                if candidate_urls:
                    break

        fetch_targets = candidate_urls[:2] + directory_urls[:1]
        candidate_sites: list[CandidateSite] = []
        budget_hit: MeterBreachError | None = None

        for target_url in fetch_targets:
            try:
                page = _fetch_once(target_url, bundle)
            except MeterBreachError as exc:
                budget_hit = exc
                break
            except ValueError:
                continue

            if page.transport_status != "ok":
                provider_errors.append(
                    f"fetch {page.transport_status} for {target_url}: {page.error}"
                )
                continue

            if not is_directory_host(page.final_url or page.requested_url):
                _remember_page(seed.subject_id, page)
            candidate_sites.append(
                CandidateSite(
                    url=page.final_url or page.requested_url,
                    page_text=page.markdown,
                    json_ld=page.json_ld,
                    source_tier=page.source_tier,
                )
            )

        if budget_hit is not None and not candidate_sites:
            env = Envelope.budget_exhausted(
                task="website_binding",
                subject_id=seed.subject_id,
                notes=str(budget_hit),
            )
        elif not candidate_sites and provider_errors:
            env = Envelope.provider_failure(
                task="website_binding",
                subject_id=seed.subject_id,
                errors=provider_errors,
                notes="Website discovery failed due to provider transport errors",
            )
        else:
            env = bind_website(seed, candidate_sites, bundle.contract, spine=bundle.spine)
            # Follow JSON-LD bridge discovered on a directory page if initial pass held.
            bridges = list(env.provenance.get("json_ld_bridges") or [])
            if env.status == "held" and bridges:
                try:
                    bridge_page = _fetch_once(bridges[0], bundle)
                    if bridge_page.transport_status == "ok":
                        _remember_page(seed.subject_id, bridge_page)
                        candidate_sites.append(
                            CandidateSite(
                                url=bridge_page.final_url or bridge_page.requested_url,
                                page_text=bridge_page.markdown,
                                json_ld=bridge_page.json_ld,
                                source_tier=bridge_page.source_tier,
                            )
                        )
                        env = bind_website(
                            seed, candidate_sites, bundle.contract, spine=bundle.spine
                        )
                except MeterBreachError as exc:
                    env = Envelope.budget_exhausted(
                        task="website_binding",
                        subject_id=seed.subject_id,
                        notes=str(exc),
                    )
                except ValueError:
                    pass

        stage1_envelopes.append(env)
        _append_stage_log(state_path, "stage_1_website_binding", env)

        acct = account_state[seed.subject_id]
        acct["website_status"] = env.status
        acct["refusal_count"] += len(env.refusals)
        if env.status == "resolved" and isinstance(env.value, str):
            acct["domain"] = env.value
            acct["website_url"] = str(env.provenance.get("url") or f"https://{env.value}/")
            acct["evidence_urls"].extend(item.url for item in env.evidence)

    # -------------------------------------------------------- Stage 2: Qualification & Sizing
    stage2_envelopes: list[Envelope] = []
    for seed, _ in parsed_seeds:
        acct = account_state[seed.subject_id]
        if acct["website_status"] != "resolved" or not acct["website_url"]:
            continue

        budget_hit = None
        mapped_urls = bundle.fetch.map_site(acct["website_url"])
        selected_subpages = [u for u in mapped_urls if _HIGH_VALUE_PATH_RE.search(u)][:2]
        for sub_url in selected_subpages:
            try:
                page = _fetch_once(sub_url, bundle)
            except MeterBreachError as exc:
                budget_hit = exc
                break
            except ValueError:
                continue
            if page.transport_status == "ok":
                _remember_page(seed.subject_id, page)

        pages = account_pages[seed.subject_id]
        sizing_candidates: list[Envelope] = []
        for page in pages:
            s_env = extract_sizing_metric(page, bundle.contract.sizing_metric)
            if s_env.status == "resolved" and isinstance(s_env.value, int):
                sizing_candidates.append(s_env)

        best_sizing = (
            min(sizing_candidates, key=lambda e: int(e.value)) if sizing_candidates else None
        )
        if best_sizing is not None:
            acct["sizing_value"] = int(best_sizing.value)
            acct["evidence_urls"].extend(item.url for item in best_sizing.evidence)

        bm_fit = True
        bm_score = 0.90
        if bundle.contract.business_model_qualify and pages:
            try:
                bundle.meters.charge(judge_usd=0.001)
                combined_text = "\n\n".join(p.markdown[:1200] for p in pages[:3])
                question = QuestionSpec(
                    name="business_model_fit",
                    kind="binary",
                    prompt=bundle.contract.business_model_qualify,
                    threshold=bundle.contract.thresholds.same_entity,
                )
                verdicts = bundle.judge.judge_batch(
                    [
                        {
                            "id": seed.subject_id,
                            "name": seed.name,
                            "domain": acct["domain"],
                            "text": combined_text,
                        }
                    ],
                    {"business_model_fit": question},
                )
                verdict = next(
                    (v for v in verdicts if v.item_id == seed.subject_id),
                    None,
                )
                if verdict is not None:
                    bm_score = (
                        verdict.probability
                        if verdict.probability is not None
                        else verdict.confidence
                    )
                    bm_fit = bm_score >= bundle.contract.thresholds.same_entity
            except MeterBreachError as exc:
                budget_hit = exc

        sizing_ok = True
        if bundle.contract.sizing_metric.role == "filter" and best_sizing is not None:
            sizing_ok = int(best_sizing.value) >= bundle.contract.sizing_metric.min_value

        if budget_hit is not None and not pages:
            q_env = Envelope.budget_exhausted(
                task="qualification_sizing",
                subject_id=seed.subject_id,
                notes=str(budget_hit),
            )
        elif budget_hit is not None and bundle.contract.business_model_qualify:
            q_env = Envelope.budget_exhausted(
                task="qualification_sizing",
                subject_id=seed.subject_id,
                notes=str(budget_hit),
            )
        elif bm_fit and sizing_ok:
            acct["icp_qualified"] = True
            ev_list = (
                list(best_sizing.evidence)
                if best_sizing is not None
                else [
                    EvidenceItem(
                        url=canonicalize_url(pages[0].final_url or pages[0].requested_url),
                        shows=f"Qualified {seed.name} ({acct['domain']}) on banked site pages",
                        source_tier=pages[0].source_tier,
                        page_sha256=pages[0].sha256 or sha256_text(pages[0].markdown),
                    )
                ]
            )
            conf = round(min(max(bm_score, 0.70), 0.95), 4)
            if all(e.is_snippet or e.source_tier == "search_snippet" for e in ev_list):
                conf = min(conf, 0.65)
            elif all(e.source_tier == "historical_archive" for e in ev_list):
                conf = min(conf, 0.59)
            q_env = Envelope.resolved(
                task="qualification_sizing",
                subject_id=seed.subject_id,
                value={
                    "icp_qualified": True,
                    "sizing_value": acct["sizing_value"],
                    "business_model_score": round(bm_score, 4),
                },
                method="corroborated",
                confidence=conf,
                evidence=ev_list,
                notes=f"Qualified {seed.name}",
            )
        else:
            acct["icp_qualified"] = False
            q_env = Envelope.held(
                task="qualification_sizing",
                subject_id=seed.subject_id,
                notes=(
                    f"Account failed ICP gate (bm_fit={bm_fit}, sizing_ok={sizing_ok}, "
                    f"sizing_value={acct['sizing_value']})"
                ),
                evidence=list(best_sizing.evidence) if best_sizing is not None else [],
            )

        stage2_envelopes.append(q_env)
        _append_stage_log(state_path, "stage_2_qualification_sizing", q_env)

    # ---------------------------------------------------- Stage 3: Decision-Maker Discovery
    stage3_envelopes: list[Envelope] = []
    discovered_contacts: list[dict[str, Any]] = []
    seed_lookup = {seed.subject_id: (seed, raw_seed) for seed, raw_seed in parsed_seeds}

    for seed, _ in parsed_seeds:
        acct = account_state[seed.subject_id]
        if not acct["icp_qualified"]:
            continue

        pages = account_pages[seed.subject_id]
        people_by_name: dict[str, ExtractedPerson] = {}
        page_refusals = []
        for page in pages:
            found_people, refusals = extract_people_from_page(
                page,
                bundle.contract.contacts.decision_maker_titles,
                require_same_page_name_and_title=(
                    bundle.contract.contacts.require_same_page_name_and_title
                ),
            )
            page_refusals.extend(refusals)
            for person in found_people:
                key = person.full_name.lower()
                if key not in people_by_name or person.confidence > people_by_name[key].confidence:
                    people_by_name[key] = person

        acct["refusal_count"] += len(page_refusals)
        if not people_by_name:
            c_env = Envelope.held(
                task="contact_discovery",
                subject_id=seed.subject_id,
                notes=f"No decision-makers extracted from banked pages for {seed.name}",
                refusals=page_refusals,
            )
            stage3_envelopes.append(c_env)
            _append_stage_log(state_path, "stage_3_contact_discovery", c_env)
            continue

        for c_idx, person in enumerate(people_by_name.values(), start=1):
            contact_id = f"{seed.subject_id}:c{c_idx}"
            li_intent = QueryIntent(
                kind="person_profile",
                person_name=person.full_name,
                company=seed.name,
                domain=acct["domain"],
                title=person.title,
            )
            li_query = compile_query(li_intent, dialect)
            li_outcome = bundle.search.search(li_query, max_results=5)
            li_env = (
                match_linkedin_hits(
                    subject_id=contact_id,
                    full_name=person.full_name,
                    company=seed.name,
                    domain=acct["domain"],
                    hits=li_outcome.hits,
                    generic_tokens=bundle.contract.generic_tokens,
                )
                if li_outcome.status == "ok"
                else Envelope.not_found(
                    task="linkedin_match",
                    subject_id=contact_id,
                    notes=f"LinkedIn search status={li_outcome.status}",
                )
            )

            li_url = ""
            li_tier = ""
            if li_env.status == "resolved" and isinstance(li_env.value, dict):
                li_url = str(li_env.value.get("url") or "")
                li_tier = str(li_env.value.get("tier") or "")

            parts = person.full_name.split()
            first_name = parts[0]
            last_name = parts[-1] if len(parts) > 1 else ""
            emp_ev = EvidenceItem(
                url=person.source_url,
                shows=f"{person.full_name}, {person.title}: {person.evidence_excerpt}",
                source_tier="first_party_page",
                quote_sha256=sha256_text(person.evidence_excerpt),
            )

            discovered_contacts.append(
                {
                    "contact_id": contact_id,
                    "subject_id": seed.subject_id,
                    "full_name": person.full_name,
                    "first_name": first_name,
                    "last_name": last_name,
                    "title": person.title,
                    "company": seed.name,
                    "domain": acct["domain"],
                    "email": "",
                    "email_label": "",
                    "email_status": "not_found",
                    "linkedin_url": li_url,
                    "linkedin_tier": li_tier,
                    "anecdote_count": 0,
                    "anecdotes": [],
                    "source_url": person.source_url,
                    "_employment_evidence": [emp_ev],
                }
            )
            acct["contact_count"] += 1

            d_env = Envelope.resolved(
                task="contact_discovery",
                subject_id=contact_id,
                value={
                    "full_name": person.full_name,
                    "title": person.title,
                    "linkedin_url": li_url,
                },
                method="explicit",
                confidence=person.confidence,
                evidence=[emp_ev],
                refusals=list(page_refusals) + list(li_env.refusals),
                notes=f"Discovered {person.full_name} ({person.title})",
            )
            stage3_envelopes.append(d_env)
            _append_stage_log(state_path, "stage_3_contact_discovery", d_env)

    # -------------------------------------------------------- Stage 4: Email Recovery
    stage4_envelopes: list[Envelope] = []
    metered_verify = _MeteredVerifyPort(bundle.verify, bundle.meters)

    for contact in discovered_contacts:
        subject_id = str(contact["subject_id"])
        domain = str(contact["domain"])
        _, raw_seed = seed_lookup[subject_id]
        pages = account_pages[subject_id]

        published_ev, page_coworkers = _harvest_page_emails(pages, domain)
        all_coworkers = page_coworkers + _seed_coworkers(raw_seed)
        emp_ev_list: list[EvidenceItem] = contact["_employment_evidence"]

        try:
            email_env = recover_email(
                subject_id=str(contact["contact_id"]),
                first_name=str(contact["first_name"]),
                last_name=str(contact["last_name"]),
                domain=domain,
                published_emails=published_ev,
                coworker_samples=all_coworkers,
                employment_evidence=emp_ev_list,
                verify_port=metered_verify,
                contract=bundle.contract,
            )
        except MeterBreachError as exc:
            email_env = Envelope.budget_exhausted(
                task="email_recovery",
                subject_id=str(contact["contact_id"]),
                notes=str(exc),
            )

        stage4_envelopes.append(email_env)
        _append_stage_log(state_path, "stage_4_email_recovery", email_env)

        contact["email_status"] = email_env.status
        if email_env.status == "resolved" and isinstance(email_env.value, dict):
            contact["email"] = str(email_env.value.get("email") or "")
            contact["email_label"] = str(email_env.value.get("label") or "")
            account_state[subject_id]["verified_email_count"] += 1

    # -------------------------------------------------------- Stage 5: Anecdotes
    stage5_envelopes: list[Envelope] = []
    for contact in discovered_contacts:
        subject_id = str(contact["subject_id"])
        contact_id = str(contact["contact_id"])
        _, raw_seed = seed_lookup[subject_id]
        pages = account_pages[subject_id]

        anec_candidates = _extract_bio_anecdotes(str(contact["full_name"]), pages)
        for raw_anec in raw_seed.get("anecdote_candidates") or []:
            if isinstance(raw_anec, AnecdoteCandidate):
                anec_candidates.append(raw_anec)
            elif isinstance(raw_anec, dict):
                anec_candidates.append(
                    AnecdoteCandidate(
                        category=raw_anec.get("category", "professional"),
                        claim=str(raw_anec.get("claim", "")),
                        source_url=str(raw_anec.get("source_url", "")),
                        source_tier=raw_anec.get("source_tier", "first_party_page"),
                        excerpt=str(raw_anec.get("excerpt", "")),
                    )
                )

        try:
            if anec_candidates:
                bundle.meters.charge(judge_usd=0.001)
            anec_env = filter_anecdotes(
                subject_id=contact_id,
                candidates=anec_candidates,
                contract=bundle.contract,
                judge_port=bundle.judge,
            )
        except MeterBreachError as exc:
            anec_env = Envelope.budget_exhausted(
                task="anecdotes",
                subject_id=contact_id,
                notes=str(exc),
            )

        stage5_envelopes.append(anec_env)
        _append_stage_log(state_path, "stage_5_anecdotes", anec_env)

        if anec_env.status == "resolved" and isinstance(anec_env.value, list):
            contact["anecdotes"] = list(anec_env.value)
            contact["anecdote_count"] = len(anec_env.value)

    # ---------------------------------------- Stage 6: Merge-Only Sink Upsert & Live Readback
    account_rows: list[dict[str, Any]] = []
    for seed, _ in parsed_seeds:
        acct = dict(account_state[seed.subject_id])
        acct["evidence_urls"] = sorted(set(acct["evidence_urls"]))
        account_rows.append(acct)

    contact_rows: list[dict[str, Any]] = []
    for contact in discovered_contacts:
        clean_contact = {k: v for k, v in contact.items() if not k.startswith("_")}
        contact_rows.append(clean_contact)

    acct_write = bundle.sink.upsert_rows("accounts", account_rows, key_field="subject_id")
    contact_write = (
        bundle.sink.upsert_rows("contacts", contact_rows, key_field="contact_id")
        if contact_rows
        else WriteReport(destination=acct_write.destination)
    )

    live_accounts = bundle.sink.read_rows("accounts")
    live_contacts = bundle.sink.read_rows("contacts")

    write_report = WriteReport(
        destination=acct_write.destination,
        inserted=acct_write.inserted + contact_write.inserted,
        updated=acct_write.updated + contact_write.updated,
        skipped=acct_write.skipped + contact_write.skipped,
        failed=acct_write.failed + contact_write.failed,
        deleted=0,
        bisected_failures=list(acct_write.bisected_failures)
        + list(contact_write.bisected_failures),
        readback_count=len(live_accounts) + len(live_contacts),
    )

    campaign_slug = (
        _SLUG_RE.sub("-", bundle.contract.campaign.lower()).strip("-") or "campaign"
    )
    stage6_envelopes = [
        Envelope.resolved(
            task="sink_upsert",
            subject_id=bundle.contract.campaign,
            value={
                "accounts_readback": len(live_accounts),
                "contacts_readback": len(live_contacts),
            },
            method="explicit",
            confidence=1.0,
            evidence=[
                EvidenceItem(
                    url=canonicalize_url(f"https://sink.local/{campaign_slug}"),
                    shows=(
                        f"Read back {len(live_accounts)} account(s) and "
                        f"{len(live_contacts)} contact(s) from {write_report.destination}"
                    ),
                    source_tier="first_party_page",
                )
            ],
            notes="Merge-only sink upsert and live readback completed",
        )
    ]
    _append_stage_log(state_path, "stage_6_sink_upsert", stage6_envelopes[0])

    stages = [
        _summarize_stage("stage_1_website_binding", stage1_envelopes, bundle.caps),
        _summarize_stage("stage_2_qualification_sizing", stage2_envelopes, bundle.caps),
        _summarize_stage("stage_3_contact_discovery", stage3_envelopes, bundle.caps),
        _summarize_stage("stage_4_email_recovery", stage4_envelopes, bundle.caps),
        _summarize_stage("stage_5_anecdotes", stage5_envelopes, bundle.caps),
        _summarize_stage("stage_6_sink_upsert", stage6_envelopes, bundle.caps),
    ]

    bundle.page_bank.flush()
    bundle.meters.save()
    bundle.caps.save()

    meters_dict = bundle.meters.to_dict()
    caps_list = [entry.to_dict() for entry in bundle.caps.entries]
    report_md = render_value_first_report(
        bundle.contract.campaign,
        stages,
        live_accounts,
        meters_dict,
        caps_list,
    )

    return CampaignResult(
        campaign=bundle.contract.campaign,
        dialect=dialect,
        stages=stages,
        accounts=live_accounts,
        contacts=live_contacts,
        write_report=write_report,
        meters=meters_dict,
        caps=caps_list,
        executive_report_md=report_md,
    )

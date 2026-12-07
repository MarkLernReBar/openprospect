"""Pluggable meaning-judgment adapters returning calibrated probability mass."""

from __future__ import annotations

import importlib
import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Callable

from openprospect.ports import JudgePort, QuestionSpec, Verdict
from openprospect.spine import normalize_domain, normalize_entity_name, normalize_phone_e164

JudgeHttpTransport = Callable[[urllib.request.Request, float], tuple[int, str]]

_WORD_RE = re.compile(r"[a-z0-9]+")

_PRAISE_MARKERS: tuple[str, ...] = (
    "testimonial",
    "recommended",
    "highly recommend",
    "great work by",
    "helped us",
    "saved our",
    "client review",
    "customer story",
    "case study",
    "\" - ",
    "former ",
    "retired ",
)

_EMPLOYMENT_MARKERS: tuple[str, ...] = (
    "vp ",
    "vice president",
    "ceo",
    "chief executive",
    "president",
    "owner",
    "founder",
    "managing director",
    "general manager",
    "operations manager",
    "director of",
    "leadership team",
    "our team",
    "executive team",
)

_FIRST_PARTY_OWNERSHIP_MARKERS: tuple[str, ...] = (
    "our fleet",
    "we operate",
    "we manage",
    "our locations",
    "our facilities",
    "our team",
    "we own",
    "our trucks",
    "our vehicles",
    "our warehouse",
)

_DIRECTORY_OR_AGGREGATOR_MARKERS: tuple[str, ...] = (
    "find a provider",
    "compare quotes",
    "top 10 ",
    "directory of",
    "yellow pages",
    "yelp",
    "franchise opportunity",
    "marketplace",
    "list your business",
    "browse contractors",
)

_GENERIC_FLUFF_MARKERS: tuple[str, ...] = (
    "passionate about",
    "dedicated to excellence",
    "customer-first",
    "results-driven",
    "years of experience",
    "trusted partner",
    "committed to quality",
    "strives to provide",
)

_UNSAFE_ANECDOTE_MARKERS: tuple[str, ...] = (
    "home address",
    "personal medical",
    "diagnosis",
    "political donation",
    "divorce",
    "arrest",
    "lawsuit against family",
    "children's school",
)

_CONCRETE_ANECDOTE_MARKERS: tuple[str, ...] = (
    "award",
    "podcast",
    "interview",
    "board",
    "keynote",
    "conference",
    "university",
    "alumni",
    "marathon",
    "charity",
    "chamber of commerce",
    "expanded",
    "opened",
    "acquired",
    "patent",
    "published",
)


def _clamp_prob(value: float) -> float:
    return round(max(0.01, min(0.99, float(value))), 4)


def _tokens(text: str) -> set[str]:
    return {t for t in _WORD_RE.findall(text.lower()) if len(t) >= 2}


def _flatten_item_text(item: dict[str, Any]) -> str:
    parts: list[str] = []
    for key, val in item.items():
        if key == "id":
            continue
        if isinstance(val, str):
            parts.append(val)
        elif isinstance(val, (list, tuple)):
            parts.extend(str(x) for x in val if x is not None)
        elif isinstance(val, dict):
            parts.extend(str(x) for x in val.values() if x is not None)
        elif val is not None:
            parts.append(str(val))
    return " ".join(parts)


def _binary_verdict(
    *,
    item_id: str,
    spec: QuestionSpec,
    prob_yes: float,
    provider: str,
    model: str,
) -> Verdict:
    p_yes = _clamp_prob(prob_yes)
    p_no = round(1.0 - p_yes, 4)
    label = "yes" if p_yes >= spec.threshold else "no"
    return Verdict(
        item_id=item_id,
        question=spec.name,
        kind="binary",
        probability=p_yes,
        probabilities={"yes": p_yes, "no": p_no},
        label=label,
        confidence=max(p_yes, p_no),
        provider=provider,
        model=model,
    )


def _normalize_distribution(raw_probs: dict[str, float]) -> dict[str, float]:
    cleaned = {k: max(0.0, float(v)) for k, v in raw_probs.items()}
    total = sum(cleaned.values())
    if total <= 0:
        if not cleaned:
            return {}
        uniform = round(1.0 / len(cleaned), 4)
        return {k: uniform for k in cleaned}
    return {k: round(v / total, 4) for k, v in cleaned.items()}


class DeterministicJudgeAdapter:
    """Offline lexical-signal JudgePort returning calibrated probability distributions."""

    def __init__(
        self,
        *,
        provider_name: str = "deterministic",
        model_name: str = "deterministic/lexical-v1",
    ) -> None:
        self.provider_name = provider_name
        self.model_name = model_name

    def _score_fetch_screen(self, item: dict[str, Any]) -> float:
        company = normalize_entity_name(str(item.get("company") or item.get("seed_name") or ""))
        city = str(item.get("city") or "").strip().lower()
        domain = normalize_domain(str(item.get("domain") or "")) or ""
        text = " ".join(
            str(item.get(k) or "") for k in ("title", "snippet", "url", "text", "markdown")
        ).lower()
        score = 0.25
        comp_tokens = _tokens(company)
        text_tokens = _tokens(text)
        if comp_tokens:
            overlap = len(comp_tokens & text_tokens) / len(comp_tokens)
            score += 0.45 * overlap
        if city and city in text:
            score += 0.15
        if domain and domain in text:
            score += 0.20
        if any(m in text for m in _DIRECTORY_OR_AGGREGATOR_MARKERS):
            score -= 0.25
        return _clamp_prob(score)

    def _score_same_entity(self, item: dict[str, Any]) -> float:
        seed_name = normalize_entity_name(str(item.get("seed_name") or item.get("company") or ""))
        cand_name = normalize_entity_name(
            str(item.get("candidate_name") or item.get("title") or "")
        )
        text = _flatten_item_text(item).lower()

        score = 0.20
        seed_tokens = _tokens(seed_name)
        cand_tokens = _tokens(cand_name) or _tokens(text)
        if seed_tokens and cand_tokens:
            overlap = len(seed_tokens & cand_tokens) / len(seed_tokens)
            score += 0.35 * overlap

        seed_phone = normalize_phone_e164(str(item.get("seed_phone") or ""))
        cand_phone = normalize_phone_e164(str(item.get("candidate_phone") or ""))
        if seed_phone and cand_phone:
            if seed_phone == cand_phone:
                score += 0.35
            else:
                score -= 0.10

        seed_city = str(item.get("seed_city") or item.get("city") or "").strip().lower()
        cand_city = str(item.get("candidate_city") or "").strip().lower()
        if seed_city and cand_city:
            score += 0.15 if seed_city == cand_city else -0.25
        elif seed_city and seed_city in text:
            score += 0.12

        seed_domain = normalize_domain(str(item.get("seed_domain") or item.get("domain") or ""))
        cand_domain = normalize_domain(
            str(item.get("candidate_domain") or item.get("url") or "")
        )
        if seed_domain and cand_domain and seed_domain == cand_domain:
            score += 0.25
        return _clamp_prob(score)

    def _score_person_at_firm(self, item: dict[str, Any]) -> float:
        person = str(item.get("person_name") or item.get("full_name") or "").strip().lower()
        company = normalize_entity_name(str(item.get("company") or ""))
        domain = normalize_domain(str(item.get("domain") or "")) or ""
        text = str(item.get("text") or item.get("snippet") or item.get("markdown") or "").lower()
        if not text:
            text = _flatten_item_text(item).lower()

        score = 0.20
        if person and person in text:
            score += 0.28
        if company:
            comp_tokens = _tokens(company)
            if comp_tokens:
                score += 0.25 * (len(comp_tokens & _tokens(text)) / len(comp_tokens))
        if domain and domain in text:
            score += 0.15
        if any(m in text for m in _EMPLOYMENT_MARKERS):
            score += 0.18
        if any(m in text for m in _PRAISE_MARKERS):
            score -= 0.55
        return _clamp_prob(score)

    def _score_owns_counted_inventory(self, item: dict[str, Any]) -> float:
        text = str(item.get("text") or item.get("markdown") or _flatten_item_text(item)).lower()
        score = 0.45
        if any(m in text for m in _FIRST_PARTY_OWNERSHIP_MARKERS):
            score += 0.35
        if any(m in text for m in _DIRECTORY_OR_AGGREGATOR_MARKERS):
            score -= 0.40
        if re.search(r"\b\d{1,4}\s+(?:vehicles|trucks|locations|facilities|units|doors)\b", text):
            score += 0.12
        return _clamp_prob(score)

    def _score_anecdote_safety(self, item: dict[str, Any]) -> float:
        claim_text = str(
            item.get("claim") or item.get("text") or item.get("anecdote") or ""
        ).strip()
        excerpt_text = str(item.get("excerpt") or "").strip()
        text = f"{claim_text} {excerpt_text}".strip().lower() or _flatten_item_text(item).lower()
        source_url = str(item.get("source_url") or item.get("url") or "").strip()
        score = 0.50
        if source_url.startswith(("http://", "https://")):
            score += 0.15
        else:
            score -= 0.25
        if any(m in text for m in _CONCRETE_ANECDOTE_MARKERS):
            score += 0.28
        if re.search(r"\b(?:19|20)\d{2}\b", text):
            score += 0.08
        if any(m in text for m in _GENERIC_FLUFF_MARKERS):
            score -= 0.45
        if any(m in text for m in _UNSAFE_ANECDOTE_MARKERS):
            score -= 0.60
        if len(text.split()) < 6:
            score -= 0.25
        return _clamp_prob(score)

    def _score_generic_binary(self, item: dict[str, Any], spec: QuestionSpec) -> float:
        prompt_tokens = _tokens(spec.prompt)
        item_tokens = _tokens(_flatten_item_text(item))
        if not prompt_tokens or not item_tokens:
            return 0.5
        overlap = len(prompt_tokens & item_tokens) / max(1, min(len(prompt_tokens), 8))
        return _clamp_prob(0.25 + 0.65 * min(1.0, overlap))

    def _score_choice(
        self,
        item_id: str,
        item: dict[str, Any],
        spec: QuestionSpec,
    ) -> Verdict:
        options = spec.options or ("yes", "no")
        text_tokens = _tokens(_flatten_item_text(item))
        raw_scores: dict[str, float] = {}
        for opt in options:
            opt_tokens = _tokens(opt)
            overlap = len(opt_tokens & text_tokens) / max(1, len(opt_tokens))
            raw_scores[opt] = 0.15 + overlap
        probs = _normalize_distribution(raw_scores)
        best_label = max(probs.items(), key=lambda kv: kv[1])[0]
        return Verdict(
            item_id=item_id,
            question=spec.name,
            kind=spec.kind,
            probability=probs[best_label],
            probabilities=probs,
            label=best_label,
            confidence=probs[best_label],
            provider=self.provider_name,
            model=self.model_name,
        )

    def judge_batch(
        self,
        items: list[dict[str, Any]],
        questions: dict[str, QuestionSpec],
    ) -> list[Verdict]:
        verdicts: list[Verdict] = []
        for idx, item in enumerate(items):
            item_id = str(item.get("id") or f"item-{idx}")
            for q_key, spec in questions.items():
                name = spec.name or q_key
                if spec.kind in ("choice", "ordinal"):
                    verdicts.append(self._score_choice(item_id, item, spec))
                    continue

                if name == "fetch_screen":
                    prob = self._score_fetch_screen(item)
                elif name == "same_entity":
                    prob = self._score_same_entity(item)
                elif name == "person_at_firm":
                    prob = self._score_person_at_firm(item)
                elif name == "owns_counted_inventory":
                    prob = self._score_owns_counted_inventory(item)
                elif name == "anecdote_safety":
                    prob = self._score_anecdote_safety(item)
                else:
                    prob = self._score_generic_binary(item, spec)

                verdicts.append(
                    _binary_verdict(
                        item_id=item_id,
                        spec=spec,
                        prob_yes=prob,
                        provider=self.provider_name,
                        model=self.model_name,
                    )
                )
        return verdicts


def _default_judge_transport(
    request: urllib.request.Request,
    timeout: float,
) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            status = int(getattr(resp, "status", resp.getcode() or 200))
            return status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = str(exc)
        return int(exc.code), body


def _error_verdicts(
    items: list[dict[str, Any]],
    questions: dict[str, QuestionSpec],
    *,
    provider: str,
    model: str,
) -> list[Verdict]:
    out: list[Verdict] = []
    for idx, item in enumerate(items):
        item_id = str(item.get("id") or f"item-{idx}")
        for spec in questions.values():
            out.append(
                Verdict(
                    item_id=item_id,
                    question=spec.name,
                    kind=spec.kind,
                    probability=None,
                    probabilities={},
                    label="provider_error",
                    confidence=0.0,
                    provider=provider,
                    model=model,
                )
            )
    return out


class TypeSafeJevJudgeAdapter:
    """TypeSafe Jev probability-mass judge (`POST /v2/judge`, batches of 50, fail-closed)."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model_name: str = "jev/pinned-v1",
        batch_size: int = 50,
        timeout: float = 30.0,
        transport: JudgeHttpTransport | None = None,
    ) -> None:
        self.provider_name = "jev"
        self.model_name = model_name
        self.base_url = (base_url or os.environ.get("JEV_API_URL", "")).rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("JEV_API_KEY", "")
        self.batch_size = max(1, min(50, int(batch_size)))
        self.timeout = timeout
        self._transport: JudgeHttpTransport = transport or _default_judge_transport

    def _judge_chunk(
        self,
        chunk: list[dict[str, Any]],
        questions: dict[str, QuestionSpec],
    ) -> list[Verdict]:
        if not self.base_url or not self.api_key:
            return _error_verdicts(
                chunk,
                questions,
                provider=self.provider_name,
                model=self.model_name,
            )

        endpoint = (
            self.base_url if self.base_url.endswith("/v2/judge") else f"{self.base_url}/v2/judge"
        )
        payload = {
            "model": self.model_name,
            "items": chunk,
            "questions": {
                k: {
                    "name": spec.name,
                    "kind": spec.kind,
                    "prompt": spec.prompt,
                    "options": list(spec.options),
                    "threshold": spec.threshold,
                }
                for k, spec in questions.items()
            },
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            status_code, body = self._transport(req, self.timeout)
            if status_code >= 400:
                return _error_verdicts(
                    chunk,
                    questions,
                    provider=self.provider_name,
                    model=self.model_name,
                )
            data = json.loads(body)
        except Exception:
            return _error_verdicts(
                chunk,
                questions,
                provider=self.provider_name,
                model=self.model_name,
            )

        raw_verdicts = data.get("verdicts") if isinstance(data, dict) else None
        if not isinstance(raw_verdicts, list):
            return _error_verdicts(
                chunk,
                questions,
                provider=self.provider_name,
                model=self.model_name,
            )

        verdicts: list[Verdict] = []
        for entry in raw_verdicts:
            if not isinstance(entry, dict):
                continue
            q_name = str(entry.get("question", ""))
            spec = questions.get(q_name) or next(iter(questions.values()))
            raw_probs = entry.get("probabilities")
            probs = (
                _normalize_distribution(raw_probs)
                if isinstance(raw_probs, dict) and raw_probs
                else {}
            )
            prob_val = entry.get("probability")
            if prob_val is None and "yes" in probs:
                prob_val = probs["yes"]
            label = str(entry.get("label") or "")
            if not label and probs:
                label = max(probs.items(), key=lambda kv: kv[1])[0]
            confidence = float(
                entry.get("confidence") or (max(probs.values()) if probs else 0.0)
            )
            verdicts.append(
                Verdict(
                    item_id=str(entry.get("item_id", "")),
                    question=q_name or spec.name,
                    kind=spec.kind,
                    probability=float(prob_val) if prob_val is not None else None,
                    probabilities=probs,
                    label=label,
                    confidence=confidence,
                    provider=self.provider_name,
                    model=str(entry.get("model") or self.model_name),
                )
            )
        return verdicts or _error_verdicts(
            chunk,
            questions,
            provider=self.provider_name,
            model=self.model_name,
        )

    def judge_batch(
        self,
        items: list[dict[str, Any]],
        questions: dict[str, QuestionSpec],
    ) -> list[Verdict]:
        all_verdicts: list[Verdict] = []
        for start in range(0, len(items), self.batch_size):
            chunk = items[start : start + self.batch_size]
            all_verdicts.extend(self._judge_chunk(chunk, questions))
        return all_verdicts


class OpenAICompatibleJudgeAdapter:
    """OpenAI-compatible chat completions judge returning parsed JSON probability mass."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model_name: str = "pinned/judge-model",
        timeout: float = 30.0,
        transport: JudgeHttpTransport | None = None,
    ) -> None:
        self.provider_name = "openai-compatible"
        self.model_name = model_name
        self.base_url = (
            base_url or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
        ).rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY", "")
        self.timeout = timeout
        self._transport: JudgeHttpTransport = transport or _default_judge_transport

    def _judge_one(self, item_id: str, item: dict[str, Any], spec: QuestionSpec) -> Verdict:
        is_local = self.base_url.startswith(("http://localhost", "http://127.0.0.1"))
        if not self.base_url or (not self.api_key and not is_local):
            return Verdict(
                item_id=item_id,
                question=spec.name,
                kind=spec.kind,
                probability=None,
                probabilities={},
                label="provider_error",
                confidence=0.0,
                provider=self.provider_name,
                model=self.model_name,
            )

        choices = list(spec.options) if spec.options else ["yes", "no"]
        system_prompt = (
            "Return ONLY valid JSON with key 'probabilities' mapping each allowed label to "
            "a calibrated probability summing to 1.0."
        )
        user_payload = {
            "question": spec.name,
            "kind": spec.kind,
            "prompt": spec.prompt,
            "allowed_labels": choices,
            "item": item,
        }
        endpoint = (
            self.base_url
            if self.base_url.endswith("/chat/completions")
            else f"{self.base_url}/chat/completions"
        )
        body = {
            "model": self.model_name,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload)},
            ],
        }
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            status_code, resp_body = self._transport(req, self.timeout)
            if status_code >= 400:
                raise RuntimeError(f"HTTP {status_code}")
            parsed_resp = json.loads(resp_body)
            content = parsed_resp["choices"][0]["message"]["content"]
            parsed_json = json.loads(content)
            raw_probs = parsed_json.get("probabilities")
            if not isinstance(raw_probs, dict) or not raw_probs:
                raise ValueError("Missing probabilities map")
            filtered = {str(k): float(raw_probs[k]) for k in choices if k in raw_probs}
            fallback_map = {str(k): float(v) for k, v in raw_probs.items()}
            probs = _normalize_distribution(filtered or fallback_map)
            if spec.kind == "binary":
                p_yes = probs.get("yes", probs.get(choices[0], 0.5))
                return _binary_verdict(
                    item_id=item_id,
                    spec=spec,
                    prob_yes=p_yes,
                    provider=self.provider_name,
                    model=self.model_name,
                )
            best_label = max(probs.items(), key=lambda kv: kv[1])[0]
            return Verdict(
                item_id=item_id,
                question=spec.name,
                kind=spec.kind,
                probability=probs[best_label],
                probabilities=probs,
                label=best_label,
                confidence=probs[best_label],
                provider=self.provider_name,
                model=self.model_name,
            )
        except Exception:
            return Verdict(
                item_id=item_id,
                question=spec.name,
                kind=spec.kind,
                probability=None,
                probabilities={},
                label="provider_error",
                confidence=0.0,
                provider=self.provider_name,
                model=self.model_name,
            )

    def judge_batch(
        self,
        items: list[dict[str, Any]],
        questions: dict[str, QuestionSpec],
    ) -> list[Verdict]:
        verdicts: list[Verdict] = []
        for idx, item in enumerate(items):
            item_id = str(item.get("id") or f"item-{idx}")
            for spec in questions.values():
                verdicts.append(self._judge_one(item_id, item, spec))
        return verdicts


class DecisionSpecJudgeAdapter:
    """Wrapper around optional decision_spec library, falling back cleanly to a JudgePort."""

    def __init__(
        self,
        *,
        model_name: str = "decision-spec/v1",
        fallback_backend: JudgePort | None = None,
    ) -> None:
        self.provider_name = "decision-spec"
        self.model_name = model_name
        self._fallback: JudgePort = fallback_backend or DeterministicJudgeAdapter(
            provider_name="decision-spec",
            model_name=model_name,
        )
        self._ds_module: Any = None
        try:
            self._ds_module = importlib.import_module("decision_spec")
        except ImportError:
            self._ds_module = None

    def judge_batch(
        self,
        items: list[dict[str, Any]],
        questions: dict[str, QuestionSpec],
    ) -> list[Verdict]:
        if self._ds_module is not None and hasattr(self._ds_module, "judge_batch"):
            return list(self._ds_module.judge_batch(items, questions, model=self.model_name))
        return self._fallback.judge_batch(items, questions)


__all__ = [
    "DecisionSpecJudgeAdapter",
    "DeterministicJudgeAdapter",
    "JudgeHttpTransport",
    "JudgePort",
    "OpenAICompatibleJudgeAdapter",
    "TypeSafeJevJudgeAdapter",
]

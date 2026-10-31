from __future__ import annotations

import re
import hashlib
from difflib import SequenceMatcher
from typing import Any

from app.ai.schemas import StructuredContent

_PROHIBITED_PATTERNS = (
    re.compile(r"\bguarantee(?:d|s)?\b", re.I),
    re.compile(r"\bget an?\s+(?:A|A\+|100%)\b", re.I),
    re.compile(r"\bwe will write your (?:assignment|paper|thesis)\b", re.I),
)
_TESTIMONIAL_PATTERN = re.compile(r"\b(testimonial|client said|student said|customer said|success story)\b", re.I)
_CLAIM_PATTERN = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|percent|students|universities|studies)\b", re.I)
_URL_PATTERN = re.compile(r"https?://[^\s<>]+|\bt\.me/[^\s<>]+", re.I)


def _normalized(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def normalized_content_hash(content: StructuredContent) -> str:
    normalized = _normalized(" ".join([content.title, content.hook, content.body, content.call_to_action or ""]))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class ContentReviewer:
    """Low-cost local checks; these checks do not claim to establish factual truth."""

    def review(
        self,
        content: StructuredContent,
        strategy: dict[str, Any],
        recent_summaries: list[str],
    ) -> dict[str, Any]:
        text = " ".join([content.title, content.hook, content.body, content.call_to_action or ""])
        blocking: list[str] = []
        warnings: list[str] = []
        for pattern in _PROHIBITED_PATTERNS:
            if pattern.search(text):
                blocking.append("Contains a prohibited academic outcome promise or claim.")
                break
        testimonial_post = content.category.lower() in {"verified_testimonials", "customer_testimonials"} or bool(_TESTIMONIAL_PATTERN.search(text))
        if testimonial_post:
            rules = strategy.get("content_rules") or {}
            approved_testimonials = rules.get("approved_testimonials", []) if isinstance(rules, dict) else []
            authorized = any(
                isinstance(item, dict)
                and item.get("authorized") is True
                and bool(str(item.get("authorization_reference", "")).strip())
                and len(str(item.get("text", "")).strip()) >= 10
                and str(item.get("text", "")).strip() in text
                for item in approved_testimonials
            ) if isinstance(approved_testimonials, list) else False
            if not authorized:
                blocking.append("Testimonials require exact authorized source text and an authorization reference in the approved strategy.")
        if content.category.lower() == "referral_campaigns" and not content.campaign_id:
            blocking.append("Referral campaign posts require an active campaign record.")
        prohibited = strategy.get("prohibited_claims") or []
        if isinstance(prohibited, list):
            lowered = text.lower()
            if any(isinstance(item, str) and item.strip() and item.lower() in lowered for item in prohibited):
                blocking.append("Contains wording listed as prohibited in the approved strategy.")
        if content.requires_fact_check or _CLAIM_PATTERN.search(text):
            warnings.append("Review factual claims before approval; the bot does not verify sources.")
        if len(content.body) > 2200:
            warnings.append("Long post: check readability on a phone screen.")
        normalized = _normalized(" ".join([content.hook, content.body]))
        duplicate_score = max(
            (SequenceMatcher(None, normalized, _normalized(summary)).ratio() for summary in recent_summaries),
            default=0.0,
        )
        if duplicate_score >= 0.82:
            blocking.append("This draft is very similar to a recent post; regenerate with a different angle.")
        elif duplicate_score >= 0.65:
            warnings.append("This draft resembles recent content; consider changing its opening or examples.")
        if not content.call_to_action:
            warnings.append("No call to action is included; this can be appropriate for informational posts.")
        approved_ctas = strategy.get("approved_ctas") or []
        if content.call_to_action and isinstance(approved_ctas, list) and approved_ctas:
            approved = {_normalized(str(item)) for item in approved_ctas if str(item).strip()}
            if _normalized(content.call_to_action) not in approved:
                blocking.append("The call to action is not an exact approved strategy option.")
        approved_contacts = strategy.get("approved_contact_details") or []
        if isinstance(approved_contacts, list):
            permitted_urls = {url.casefold().rstrip(".,)") for item in approved_contacts for url in _URL_PATTERN.findall(str(item))}
            if any(url.casefold().rstrip(".,)") not in permitted_urls for url in _URL_PATTERN.findall(text)):
                blocking.append("The draft contains a link that is not included in approved contact details.")
        notes = warnings + blocking
        return {
            "passed": not blocking,
            "blocked": bool(blocking),
            "blocking_issues": blocking,
            "warnings": warnings,
            "duplicate_similarity": round(duplicate_score, 3),
            "normalized_text_hash": normalized_content_hash(content),
            "quality_notes": notes,
        }


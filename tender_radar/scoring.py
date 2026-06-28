from __future__ import annotations

import re
from datetime import datetime

from tender_radar.models import CompanyProfile, MatchResult, Tender


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value.casefold()).strip()


def score_tender(
    tender: Tender,
    profile: CompanyProfile,
    *,
    now: datetime | None = None,
) -> MatchResult:
    now = now or datetime.now()
    text = normalize_text(tender.searchable_text)
    buyer = normalize_text(tender.buyer_name)
    reasons: list[str] = []
    score = 0

    matched_keywords = [
        keyword for keyword in profile.keywords if normalize_text(keyword) in text
    ]
    if matched_keywords:
        score += min(50, 15 * len(matched_keywords))
        reasons.append("keyword: " + ", ".join(matched_keywords[:5]))

    matched_categories = [
        code
        for code in profile.category_codes
        if any((line.category_code or "").startswith(code) for line in tender.bom_lines)
    ]
    if matched_categories:
        score += min(30, 15 * len(matched_categories))
        reasons.append("category: " + ", ".join(matched_categories[:5]))

    matched_buyers = [
        preferred for preferred in profile.preferred_buyers if normalize_text(preferred) in buyer
    ]
    if matched_buyers:
        score += 10
        reasons.append("preferred buyer: " + ", ".join(matched_buyers[:3]))

    negative_matches = [
        keyword for keyword in profile.negative_keywords if normalize_text(keyword) in text
    ]
    if negative_matches:
        score -= min(40, 20 * len(negative_matches))
        reasons.append("negative: " + ", ".join(negative_matches[:5]))

    if tender.end_date:
        days_left = (tender.end_date - now).days
        if days_left < profile.min_days_until_deadline:
            score -= 20
            reasons.append(f"deadline too close: {days_left} days")
        elif days_left >= 7:
            score += 10
            reasons.append(f"deadline: {days_left} days")

    return MatchResult(tender=tender, score=max(0, min(100, score)), reasons=tuple(reasons))


def rank_tenders(
    tenders: list[Tender],
    profile: CompanyProfile,
    *,
    min_score: int = 0,
) -> list[MatchResult]:
    results = [score_tender(tender, profile) for tender in tenders]
    return sorted(
        (result for result in results if result.score >= min_score),
        key=lambda result: result.score,
        reverse=True,
    )

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from tender_radar.models import CompanyProfile, Tender
from tender_radar.scoring import normalize_text


@dataclass(frozen=True)
class TenderRisk:
    level: str
    title: str
    detail: str


def analyze_tender_risks(tender: Tender, profile: CompanyProfile, *, now: datetime | None = None) -> list[TenderRisk]:
    now = now or datetime.now()
    text = normalize_text(tender.searchable_text)
    risks: list[TenderRisk] = []

    if tender.end_date:
        days_left = (tender.end_date - now).days
        if days_left < 3:
            risks.append(TenderRisk("high", "Deadline çox yaxındır", f"Təqdimetməyə təxminən {days_left} gün qalıb."))
        elif days_left < 7:
            risks.append(TenderRisk("medium", "Deadline yaxındır", f"Təqdimetməyə təxminən {days_left} gün qalıb."))

    if not tender.bom_lines:
        risks.append(TenderRisk("medium", "Detal məlumatı azdır", "BOM/detail maddələri tapılmadı; şərtlər toplusu ayrıca yoxlanmalıdır."))

    if any(word in text for word in ("təminat", "bank zəmanəti", "zəmanət")):
        risks.append(TenderRisk("medium", "Təminat tələbi ola bilər", "Şərtlər toplusunda təklifin təminatı/bank zəmanəti ayrıca yoxlanmalıdır."))

    if any(word in text for word in ("lisenziya", "sertifikat", "iso", "icazə")):
        risks.append(TenderRisk("medium", "Sertifikat/lisenziya riski", "Tələb olunan sertifikat və icazələr şirkət sənədləri ilə tutuşdurulmalıdır."))

    if any(keyword and normalize_text(keyword) in text for keyword in profile.negative_keywords):
        risks.append(TenderRisk("high", "Negative keyword var", "Tender mətnində profil üzrə uyğun olmayan sözlərdən biri var."))

    if len(tender.bom_lines) > 30:
        risks.append(TenderRisk("medium", "Çoxsaylı pozisiya", f"{len(tender.bom_lines)} satınalma maddəsi var; qiymət cədvəli diqqətlə hazırlanmalıdır."))

    if not risks:
        risks.append(TenderRisk("low", "Açıq risk tapılmadı", "Yenə də şərtlər toplusu, təminat və texniki tələblər portalda yoxlanmalıdır."))

    return risks


def format_risks(risks: list[TenderRisk]) -> str:
    return "\n".join(f"- {risk.level.upper()}: {risk.title} — {risk.detail}" for risk in risks)

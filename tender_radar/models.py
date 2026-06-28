from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


def parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


@dataclass(frozen=True)
class BomLine:
    id: int | None
    name: str
    description: str
    unit_of_measure: str | None = None
    quantity: float | int | None = None
    category_code: str | None = None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "BomLine":
        return cls(
            id=data.get("id"),
            name=data.get("name") or "",
            description=data.get("description") or "",
            unit_of_measure=data.get("unitOfMeasure"),
            quantity=data.get("quantity"),
            category_code=data.get("categoryCode"),
        )


@dataclass(frozen=True)
class Tender:
    event_id: int
    event_type: int | None
    event_status: int | None
    buyer_name: str
    title: str
    publish_date: datetime | None
    end_date: datetime | None
    document_view_type: int | None = None
    private_rfx_id: int | None = None
    bom_lines: tuple[BomLine, ...] = field(default_factory=tuple)

    @property
    def url(self) -> str:
        return f"https://etender.gov.az/main/competition/detail/{self.event_id}"

    @property
    def searchable_text(self) -> str:
        bom_text = " ".join(
            f"{line.name} {line.description} {line.category_code or ''}"
            for line in self.bom_lines
        )
        return f"{self.title} {self.buyer_name} {bom_text}"

    @classmethod
    def from_api(cls, data: dict[str, Any], bom_lines: list[BomLine] | None = None) -> "Tender":
        return cls(
            event_id=int(data["eventId"]),
            event_type=data.get("eventType"),
            event_status=data.get("eventStatus"),
            buyer_name=data.get("buyerOrganizationName") or "",
            title=data.get("eventName") or "",
            publish_date=parse_datetime(data.get("publishDate")),
            end_date=parse_datetime(data.get("endDate")),
            document_view_type=data.get("documentViewType"),
            private_rfx_id=data.get("privateRfxId"),
            bom_lines=tuple(bom_lines or []),
        )


@dataclass(frozen=True)
class CompanyProfile:
    name: str
    keywords: tuple[str, ...]
    negative_keywords: tuple[str, ...] = ()
    category_codes: tuple[str, ...] = ()
    preferred_buyers: tuple[str, ...] = ()
    min_days_until_deadline: int = 0
    voen: str | None = None
    contact_person: str | None = None
    contact_details: str | None = None
    bank_details: str | None = None
    experience_summary: str | None = None
    certificates: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CompanyProfile":
        return cls(
            name=data.get("name") or "Company",
            keywords=tuple(data.get("keywords") or ()),
            negative_keywords=tuple(data.get("negative_keywords") or ()),
            category_codes=tuple(str(code) for code in data.get("category_codes") or ()),
            preferred_buyers=tuple(data.get("preferred_buyers") or ()),
            min_days_until_deadline=int(data.get("min_days_until_deadline") or 0),
            voen=data.get("voen") or None,
            contact_person=data.get("contact_person") or None,
            contact_details=data.get("contact_details") or None,
            bank_details=data.get("bank_details") or None,
            experience_summary=data.get("experience_summary") or None,
            certificates=tuple(data.get("certificates") or ()),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "keywords": list(self.keywords),
            "negative_keywords": list(self.negative_keywords),
            "category_codes": list(self.category_codes),
            "preferred_buyers": list(self.preferred_buyers),
            "min_days_until_deadline": self.min_days_until_deadline,
            "voen": self.voen,
            "contact_person": self.contact_person,
            "contact_details": self.contact_details,
            "bank_details": self.bank_details,
            "experience_summary": self.experience_summary,
            "certificates": list(self.certificates),
        }


@dataclass(frozen=True)
class MatchResult:
    tender: Tender
    score: int
    reasons: tuple[str, ...]

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from tender_radar.models import BomLine, Tender


class EtenderApiError(RuntimeError):
    """Raised when etender.gov.az returns an unexpected response."""


@dataclass(frozen=True)
class EtenderClient:
    base_url: str = "https://etender.gov.az/api"
    timeout_seconds: int = 20
    user_agent: str = "TenderRadarMVP/0.1 (+https://etender.gov.az public data)"
    retry_count: int = 2
    retry_sleep_seconds: float = 0.5

    def list_events(
        self,
        *,
        page_size: int = 15,
        page_number: int = 1,
        event_status: int = 1,
        event_type: int | None = None,
        keyword: str | None = None,
        is_archived: bool = False,
    ) -> list[Tender]:
        params: dict[str, Any] = {
            "EventType": "" if event_type is None else event_type,
            "PageSize": page_size,
            "PageNumber": page_number,
            "EventStatus": event_status,
            "IsArchived": str(is_archived).lower(),
        }
        if keyword and len(keyword.strip()) >= 3:
            params["Keyword"] = keyword.strip()

        data = self._get_json("/events", params)
        items = data.get("items")
        if not isinstance(items, list):
            raise EtenderApiError("Expected 'items' list in /events response")
        return [Tender.from_api(item) for item in items]

    def count_events(
        self,
        *,
        event_status: int = 1,
        event_type: int | None = None,
        is_archived: bool = False,
    ) -> int:
        params = {
            "EventType": "" if event_type is None else event_type,
            "PageSize": 1,
            "PageNumber": 1,
            "EventStatus": event_status,
            "IsArchived": str(is_archived).lower(),
        }
        data = self._get_json("/events/count", params)
        if isinstance(data, int):
            return data
        raise EtenderApiError(f"Expected integer count, got {type(data).__name__}")

    def get_bom_lines(
        self,
        event_id: int,
        *,
        page_size: int = 100,
        page_number: int = 1,
    ) -> list[BomLine]:
        data = self._get_json(
            f"/events/{event_id}/bomLines",
            {"PageSize": page_size, "PageNumber": page_number},
        )
        items = data.get("items")
        if not isinstance(items, list):
            raise EtenderApiError("Expected 'items' list in bomLines response")
        return [BomLine.from_api(item) for item in items]

    def hydrate_tender(self, tender: Tender, *, bom_page_size: int = 100) -> Tender:
        bom_lines = self.get_bom_lines(tender.event_id, page_size=bom_page_size)
        return Tender.from_api(
            {
                "eventId": tender.event_id,
                "eventType": tender.event_type,
                "eventStatus": tender.event_status,
                "buyerOrganizationName": tender.buyer_name,
                "eventName": tender.title,
                "publishDate": tender.publish_date.isoformat() if tender.publish_date else None,
                "endDate": tender.end_date.isoformat() if tender.end_date else None,
                "documentViewType": tender.document_view_type,
                "privateRfxId": tender.private_rfx_id,
            },
            bom_lines=bom_lines,
        )

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = f"?{urlencode(params)}" if params else ""
        url = f"{self.base_url.rstrip('/')}{path}{query}"
        last_error: Exception | None = None

        for attempt in range(self.retry_count + 1):
            try:
                request = Request(url, headers={"User-Agent": self.user_agent})
                with urlopen(request, timeout=self.timeout_seconds) as response:
                    if response.status >= 400:
                        raise EtenderApiError(f"HTTP {response.status} for {url}")
                    return json.loads(response.read().decode("utf-8"))
            except Exception as exc:  # noqa: BLE001 - converted to actionable API error below.
                last_error = exc
                if attempt < self.retry_count:
                    time.sleep(self.retry_sleep_seconds)

        raise EtenderApiError(f"Failed GET {url}: {last_error}") from last_error

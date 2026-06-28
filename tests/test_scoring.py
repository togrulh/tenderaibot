from __future__ import annotations

from datetime import datetime
import unittest

from tender_radar.models import BomLine, CompanyProfile, Tender
from tender_radar.scoring import score_tender


def make_tender(**overrides: object) -> Tender:
    base = {
        "event_id": 1,
        "event_type": 4,
        "event_status": 1,
        "buyer_name": "Digital Agency",
        "title": "Proqram təminatı və server avadanlığı",
        "publish_date": datetime(2026, 6, 1),
        "end_date": datetime(2026, 6, 20),
        "bom_lines": (
            BomLine(
                id=10,
                name="Server",
                description="Data center server",
                category_code="43211501",
            ),
        ),
    }
    base.update(overrides)
    return Tender(**base)


class ScoringTest(unittest.TestCase):
    def test_score_rewards_keywords_categories_and_deadline(self) -> None:
        profile = CompanyProfile(
            name="IT",
            keywords=("proqram təminatı", "server"),
            category_codes=("4321",),
            min_days_until_deadline=3,
        )

        result = score_tender(make_tender(), profile, now=datetime(2026, 6, 10))

        self.assertEqual(result.score, 55)
        self.assertTrue(any(reason.startswith("keyword:") for reason in result.reasons))
        self.assertTrue(any(reason.startswith("category:") for reason in result.reasons))

    def test_score_penalizes_negative_keywords_and_close_deadline(self) -> None:
        profile = CompanyProfile(
            name="IT",
            keywords=("server",),
            negative_keywords=("tikinti",),
            min_days_until_deadline=5,
        )
        tender = make_tender(
            title="Server otağı üçün tikinti işləri",
            end_date=datetime(2026, 6, 12),
        )

        result = score_tender(tender, profile, now=datetime(2026, 6, 10))

        self.assertEqual(result.score, 0)
        self.assertTrue(any(reason.startswith("negative:") for reason in result.reasons))
        self.assertTrue(any(reason.startswith("deadline too close:") for reason in result.reasons))


if __name__ == "__main__":
    unittest.main()

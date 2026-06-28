from __future__ import annotations

import json
from pathlib import Path

from tender_radar.models import CompanyProfile


DEFAULT_PROFILE = CompanyProfile(
    name="Example IT Services Company",
    keywords=(
        "proqram təminatı",
        "veb sayt",
        "informasiya sistemi",
        "server",
        "kompüter",
        "texniki dəstək",
    ),
    negative_keywords=("tikinti", "ərzaq", "geyim"),
    category_codes=("4323", "8111"),
    preferred_buyers=(),
    min_days_until_deadline=3,
)


def load_profile(path: str | Path) -> CompanyProfile:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return CompanyProfile.from_dict(data)


def save_profile(profile: CompanyProfile, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(profile.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

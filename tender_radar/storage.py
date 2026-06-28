from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from tender_radar.models import CompanyProfile


ONBOARDING_COMPLETE = "complete"
PIPELINE_STATUSES = {
    "new": "Yeni",
    "reviewing": "Baxılır",
    "preparing": "Müraciət hazırlanır",
    "submitted": "Təqdim edildi",
    "won": "Qazanıldı",
    "lost": "Uduzuldu",
}


@dataclass(frozen=True)
class StoredUser:
    chat_id: int
    onboarding_state: str
    profile: CompanyProfile | None
    min_score: int
    alert_enabled: bool

    @property
    def is_complete(self) -> bool:
        return self.onboarding_state == ONBOARDING_COMPLETE and self.profile is not None


@dataclass(frozen=True)
class SavedTender:
    chat_id: int
    event_id: int
    title: str
    buyer_name: str
    url: str
    score: int
    status: str
    created_at: str
    updated_at: str


class TenderRadarStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _init_db(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    chat_id INTEGER PRIMARY KEY,
                    onboarding_state TEXT NOT NULL,
                    draft_json TEXT NOT NULL DEFAULT '{}',
                    profile_json TEXT,
                    min_score INTEGER NOT NULL DEFAULT 35,
                    alert_enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_tenders (
                    chat_id INTEGER NOT NULL,
                    event_id INTEGER NOT NULL,
                    first_seen_at TEXT NOT NULL,
                    last_score INTEGER NOT NULL,
                    PRIMARY KEY (chat_id, event_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS user_context (
                    chat_id INTEGER NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (chat_id, key)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS saved_tenders (
                    chat_id INTEGER NOT NULL,
                    event_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    buyer_name TEXT NOT NULL,
                    url TEXT NOT NULL,
                    score INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (chat_id, event_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS tender_proofs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    event_id INTEGER NOT NULL,
                    file_id TEXT NOT NULL,
                    file_name TEXT,
                    file_type TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def get_user(self, chat_id: int) -> StoredUser | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM users WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
        if row is None:
            return None
        profile = None
        if row["profile_json"]:
            profile = CompanyProfile.from_dict(json.loads(row["profile_json"]))
        return StoredUser(
            chat_id=int(row["chat_id"]),
            onboarding_state=row["onboarding_state"],
            profile=profile,
            min_score=int(row["min_score"]),
            alert_enabled=bool(row["alert_enabled"]),
        )

    def list_alert_users(self) -> list[StoredUser]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM users
                WHERE onboarding_state = ? AND profile_json IS NOT NULL AND alert_enabled = 1
                """,
                (ONBOARDING_COMPLETE,),
            ).fetchall()
        users: list[StoredUser] = []
        for row in rows:
            users.append(
                StoredUser(
                    chat_id=int(row["chat_id"]),
                    onboarding_state=row["onboarding_state"],
                    profile=CompanyProfile.from_dict(json.loads(row["profile_json"])),
                    min_score=int(row["min_score"]),
                    alert_enabled=bool(row["alert_enabled"]),
                )
            )
        return users

    def start_onboarding(self, chat_id: int) -> None:
        now = _now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO users (
                    chat_id, onboarding_state, draft_json, profile_json,
                    min_score, alert_enabled, created_at, updated_at
                )
                VALUES (?, 'company_name', '{}', NULL, 35, 1, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    onboarding_state = 'company_name',
                    draft_json = '{}',
                    profile_json = NULL,
                    min_score = 35,
                    alert_enabled = 1,
                    updated_at = excluded.updated_at
                """,
                (chat_id, now, now),
            )

    def cancel_onboarding(self, chat_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM users WHERE chat_id = ? AND onboarding_state != ?",
                (chat_id, ONBOARDING_COMPLETE),
            )

    def get_draft(self, chat_id: int) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT draft_json FROM users WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
        if row is None:
            return {}
        return json.loads(row["draft_json"])

    def update_draft(self, chat_id: int, *, state: str, draft: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE users
                SET onboarding_state = ?, draft_json = ?, updated_at = ?
                WHERE chat_id = ?
                """,
                (state, json.dumps(draft, ensure_ascii=False), _now(), chat_id),
            )

    def complete_onboarding(
        self,
        chat_id: int,
        *,
        profile: CompanyProfile,
        min_score: int,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE users
                SET onboarding_state = ?,
                    profile_json = ?,
                    draft_json = '{}',
                    min_score = ?,
                    alert_enabled = 1,
                    updated_at = ?
                WHERE chat_id = ?
                """,
                (
                    ONBOARDING_COMPLETE,
                    json.dumps(profile.to_dict(), ensure_ascii=False),
                    min_score,
                    _now(),
                    chat_id,
                ),
            )

    def set_alert_enabled(self, chat_id: int, enabled: bool) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE users SET alert_enabled = ?, updated_at = ? WHERE chat_id = ?",
                (1 if enabled else 0, _now(), chat_id),
            )

    def set_profile_keywords(self, chat_id: int, keywords: list[str]) -> None:
        user = self.get_user(chat_id)
        if not user or not user.profile:
            return
        profile = CompanyProfile(
            name=user.profile.name,
            keywords=tuple(keywords),
            negative_keywords=user.profile.negative_keywords,
            category_codes=user.profile.category_codes,
            preferred_buyers=user.profile.preferred_buyers,
            min_days_until_deadline=user.profile.min_days_until_deadline,
            voen=user.profile.voen,
            contact_person=user.profile.contact_person,
            contact_details=user.profile.contact_details,
            bank_details=user.profile.bank_details,
            experience_summary=user.profile.experience_summary,
            certificates=user.profile.certificates,
        )
        with self._connect() as connection:
            connection.execute(
                "UPDATE users SET profile_json = ?, updated_at = ? WHERE chat_id = ?",
                (json.dumps(profile.to_dict(), ensure_ascii=False), _now(), chat_id),
            )

    def is_seen(self, chat_id: int, event_id: int) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM seen_tenders WHERE chat_id = ? AND event_id = ?",
                (chat_id, event_id),
            ).fetchone()
        return row is not None

    def mark_seen(self, chat_id: int, event_id: int, score: int) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO seen_tenders (chat_id, event_id, first_seen_at, last_score)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id, event_id) DO UPDATE SET last_score = excluded.last_score
                """,
                (chat_id, event_id, _now(), score),
            )

    def set_context(self, chat_id: int, key: str, value: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO user_context (chat_id, key, value, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id, key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (chat_id, key, value, _now()),
            )

    def get_context(self, chat_id: int, key: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM user_context WHERE chat_id = ? AND key = ?",
                (chat_id, key),
            ).fetchone()
        return None if row is None else str(row["value"])

    def save_tender(
        self,
        chat_id: int,
        *,
        event_id: int,
        title: str,
        buyer_name: str,
        url: str,
        score: int,
        status: str = "new",
    ) -> None:
        if status not in PIPELINE_STATUSES:
            raise ValueError(f"Unknown pipeline status: {status}")
        now = _now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO saved_tenders (
                    chat_id, event_id, title, buyer_name, url, score, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, event_id) DO UPDATE SET
                    title = excluded.title,
                    buyer_name = excluded.buyer_name,
                    url = excluded.url,
                    score = excluded.score,
                    updated_at = excluded.updated_at
                """,
                (chat_id, event_id, title, buyer_name, url, score, status, now, now),
            )

    def update_tender_status(self, chat_id: int, event_id: int, status: str) -> bool:
        if status not in PIPELINE_STATUSES:
            raise ValueError(f"Unknown pipeline status: {status}")
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE saved_tenders
                SET status = ?, updated_at = ?
                WHERE chat_id = ? AND event_id = ?
                """,
                (status, _now(), chat_id, event_id),
            )
        return cursor.rowcount > 0

    def list_saved_tenders(self, chat_id: int, *, limit: int = 20) -> list[SavedTender]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM saved_tenders
                WHERE chat_id = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (chat_id, limit),
            ).fetchall()
        return [
            SavedTender(
                chat_id=int(row["chat_id"]),
                event_id=int(row["event_id"]),
                title=row["title"],
                buyer_name=row["buyer_name"],
                url=row["url"],
                score=int(row["score"]),
                status=row["status"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]

    def get_saved_tender(self, chat_id: int, event_id: int) -> SavedTender | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM saved_tenders WHERE chat_id = ? AND event_id = ?",
                (chat_id, event_id),
            ).fetchone()
        if row is None:
            return None
        return SavedTender(
            chat_id=int(row["chat_id"]),
            event_id=int(row["event_id"]),
            title=row["title"],
            buyer_name=row["buyer_name"],
            url=row["url"],
            score=int(row["score"]),
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def add_proof(
        self,
        chat_id: int,
        *,
        event_id: int,
        file_id: str,
        file_name: str | None,
        file_type: str,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO tender_proofs (chat_id, event_id, file_id, file_name, file_type, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (chat_id, event_id, file_id, file_name, file_type, _now()),
            )

    def count_proofs(self, chat_id: int, event_id: int) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM tender_proofs WHERE chat_id = ? AND event_id = ?",
                (chat_id, event_id),
            ).fetchone()
        return int(row["count"]) if row else 0


def parse_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")

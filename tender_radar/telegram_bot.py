from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from tender_radar.application_pack import build_application_docx, build_application_pack
from tender_radar.category_suggester import format_suggestions, suggest_categories
from tender_radar.etender import EtenderClient
from tender_radar.models import CompanyProfile
from tender_radar.profile_io import DEFAULT_PROFILE, load_profile
from tender_radar.risk import analyze_tender_risks, format_risks
from tender_radar.scoring import rank_tenders
from tender_radar.storage import ONBOARDING_COMPLETE, PIPELINE_STATUSES, TenderRadarStore, parse_csv

LOGGER = logging.getLogger(__name__)


class TelegramBotError(RuntimeError):
    """Raised when Telegram Bot API returns an unexpected response."""


@dataclass(frozen=True)
class TelegramClient:
    token: str
    timeout_seconds: int = 30

    @property
    def base_url(self) -> str:
        return f"https://api.telegram.org/bot{self.token}"

    def get_updates(self, *, offset: int | None = None, timeout: int = 25) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"timeout": timeout}
        if offset is not None:
            params["offset"] = offset
        data = self._post_json("getUpdates", params, timeout_seconds=timeout + 10)
        result = data.get("result")
        if not isinstance(result, list):
            raise TelegramBotError("Expected update list from getUpdates")
        return result

    def get_me(self) -> dict[str, Any]:
        data = self._post_json("getMe", {})
        result = data.get("result")
        if not isinstance(result, dict):
            raise TelegramBotError("Expected bot profile from getMe")
        return result

    def delete_webhook(self) -> None:
        self._post_json("deleteWebhook", {"drop_pending_updates": False})

    def set_my_commands(self) -> None:
        self._post_json(
            "setMyCommands",
            {
                "commands": json.dumps(
                    [
                        {"command": "register", "description": "Profili yenidən yarat"},
                        {"command": "profile", "description": "Şirkət profilini göstər"},
                        {"command": "matches", "description": "Uyğun tenderləri göstər"},
                        {"command": "prepare", "description": "Tender müraciət checklist-i hazırla"},
                        {"command": "risk", "description": "Tender risklərini yoxla"},
                        {"command": "save", "description": "Tenderi pipeline-a əlavə et"},
                        {"command": "pipeline", "description": "Tender pipeline-ını göstər"},
                        {"command": "status", "description": "Tender statusunu dəyiş"},
                        {"command": "preparing", "description": "Son tender: müraciət hazırlanır"},
                        {"command": "submitted", "description": "Son tender: təqdim edildi"},
                        {"command": "review", "description": "Tender üçün next-step review"},
                        {"command": "set_keywords", "description": "Açar sözləri yenilə"},
                        {"command": "alerts_on", "description": "Avtomatik alertləri aktiv et"},
                        {"command": "alerts_off", "description": "Avtomatik alertləri dayandır"},
                        {"command": "commands", "description": "Komandalar siyahısı"},
                        {"command": "help", "description": "Komandalar siyahısı"},
                    ]
                )
            },
        )

    def send_message(self, chat_id: int, text: str) -> None:
        self._post_json(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": text[:4096],
                "disable_web_page_preview": True,
            },
        )

    def send_document(self, chat_id: int, path: str | Path, caption: str | None = None) -> None:
        file_path = Path(path)
        boundary = f"----TenderRadarBoundary{int(time.time() * 1000)}"
        parts: list[bytes] = []

        def add_field(name: str, value: str) -> None:
            parts.append(f"--{boundary}\r\n".encode("utf-8"))
            parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
            parts.append(value.encode("utf-8"))
            parts.append(b"\r\n")

        add_field("chat_id", str(chat_id))
        if caption:
            add_field("caption", caption[:1024])

        parts.append(f"--{boundary}\r\n".encode("utf-8"))
        parts.append(
            (
                f'Content-Disposition: form-data; name="document"; filename="{file_path.name}"\r\n'
                "Content-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n"
            ).encode("utf-8")
        )
        parts.append(file_path.read_bytes())
        parts.append(b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)
        request = Request(
            f"{self.base_url}/sendDocument",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with urlopen(request, timeout=self.timeout_seconds) as response:
            data = json.loads(response.read().decode("utf-8"))
        if not data.get("ok"):
            raise TelegramBotError("Telegram API call failed: sendDocument")

    def _post_json(
        self,
        method: str,
        payload: dict[str, Any],
        *,
        timeout_seconds: int | None = None,
    ) -> dict[str, Any]:
        body = urlencode(payload).encode("utf-8")
        request = Request(
            f"{self.base_url}/{method}",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urlopen(request, timeout=timeout_seconds or self.timeout_seconds) as response:
            data = json.loads(response.read().decode("utf-8"))
        if not data.get("ok"):
            raise TelegramBotError(f"Telegram API call failed: {method}")
        return data


@dataclass
class TenderRadarBot:
    telegram: TelegramClient
    etender: EtenderClient
    store: TenderRadarStore | None = None
    profile_path: str | None = None
    default_limit: int = 50
    default_min_score: int = 35
    alert_interval_seconds: int = 900
    alert_limit: int = 100
    application_output_dir: str = "work/application_packs"

    def run_forever(self) -> None:
        self.telegram.delete_webhook()
        self.telegram.set_my_commands()
        me = self.telegram.get_me()
        LOGGER.info("Connected to Telegram bot @%s", me.get("username", "unknown"))
        offset: int | None = None
        last_alert_check = 0.0
        LOGGER.info("Tender Radar Telegram bot started")
        while True:
            try:
                now = time.monotonic()
                if self.store and now - last_alert_check >= self.alert_interval_seconds:
                    last_alert_check = now
                    self.send_alerts_once()
                updates = self.telegram.get_updates(offset=offset)
                for update in updates:
                    offset = int(update["update_id"]) + 1
                    LOGGER.info("Received update %s", update["update_id"])
                    try:
                        self.handle_update(update)
                    except Exception:
                        LOGGER.exception("Failed to handle update %s", update["update_id"])
                        chat_id = self._chat_id_from_update(update)
                        if chat_id is not None:
                            self.telegram.send_message(
                                chat_id,
                                "Xəta baş verdi. Zəhmət olmasa bir az sonra yenidən yoxlayın.",
                            )
            except Exception:
                LOGGER.exception("Telegram polling failed")
                time.sleep(3)

    def _chat_id_from_update(self, update: dict[str, Any]) -> int | None:
        message = update.get("message") or update.get("edited_message")
        if not isinstance(message, dict):
            return None
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        return chat_id if isinstance(chat_id, int) else None

    def handle_update(self, update: dict[str, Any]) -> None:
        message = update.get("message") or update.get("edited_message")
        if not isinstance(message, dict):
            return
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        text = (message.get("text") or "").strip()
        if not isinstance(chat_id, int):
            return

        if not text and self._maybe_handle_proof_upload(chat_id, message):
            return
        if not text:
            return

        command = text.split()[0].split("@", 1)[0].lower()
        LOGGER.info("Handling chat_id=%s command=%s text=%r", chat_id, command, text)

        if command == "/start":
            self._handle_start(chat_id)
            LOGGER.info("Handled start for chat_id=%s", chat_id)
        elif command in {"/help", "/commands"}:
            self.telegram.send_message(chat_id, HELP_TEXT)
            LOGGER.info("Sent help to chat_id=%s", chat_id)
        elif command == "/register":
            self._start_onboarding(chat_id)
            LOGGER.info("Started onboarding for chat_id=%s", chat_id)
        elif command == "/cancel":
            if self.store:
                self.store.cancel_onboarding(chat_id)
            self.telegram.send_message(chat_id, "Əməliyyat dayandırıldı. Yenidən başlamaq üçün /register yazın.")
        elif command == "/profile":
            self.telegram.send_message(chat_id, self._profile_text(chat_id))
            LOGGER.info("Sent profile to chat_id=%s", chat_id)
        elif command == "/matches":
            if self._is_onboarding_incomplete(chat_id):
                self.telegram.send_message(chat_id, self._onboarding_status_text(chat_id))
                return
            self.telegram.send_message(chat_id, "Tenderlər yoxlanılır...")
            self.telegram.send_message(chat_id, self._matches_text(chat_id, text))
            LOGGER.info("Sent matches to chat_id=%s", chat_id)
        elif command == "/prepare":
            if self._is_onboarding_incomplete(chat_id):
                self.telegram.send_message(chat_id, self._onboarding_status_text(chat_id))
                return
            self._send_prepare_docx(chat_id, text)
            LOGGER.info("Sent prepare pack to chat_id=%s", chat_id)
        elif command == "/risk":
            self.telegram.send_message(chat_id, self._risk_text(chat_id, text))
        elif command == "/review":
            self.telegram.send_message(chat_id, self._review_text(chat_id, text))
        elif command == "/save":
            self.telegram.send_message(chat_id, self._save_tender_text(chat_id, text))
        elif command == "/pipeline":
            self.telegram.send_message(chat_id, self._pipeline_text(chat_id))
        elif command == "/status":
            self.telegram.send_message(chat_id, self._status_text(chat_id, text))
            LOGGER.info("Sent status response to chat_id=%s", chat_id)
        elif command in {"/new", "/reviewing", "/preparing", "/submitted", "/won", "/lost"}:
            if command == "/submitted":
                self.telegram.send_message(chat_id, self._start_submission_proof(chat_id, text))
            else:
                self.telegram.send_message(chat_id, self._status_text(chat_id, f"/status {command.removeprefix('/')}"))
            LOGGER.info("Sent status shortcut response to chat_id=%s", chat_id)
        elif command == "/alerts_on":
            self._set_alerts(chat_id, True)
        elif command == "/alerts_off":
            self._set_alerts(chat_id, False)
        elif command == "/set_keywords":
            self._set_keywords(chat_id, text)
        else:
            if self._maybe_handle_onboarding(chat_id, text):
                return
            self.telegram.send_message(chat_id, "Tanınmayan komanda. /help yazın.")
            LOGGER.info("Sent unknown-command reply to chat_id=%s", chat_id)

    def _maybe_handle_proof_upload(self, chat_id: int, message: dict[str, Any]) -> bool:
        if not self.store:
            return False
        pending_event_id = self.store.get_context(chat_id, "pending_proof_event_id")
        if not pending_event_id or not pending_event_id.isdigit():
            return False

        file_id = None
        file_name = None
        file_type = None
        if isinstance(message.get("document"), dict):
            document = message["document"]
            file_id = document.get("file_id")
            file_name = document.get("file_name")
            file_type = "document"
        elif isinstance(message.get("photo"), list) and message["photo"]:
            photo = message["photo"][-1]
            file_id = photo.get("file_id")
            file_type = "photo"

        if not file_id:
            return False

        event_id = int(pending_event_id)
        self.store.add_proof(
            chat_id,
            event_id=event_id,
            file_id=file_id,
            file_name=file_name,
            file_type=file_type or "unknown",
        )
        self.store.update_tender_status(chat_id, event_id, "submitted")
        self.store.set_context(chat_id, "pending_proof_event_id", "")
        proof_count = self.store.count_proofs(chat_id, event_id)
        self.telegram.send_message(
            chat_id,
            f"#{event_id} üçün təqdimat sübutu saxlandı. Status: Təqdim edildi. Proof sayı: {proof_count}",
        )
        return True

    def _handle_start(self, chat_id: int) -> None:
        user = self.store.get_user(chat_id) if self.store else None
        if user and user.is_complete:
            self.telegram.send_message(
                chat_id,
                "Tender Radar bot-a xoş gəlmisiniz.\n\n"
                "Profiliniz aktivdir.\n\n"
                + HELP_TEXT,
            )
            return
        if user and not user.is_complete:
            self.telegram.send_message(
                chat_id,
                "Tender Radar bot-a xoş gəlmisiniz.\n\n"
                + HELP_TEXT
                + "\n\n"
                + self._onboarding_status_text(chat_id),
            )
            return
        self.telegram.send_message(
            chat_id,
            (
                "Tender Radar bot-a xoş gəlmisiniz.\n\n"
                "Bu bot şirkət profilinizə uyğun dövlət tenderlərini tapır, skorlayır "
                "və uyğun tenderlər üçün alert göndərir.\n\n"
                + HELP_TEXT
            ),
        )
        self._start_onboarding(chat_id)

    def _start_onboarding(self, chat_id: int) -> None:
        if not self.store:
            self.telegram.send_message(chat_id, HELP_TEXT)
            return
        self.store.start_onboarding(chat_id)
        self.telegram.send_message(
            chat_id,
            (
                "Tender Radar qeydiyyatına başlayaq.\n\n"
                "Sizdən 11 məlumat soruşacağam:\n"
                "1. Şirkət adı\n"
                "2. Fəaliyyət açar sözləri\n"
                "3. Uyğun olmayan tender sözləri\n"
                "4. CPV/kategoriya kodları\n"
                "5. Minimum uyğunluq skoru\n\n"
                "Sonra sənəd paketi üçün:\n"
                "6. VÖEN\n"
                "7. Əlaqə şəxs\n"
                "8. Telefon/email\n"
                "9. Bank məlumatı\n"
                "10. Oxşar təcrübə\n"
                "11. Sertifikat/lisenziyalar\n\n"
                "Nümunə doldurma:\n"
                "Şirkət: ABC Technologies MMC\n"
                "Keywords: proqram təminatı, server, texniki dəstək\n"
                "Negative: tikinti, ərzaq, geyim\n"
                "Categories: 4323, 8111\n"
                "Min score: 35\n\n"
                "İndi 1/5: Şirkətinizin adını yazın.\n"
                "Məsələn: ABC Technologies MMC"
            ),
        )

    def _maybe_handle_onboarding(self, chat_id: int, text: str) -> bool:
        if not self.store:
            return False
        user = self.store.get_user(chat_id)
        if not user or user.onboarding_state == ONBOARDING_COMPLETE:
            return False

        draft = self.store.get_draft(chat_id)
        state = user.onboarding_state
        if state == "company_name":
            draft["name"] = text.strip()
            self.store.update_draft(chat_id, state="keywords", draft=draft)
            self.telegram.send_message(
                chat_id,
                (
                    "2/5 Əsas fəaliyyət açar sözlərini vergüllə yazın.\n"
                    "Qısa söz və ifadələr yazın, uzun cümlə yox.\n"
                    "Məsələn: yol texnikası, ehtiyat hissələri, ekoloji layihələr, inşaat işləri"
                ),
            )
            return True

        if state == "keywords":
            keywords = parse_csv(text)
            if not keywords:
                self.telegram.send_message(chat_id, "Ən azı bir açar söz yazın.")
                return True
            draft["keywords"] = keywords
            self.store.update_draft(chat_id, state="negative_keywords", draft=draft)
            self.telegram.send_message(
                chat_id,
                (
                    "3/5 Uyğun olmayan tender sözlərini yazın.\n"
                    "Bunlar çıxarılsın və ya skor azalsın istədiyiniz mövzulardır.\n"
                    "Məsələn: ərzaq, geyim, mebel\n"
                    "Yoxdursa: yox"
                ),
            )
            return True

        if state == "negative_keywords":
            draft["negative_keywords"] = [] if text.casefold().strip() == "yox" else parse_csv(text)
            suggestions = suggest_categories(
                " ".join(
                    [
                        draft.get("name", ""),
                        " ".join(draft.get("keywords", [])),
                    ]
                )
            )
            draft["category_suggestions"] = [
                {"code": suggestion.code, "title": suggestion.title}
                for suggestion in suggestions
            ]
            self.store.update_draft(chat_id, state="category_codes", draft=draft)
            if suggestions:
                self.telegram.send_message(
                    chat_id,
                    (
                        "4/5 Fəaliyyətinizə görə bu kategoriya təkliflərini tapdım:\n\n"
                        f"{format_suggestions(suggestions)}\n\n"
                        "Uyğun olan nömrələri yazın. Məsələn: 1,3\n"
                        "Hamısını qəbul etmək üçün: hamısı\n"
                        "Heç biri uyğun deyilsə: yox\n"
                        "Kodları özünüz yazmaq istəyirsinizsə: 4323, 8111"
                    ),
                )
            else:
                self.telegram.send_message(
                    chat_id,
                    (
                        "4/5 Avtomatik kategoriya tapa bilmədim.\n"
                        "CPV/kategoriya kodlarını bilirsinizsə yazın. Məsələn: 4323, 8111\n"
                        "Bilmirsinizsə: yox"
                    ),
                )
            return True

        if state == "category_codes":
            draft["category_codes"] = self._parse_category_selection(text, draft)
            self.store.update_draft(chat_id, state="min_score", draft=draft)
            self.telegram.send_message(
                chat_id,
                (
                    "5/5 Minimum uyğunluq skorunu yazın.\n"
                    "Sadəcə rəqəm yazın. Komanda yazmayın.\n"
                    "Tövsiyə: 35"
                ),
            )
            return True

        if state == "min_score":
            if not text.strip().isdigit():
                self.telegram.send_message(chat_id, "Skoru rəqəm kimi yazın. Məsələn: 35")
                return True
            min_score = max(0, min(100, int(text.strip())))
            draft["min_score"] = min_score
            self.store.update_draft(chat_id, state="voen", draft=draft)
            self.telegram.send_message(
                chat_id,
                (
                    "6/11 Şirkətin VÖEN-ni yazın.\n"
                    "Məsələn: 1234567891\n"
                    "İndi bilmirsinizsə: yox"
                ),
            )
            return True

        if state == "voen":
            draft["voen"] = None if self._is_no_answer(text) else text.strip()
            self.store.update_draft(chat_id, state="contact_person", draft=draft)
            self.telegram.send_message(
                chat_id,
                (
                    "7/11 Tender sənədlərində göstəriləcək əlaqə şəxsi yazın.\n"
                    "Məsələn: Togrul Huseynov, Satış direktoru\n"
                    "İndi bilmirsinizsə: yox"
                ),
            )
            return True

        if state == "contact_person":
            draft["contact_person"] = None if self._is_no_answer(text) else text.strip()
            self.store.update_draft(chat_id, state="contact_details", draft=draft)
            self.telegram.send_message(
                chat_id,
                (
                    "8/11 Telefon və email yazın.\n"
                    "Məsələn: +994 50 000 00 00, tender@company.az\n"
                    "İndi bilmirsinizsə: yox"
                ),
            )
            return True

        if state == "contact_details":
            draft["contact_details"] = None if self._is_no_answer(text) else text.strip()
            self.store.update_draft(chat_id, state="bank_details", draft=draft)
            self.telegram.send_message(
                chat_id,
                (
                    "9/11 Bank məlumatını yazın.\n"
                    "Məsələn: Bank adı, hesab/IBAN, kod, müxbir hesab\n"
                    "İndi əlavə etmək istəmirsinizsə: yox"
                ),
            )
            return True

        if state == "bank_details":
            draft["bank_details"] = None if self._is_no_answer(text) else text.strip()
            self.store.update_draft(chat_id, state="experience_summary", draft=draft)
            self.telegram.send_message(
                chat_id,
                (
                    "10/11 Oxşar təcrübəni qısa yazın.\n"
                    "Məsələn: 2023-2025-də 12 dövlət və özəl layihə üzrə server və ehtiyat hissələri təchizatı.\n"
                    "Yoxdursa: yox"
                ),
            )
            return True

        if state == "experience_summary":
            draft["experience_summary"] = None if self._is_no_answer(text) else text.strip()
            self.store.update_draft(chat_id, state="certificates", draft=draft)
            self.telegram.send_message(
                chat_id,
                (
                    "11/11 Sertifikat/lisenziyaları vergüllə yazın.\n"
                    "Məsələn: ISO 9001, rəsmi distributor məktubu, servis sertifikatı\n"
                    "Yoxdursa: yox"
                ),
            )
            return True

        if state == "certificates":
            draft["certificates"] = [] if self._is_no_answer(text) else parse_csv(text)
            profile = CompanyProfile(
                name=draft.get("name") or "Company",
                keywords=tuple(draft.get("keywords") or ()),
                negative_keywords=tuple(draft.get("negative_keywords") or ()),
                category_codes=tuple(draft.get("category_codes") or ()),
                min_days_until_deadline=3,
                voen=draft.get("voen"),
                contact_person=draft.get("contact_person"),
                contact_details=draft.get("contact_details"),
                bank_details=draft.get("bank_details"),
                experience_summary=draft.get("experience_summary"),
                certificates=tuple(draft.get("certificates") or ()),
            )
            min_score = int(draft.get("min_score") or self.default_min_score)
            self.store.complete_onboarding(chat_id, profile=profile, min_score=min_score)
            self.telegram.send_message(
                chat_id,
                (
                    "Qeydiyyat tamamlandı. Avtomatik alert aktivdir.\n\n"
                    + self._profile_text(chat_id)
                    + "\n\nCari uyğun tenderləri yoxlayıram..."
                ),
            )
            onboarding_limit = max(self.default_limit, 50)
            self.telegram.send_message(chat_id, self._matches_text(chat_id, f"/matches {onboarding_limit} {min_score}", mark_seen=True))
            return True

        return False

    def _profile_text(self, chat_id: int) -> str:
        if self._is_onboarding_incomplete(chat_id):
            return self._onboarding_status_text(chat_id)
        profile, min_score, alert_enabled = self._load_profile_for_chat(chat_id)
        return (
            f"Profile: {profile.name}\n"
            f"Keywords: {', '.join(profile.keywords) or 'n/a'}\n"
            f"Negative: {', '.join(profile.negative_keywords) or 'n/a'}\n"
            f"Categories: {', '.join(profile.category_codes) or 'n/a'}\n"
            f"VÖEN: {profile.voen or 'n/a'}\n"
            f"Əlaqə şəxs: {profile.contact_person or 'n/a'}\n"
            f"Əlaqə: {profile.contact_details or 'n/a'}\n"
            f"Bank: {profile.bank_details or 'n/a'}\n"
            f"Təcrübə: {profile.experience_summary or 'n/a'}\n"
            f"Sertifikatlar: {', '.join(profile.certificates) or 'n/a'}\n"
            f"Min score: {min_score}\n"
            f"Alerts: {'on' if alert_enabled else 'off'}"
        )

    def _is_onboarding_incomplete(self, chat_id: int) -> bool:
        if not self.store:
            return False
        user = self.store.get_user(chat_id)
        return bool(user and not user.is_complete)

    def _onboarding_status_text(self, chat_id: int) -> str:
        if not self.store:
            return "Profil storage aktiv deyil."
        user = self.store.get_user(chat_id)
        if not user:
            return "Profil tapılmadı. Başlamaq üçün /register yazın."
        draft = self.store.get_draft(chat_id)
        state = user.onboarding_state
        next_step = {
            "company_name": "Şirkət adını yazın. Məsələn: ABC Technologies MMC",
            "keywords": "Əsas fəaliyyət açar sözlərini vergüllə yazın.",
            "negative_keywords": "Uyğun olmayan tender sözlərini yazın. Yoxdursa: yox",
            "category_codes": "CPV/kategoriya kodlarını yazın. Bilmirsinizsə: yox",
            "min_score": "Minimum uyğunluq skorunu rəqəm kimi yazın. Tövsiyə: 35",
            "voen": "VÖEN yazın. İndi bilmirsinizsə: yox",
            "contact_person": "Əlaqə şəxsi yazın. İndi bilmirsinizsə: yox",
            "contact_details": "Telefon/email yazın. İndi bilmirsinizsə: yox",
            "bank_details": "Bank məlumatı yazın. İndi əlavə etmirsinizsə: yox",
            "experience_summary": "Oxşar təcrübəni qısa yazın. Yoxdursa: yox",
            "certificates": "Sertifikat/lisenziyaları vergüllə yazın. Yoxdursa: yox",
        }.get(state, "Davam etmək üçün növbəti cavabı yazın.")
        return (
            "Qeydiyyat hələ tamamlanmayıb.\n\n"
            f"Şirkət: {draft.get('name', 'yazılmayıb')}\n"
            f"Keywords: {', '.join(draft.get('keywords', [])) or 'yazılmayıb'}\n"
            f"Negative: {', '.join(draft.get('negative_keywords', [])) or 'yazılmayıb'}\n"
            f"Categories: {', '.join(draft.get('category_codes', [])) or 'yazılmayıb'}\n\n"
            f"VÖEN: {draft.get('voen') or 'yazılmayıb'}\n"
            f"Əlaqə şəxs: {draft.get('contact_person') or 'yazılmayıb'}\n"
            f"Əlaqə: {draft.get('contact_details') or 'yazılmayıb'}\n\n"
            f"Növbəti addım: {next_step}\n"
            "Dayandırmaq üçün /cancel, yenidən başlamaq üçün /register."
        )

    def _is_no_answer(self, text: str) -> bool:
        return text.casefold().strip() in {"yox", "xeyr", "skip", "-"}

    def _parse_category_selection(self, text: str, draft: dict[str, Any]) -> list[str]:
        normalized = text.casefold().strip()
        suggestions = draft.get("category_suggestions") or []
        if normalized == "yox":
            return []
        if normalized in {"hamısı", "hamisi", "all"}:
            return [str(item["code"]) for item in suggestions if item.get("code")]
        selected_numbers = []
        for item in parse_csv(text):
            if item.isdigit():
                selected_numbers.append(int(item))
        if selected_numbers and suggestions:
            codes = []
            for number in selected_numbers:
                index = number - 1
                if 0 <= index < len(suggestions):
                    codes.append(str(suggestions[index]["code"]))
            if codes:
                return codes
        return parse_csv(text)

    def _matches_text(self, chat_id: int, text: str, *, mark_seen: bool = False) -> str:
        limit, min_score = self._parse_match_args(text)
        profile, stored_min_score, _alert_enabled = self._load_profile_for_chat(chat_id)
        min_score = min_score if min_score != self.default_min_score else stored_min_score
        tenders = self.etender.list_events(page_size=limit)
        hydrated = [self.etender.hydrate_tender(tender) for tender in tenders]
        results = rank_tenders(hydrated, profile, min_score=min_score)
        if not results:
            return f"{profile.name} üçün {min_score}+ skorla uyğun tender tapılmadı."

        lines = [f"{profile.name} üçün uyğun tenderlər:"]
        if self.store and results:
            self.store.set_context(chat_id, "last_tender_id", str(results[0].tender.event_id))
        for result in results[:5]:
            tender = result.tender
            deadline = tender.end_date.date().isoformat() if tender.end_date else "n/a"
            reasons = "; ".join(result.reasons or ("baseline",))
            if mark_seen and self.store:
                self.store.mark_seen(chat_id, tender.event_id, result.score)
            if self.store:
                self.store.save_tender(
                    chat_id,
                    event_id=tender.event_id,
                    title=tender.title,
                    buyer_name=tender.buyer_name,
                    url=tender.url,
                    score=result.score,
                    status="new",
                )
            lines.append(
                (
                    f"\n{result.score}/100 | #{tender.event_id} | {deadline}\n"
                    f"{tender.title}\n"
                    f"{tender.buyer_name}\n"
                    f"{tender.url}\n"
                    f"Səbəb: {reasons}"
                )
            )
        return "\n".join(lines)

    def _resolve_tender_for_action(self, chat_id: int, text: str):
        return self._resolve_tender_from_prepare_command(chat_id, text)

    def _risk_text(self, chat_id: int, text: str) -> str:
        tender = self._resolve_tender_for_action(chat_id, text)
        if isinstance(tender, str):
            return tender
        profile, _min_score, _alert_enabled = self._load_profile_for_chat(chat_id)
        hydrated = self.etender.hydrate_tender(tender)
        return (
            f"Risk analizi | #{hydrated.event_id}\n"
            f"{hydrated.title}\n\n"
            + format_risks(analyze_tender_risks(hydrated, profile))
        )

    def _review_text(self, chat_id: int, text: str) -> str:
        tender = self._resolve_tender_for_action(chat_id, text)
        if isinstance(tender, str):
            return tender
        profile, _min_score, _alert_enabled = self._load_profile_for_chat(chat_id)
        hydrated = self.etender.hydrate_tender(tender)
        risks = format_risks(analyze_tender_risks(hydrated, profile))
        return (
            f"Next-step review | #{hydrated.event_id}\n"
            f"{hydrated.title}\n\n"
            "1. Portalda şərtlər toplusunu açın və tələb olunan sənədləri yoxlayın.\n"
            "2. /prepare yazın və .docx müraciət paketini götürün.\n"
            "3. Qiymət cədvəlini real qiymətlərlə doldurun.\n"
            "4. Texniki uyğunluq cədvəlində hər tələbə cavab yazın.\n"
            "5. Təminat, sertifikat və lisenziya tələblərini ayrıca yoxlayın.\n"
                "6. Hazır olduqda pipeline statusunu dəyişin: /status submitted\n\n"
            "Risklər:\n"
            f"{risks}"
        )

    def _save_tender_text(self, chat_id: int, text: str) -> str:
        tender = self._resolve_tender_for_action(chat_id, text)
        if isinstance(tender, str):
            return tender
        if not self.store:
            return "Storage aktiv deyil."
        self.store.save_tender(
            chat_id,
            event_id=tender.event_id,
            title=tender.title,
            buyer_name=tender.buyer_name,
            url=tender.url,
            score=0,
            status="new",
        )
        self.store.set_context(chat_id, "last_tender_id", str(tender.event_id))
        return f"#{tender.event_id} pipeline-a əlavə edildi. Status: {PIPELINE_STATUSES['new']}"

    def _pipeline_text(self, chat_id: int) -> str:
        if not self.store:
            return "Storage aktiv deyil."
        tenders = self.store.list_saved_tenders(chat_id)
        if not tenders:
            return "Pipeline boşdur. Əvvəl /matches yazın və ya /save TENDER_ID istifadə edin."
        lines = ["Tender pipeline:"]
        for item in tenders[:10]:
            label = PIPELINE_STATUSES.get(item.status, item.status)
            lines.append(
                f"\n#{item.event_id} | {label} | score {item.score}\n"
                f"{item.title}\n"
                f"{item.buyer_name}"
            )
        lines.append(
            "\nSon tenderin statusunu dəyişmək üçün: /status preparing\n"
            "Qısa seçimlər: /preparing, /submitted, /won, /lost"
        )
        return "\n".join(lines)

    def _status_text(self, chat_id: int, text: str) -> str:
        if not self.store:
            return "Storage aktiv deyil."
        parts = text.split()
        event_id: int | None = None
        status: str | None = None

        if len(parts) == 1:
            last_event_id = self.store.get_context(chat_id, "last_tender_id")
            event_id = int(last_event_id) if last_event_id and last_event_id.isdigit() else None
            if event_id is None:
                return "Son tender seçilməyib. Əvvəl /matches yazın."
            saved = self.store.get_saved_tender(chat_id, event_id)
            if not saved:
                return f"#{event_id} pipeline-da tapılmadı. Əvvəl /save {event_id} yazın."
            label = PIPELINE_STATUSES.get(saved.status, saved.status)
            return (
                f"#{saved.event_id} cari status: {label}\n"
                f"{saved.title}\n\n"
                "Dəyişmək üçün: /status preparing\n"
                "Statuslar: new, reviewing, preparing, submitted, won, lost"
            )

        if len(parts) == 2 and parts[1].isdigit():
            event_id = int(parts[1])
            saved = self.store.get_saved_tender(chat_id, event_id)
            if not saved:
                return f"#{event_id} pipeline-da tapılmadı. Əvvəl /save {event_id} yazın."
            label = PIPELINE_STATUSES.get(saved.status, saved.status)
            self.store.set_context(chat_id, "last_tender_id", str(event_id))
            return (
                f"#{saved.event_id} cari status: {label}\n"
                f"{saved.title}\n\n"
                "Dəyişmək üçün: /status preparing"
            )

        if len(parts) == 2:
            last_event_id = self.store.get_context(chat_id, "last_tender_id")
            event_id = int(last_event_id) if last_event_id and last_event_id.isdigit() else None
            status = parts[1].casefold()
            if status == "submitted":
                return self._start_submission_proof(chat_id, text)
        elif len(parts) >= 3 and parts[1].isdigit():
            event_id = int(parts[1])
            status = parts[2].casefold()
            if status == "submitted":
                return self._start_submission_proof(chat_id, f"/submitted {event_id}")
        if event_id is None or status not in PIPELINE_STATUSES:
            statuses = ", ".join(PIPELINE_STATUSES)
            return f"İstifadə: /status TENDER_ID status\nVə ya son tender üçün: /status status\nStatuslar: {statuses}"
        updated = self.store.update_tender_status(chat_id, event_id, status)
        if not updated:
            return f"#{event_id} pipeline-da tapılmadı. Əvvəl /save {event_id} yazın."
        return f"#{event_id} statusu dəyişdi: {PIPELINE_STATUSES[status]}"

    def _start_submission_proof(self, chat_id: int, text: str) -> str:
        if not self.store:
            return "Storage aktiv deyil."
        parts = text.split()
        if len(parts) >= 2 and parts[1].isdigit():
            event_id = int(parts[1])
        else:
            last_event_id = self.store.get_context(chat_id, "last_tender_id")
            event_id = int(last_event_id) if last_event_id and last_event_id.isdigit() else None
        if event_id is None:
            return "Son tender seçilməyib. Əvvəl /matches yazın."
        if not self.store.get_saved_tender(chat_id, event_id):
            return f"#{event_id} pipeline-da tapılmadı. Əvvəl /save {event_id} yazın."
        self.store.set_context(chat_id, "pending_proof_event_id", str(event_id))
        return (
            f"#{event_id} üçün təqdimat sübutunu göndərin.\n"
            "Portal qəbzi, screenshot və ya PDF/document göndərə bilərsiniz.\n"
            "Fayl gələndə status avtomatik submitted olacaq."
        )

    def _prepare_text(self, chat_id: int, text: str) -> str:
        tender = self._resolve_tender_from_prepare_command(chat_id, text)
        if isinstance(tender, str):
            return tender
        profile, _min_score, _alert_enabled = self._load_profile_for_chat(chat_id)
        return build_application_pack(self.etender.hydrate_tender(tender), profile).text

    def _send_prepare_docx(self, chat_id: int, text: str) -> None:
        tender = self._resolve_tender_from_prepare_command(chat_id, text)
        if isinstance(tender, str):
            self.telegram.send_message(chat_id, tender)
            return
        profile, _min_score, _alert_enabled = self._load_profile_for_chat(chat_id)
        hydrated = self.etender.hydrate_tender(tender)
        docx_path = build_application_docx(hydrated, profile, self.application_output_dir)
        self.telegram.send_document(
            chat_id,
            docx_path,
            caption=f"#{hydrated.event_id} tenderi üçün müraciət paketi (.docx)",
        )

    def _resolve_tender_from_prepare_command(self, chat_id: int, text: str):
        parts = text.split()
        if len(parts) >= 2 and parts[1].isdigit():
            event_id = int(parts[1])
        else:
            last_event_id = self.store.get_context(chat_id, "last_tender_id") if self.store else None
            if not last_event_id or not last_event_id.isdigit():
                return (
                    "Hazırlamaq üçün tender seçilməyib.\n"
                    "Əvvəl /matches 50 35 yazın, sonra /prepare yazın.\n"
                    "Alternativ: /prepare TENDER_ID"
                )
            event_id = int(last_event_id)
        tender = next(
            (
                item for item in self.etender.list_events(page_size=100)
                if item.event_id == event_id
            ),
            None,
        )
        if tender is None:
            return (
                "Bu tender ID son aktiv tenderlər içində tapılmadı.\n"
                "Əvvəl /matches 20 35 yazın və ordakı tender ID ilə yoxlayın."
            )
        return tender

    def _load_profile_for_chat(self, chat_id: int) -> tuple[Any, int, bool]:
        if self.store:
            user = self.store.get_user(chat_id)
            if user and user.profile:
                return user.profile, user.min_score, user.alert_enabled
        if self.profile_path:
            return load_profile(self.profile_path), self.default_min_score, False
        return DEFAULT_PROFILE, self.default_min_score, False

    def _parse_match_args(self, text: str) -> tuple[int, int]:
        parts = text.split()
        limit = self.default_limit
        min_score = self.default_min_score
        if len(parts) >= 2 and parts[1].isdigit():
            limit = max(1, min(50, int(parts[1])))
        if len(parts) >= 3 and parts[2].isdigit():
            min_score = max(0, min(100, int(parts[2])))
        return limit, min_score

    def _set_alerts(self, chat_id: int, enabled: bool) -> None:
        if not self.store:
            self.telegram.send_message(chat_id, "Storage aktiv deyil.")
            return
        self.store.set_alert_enabled(chat_id, enabled)
        self.telegram.send_message(chat_id, f"Alert {'aktiv edildi' if enabled else 'dayandırıldı'}.")

    def _set_keywords(self, chat_id: int, text: str) -> None:
        if not self.store:
            self.telegram.send_message(chat_id, "Storage aktiv deyil.")
            return
        user = self.store.get_user(chat_id)
        if not user or not user.profile:
            self.telegram.send_message(chat_id, "Əvvəlcə /register ilə qeydiyyatdan keçin.")
            return
        raw = text.removeprefix("/set_keywords").strip()
        keywords = parse_csv(raw)
        if not keywords:
            self.telegram.send_message(chat_id, "Nümunə: /set_keywords proqram təminatı, server")
            return
        self.store.set_profile_keywords(chat_id, keywords)
        self.telegram.send_message(chat_id, "Keywords yeniləndi.\n\n" + self._profile_text(chat_id))

    def send_alerts_once(self) -> int:
        if not self.store:
            return 0
        sent = 0
        users = self.store.list_alert_users()
        if not users:
            return sent
        tenders = self.etender.list_events(page_size=self.alert_limit)
        for user in users:
            if not user.profile:
                continue
            hydrated = [self.etender.hydrate_tender(tender) for tender in tenders[:25]]
            results = rank_tenders(hydrated, user.profile, min_score=user.min_score)
            for result in results[:3]:
                tender = result.tender
                if self.store.is_seen(user.chat_id, tender.event_id):
                    continue
                deadline = tender.end_date.date().isoformat() if tender.end_date else "n/a"
                reasons = "; ".join(result.reasons or ("baseline",))
                self.telegram.send_message(
                    user.chat_id,
                    (
                        "Yeni uyğun tender tapıldı\n\n"
                        f"{result.score}/100 | #{tender.event_id} | deadline {deadline}\n"
                        f"{tender.title}\n"
                        f"{tender.buyer_name}\n"
                        f"{tender.url}\n"
                        f"Səbəb: {reasons}"
                    ),
                )
                self.store.set_context(user.chat_id, "last_tender_id", str(tender.event_id))
                self.store.save_tender(
                    user.chat_id,
                    event_id=tender.event_id,
                    title=tender.title,
                    buyer_name=tender.buyer_name,
                    url=tender.url,
                    score=result.score,
                    status="new",
                )
                docx_path = build_application_docx(tender, user.profile, self.application_output_dir)
                self.telegram.send_document(
                    user.chat_id,
                    docx_path,
                    caption=f"#{tender.event_id} tenderi üçün müraciət paketi (.docx)",
                )
                self.store.mark_seen(user.chat_id, tender.event_id, result.score)
                sent += 1
        if sent:
            LOGGER.info("Sent %s alert messages", sent)
        return sent


HELP_TEXT = """Tender Radar bot

/register - qeydiyyatı yenidən başlat
/profile - aktiv şirkət profilini göstər
/matches [limit] [min_score] - son tenderləri skorla
/prepare [tender_id] - müraciət .docx paketini hazırla
/risk [tender_id] - riskləri yoxla
/review [tender_id] - növbəti addımları göstər
/save [tender_id] - tenderi pipeline-a əlavə et
/pipeline - pipeline siyahısı
/status [tender_id] status - statusu dəyiş
/set_keywords söz1, söz2 - açar sözləri yenilə
/alerts_on - avtomatik alertləri aktiv et
/alerts_off - avtomatik alertləri dayandır
/cancel - yarımçıq qeydiyyatı dayandır
/commands - komandalar siyahısı
/help - komandalar siyahısı

Statuslar: new, reviewing, preparing, submitted, won, lost
/submitted - təqdimat sübutu yükləmə rejimini açır
Nümunə: /matches 50 35
"""


def bot_from_env() -> TenderRadarBot:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise TelegramBotError("TELEGRAM_BOT_TOKEN env var is required")
    return TenderRadarBot(
        telegram=TelegramClient(token=token),
        etender=EtenderClient(),
        store=TenderRadarStore(os.environ.get("TENDER_RADAR_DB", "work/tender_radar.sqlite3")),
        profile_path=os.environ.get("TENDER_RADAR_PROFILE"),
        default_limit=int(os.environ.get("TENDER_RADAR_LIMIT", "50")),
        default_min_score=int(os.environ.get("TENDER_RADAR_MIN_SCORE", "35")),
        alert_interval_seconds=int(os.environ.get("TENDER_RADAR_ALERT_INTERVAL", "900")),
        alert_limit=int(os.environ.get("TENDER_RADAR_ALERT_LIMIT", "100")),
        application_output_dir=os.environ.get("TENDER_RADAR_APPLICATION_DIR", "work/application_packs"),
    )


def diagnose_from_env() -> str:
    bot = bot_from_env()
    bot.telegram.delete_webhook()
    bot.telegram.set_my_commands()
    me = bot.telegram.get_me()
    updates = bot.telegram.get_updates(timeout=1)
    username = me.get("username", "unknown")
    return (
        f"Telegram OK: @{username}\n"
        f"Pending updates visible to polling: {len(updates)}\n"
        "If this is 0 after sending /start, keep the bot process running and send a new message."
    )


def poll_once_from_env(timeout: int = 30) -> str:
    bot = bot_from_env()
    bot.telegram.delete_webhook()
    me = bot.telegram.get_me()
    lines = [
        f"Telegram OK: @{me.get('username', 'unknown')}",
        f"Waiting {timeout}s for a new message. Send /start or /profile now.",
    ]
    updates = bot.telegram.get_updates(timeout=timeout)
    if not updates:
        lines.append("No updates received. Check that you messaged this exact bot username.")
        return "\n".join(lines)

    for update in updates:
        message = update.get("message") or update.get("edited_message") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        text = message.get("text") or ""
        lines.append(f"Received update={update.get('update_id')} chat_id={chat_id} text={text!r}")
        if isinstance(chat_id, int):
            bot.telegram.send_message(chat_id, "Tender Radar test cavabı: bot update aldı.")
            lines.append(f"Sent test reply to chat_id={chat_id}")
    return "\n".join(lines)


def print_poll_once_from_env(timeout: int = 30) -> None:
    bot = bot_from_env()
    bot.telegram.delete_webhook()
    me = bot.telegram.get_me()
    print(f"Telegram OK: @{me.get('username', 'unknown')}", flush=True)
    print(f"Waiting {timeout}s for a new message. Send /start or /profile now.", flush=True)
    updates = bot.telegram.get_updates(timeout=timeout)
    if not updates:
        print("No updates received. Check that you messaged this exact bot username.", flush=True)
        return

    for update in updates:
        message = update.get("message") or update.get("edited_message") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        text = message.get("text") or ""
        print(f"Received update={update.get('update_id')} chat_id={chat_id} text={text!r}", flush=True)
        if isinstance(chat_id, int):
            bot.telegram.send_message(chat_id, "Tender Radar test cavabı: bot update aldı.")
            print(f"Sent test reply to chat_id={chat_id}", flush=True)

from __future__ import annotations

import argparse
import logging

from tender_radar.etender import EtenderClient
from tender_radar.profile_io import DEFAULT_PROFILE, load_profile, save_profile
from tender_radar.scoring import rank_tenders
from tender_radar.telegram_bot import bot_from_env, diagnose_from_env, print_poll_once_from_env


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tender-radar")
    subparsers = parser.add_subparsers(dest="command", required=True)

    smoke = subparsers.add_parser("smoke", help="Fetch current public tenders.")
    smoke.add_argument("--limit", type=int, default=5)
    smoke.add_argument("--keyword", default=None)

    init_profile = subparsers.add_parser("init-profile", help="Create an example profile JSON.")
    init_profile.add_argument("--output", required=True)

    match = subparsers.add_parser("match", help="Fetch tenders and score them against a profile.")
    match.add_argument("--profile", required=True)
    match.add_argument("--limit", type=int, default=20)
    match.add_argument("--min-score", type=int, default=35)
    match.add_argument("--keyword", default=None)
    match.add_argument("--hydrate", action="store_true", help="Fetch BOM lines for stronger category matching.")

    subparsers.add_parser("bot", help="Run Telegram bot polling. Requires TELEGRAM_BOT_TOKEN.")
    subparsers.add_parser("bot-diagnose", help="Check Telegram token and polling setup.")
    poll_once = subparsers.add_parser("bot-poll-once", help="Wait once for a Telegram update and reply.")
    poll_once.add_argument("--timeout", type=int, default=30)
    subparsers.add_parser("alert-once", help="Run one automatic alert check for registered users.")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    client = EtenderClient()

    if args.command == "smoke":
        total = client.count_events()
        tenders = client.list_events(page_size=args.limit, keyword=args.keyword)
        print(f"Open tenders: {total}")
        for tender in tenders:
            deadline = tender.end_date.isoformat(sep=" ") if tender.end_date else "n/a"
            print(f"- #{tender.event_id} | {deadline} | {tender.buyer_name} | {tender.title}")
        return 0

    if args.command == "init-profile":
        save_profile(DEFAULT_PROFILE, args.output)
        print(f"Profile saved: {args.output}")
        return 0

    if args.command == "match":
        profile = load_profile(args.profile)
        tenders = client.list_events(page_size=args.limit, keyword=args.keyword)
        if args.hydrate:
            tenders = [client.hydrate_tender(tender) for tender in tenders]

        results = rank_tenders(tenders, profile, min_score=args.min_score)
        print(f"Matches for {profile.name}: {len(results)}")
        for result in results:
            tender = result.tender
            deadline = tender.end_date.date().isoformat() if tender.end_date else "n/a"
            print(f"\n{result.score}/100 | #{tender.event_id} | deadline {deadline}")
            print(tender.title)
            print(tender.buyer_name)
            print(tender.url)
            print("Reasons: " + "; ".join(result.reasons or ("baseline",)))
        return 0

    if args.command == "bot":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        bot_from_env().run_forever()
        return 0

    if args.command == "bot-diagnose":
        print(diagnose_from_env())
        return 0

    if args.command == "bot-poll-once":
        print_poll_once_from_env(timeout=args.timeout)
        return 0

    if args.command == "alert-once":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        sent = bot_from_env().send_alerts_once()
        print(f"Alert messages sent: {sent}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())

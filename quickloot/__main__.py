"""Entry point: python -m quickloot [--dry-run | --test-alert]."""

import argparse
import html
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor, as_completed
from zoneinfo import ZoneInfo
from pathlib import Path

import requests
from dotenv import load_dotenv

from quickloot.filtering import classify, fingerprint
from quickloot.location import assess_location, LocationDecision
from quickloot.sources import DealPost, fetch_channel
from quickloot.state import load_state, now_iso, save_state, migrate_state, StateStorageError

CONFIG_PATH = Path("config.json")


class TelegramBadRequest(RuntimeError):
    """A definite API rejection; no message was accepted."""


def telegram_request(method: str, payload: dict, *, token: str) -> None:
    # Avoid retrying ambiguous delivery failures, and never log a bot-token URL.
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/{method}",
            json=payload, timeout=(5, 20),
        )
        if response.status_code == 400 and not response.ok:
            raise TelegramBadRequest("Telegram HTTP 400")
        if not response.ok:
            raise RuntimeError(f"Telegram HTTP {response.status_code}")
        result = response.json()
        if not result.get("ok"):
            if result.get("error_code") == 400:
                raise TelegramBadRequest("Telegram rejected the request (400)")
            raise RuntimeError("Telegram rejected the message")
    except (requests.RequestException, ValueError):
        raise RuntimeError("Telegram request failed (delivery may be uncertain)") from None


def send_telegram(text: str, *, token: str, chat_id: str,
                  image_url: str | None = None, photo_caption: str | None = None) -> None:
    if image_url:
        caption = photo_caption if photo_caption is not None else text
        # Count UTF-16 units including markup conservatively, without slicing HTML.
        if len(caption.encode("utf-16-le")) // 2 <= 1024:
            try:
                telegram_request("sendPhoto", {
                    "chat_id": chat_id, "photo": image_url, "caption": caption,
                    "parse_mode": "HTML",
                }, token=token)
                print("PHOTO_SENT")
                return
            except TelegramBadRequest:
                # A definite rejection permits a safe text fallback. A timeout,
                # 429, or 5xx is not safe to immediately retry as another message.
                print("PHOTO_FALLBACK: Telegram rejected photo (400)")
        else:
            print("PHOTO_FALLBACK: caption too long")
    telegram_request("sendMessage", {
        "chat_id": chat_id, "text": text, "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }, token=token)


def age_seconds(post: DealPost, now: datetime | None = None) -> float | None:
    if post.published_at is None or post.published_at.tzinfo is None:
        return None
    return ((now or datetime.now(timezone.utc)) - post.published_at).total_seconds()


def is_fresh(post: DealPost, max_age_seconds: float, now: datetime | None = None) -> bool:
    age = age_seconds(post, now)
    return age is not None and -60 <= age <= max_age_seconds


def recent_hashes(hashes: dict, now: datetime, hours: float) -> dict:
    result = {}
    for key, value in hashes.items():
        try:
            when = datetime.fromisoformat(value)
            if when.tzinfo is not None and now - timedelta(hours=hours) <= when <= now:
                result[key] = value
        except (ValueError, TypeError):
            pass
    return result


def render_alert(post: DealPost, category: str, location: LocationDecision | None = None, *, body_limit: int = 1100) -> str:
    # Use the original posted words instead of inventing a discount or price.
    snippet = post.text[:body_limit]
    if len(post.text) > body_limit:
        snippet = snippet.rsplit(" ", 1)[0] + "…"

    label = html.escape(category)
    body = html.escape(snippet)
    parts = [
        f"<b>QUICKLOOT | {label}</b>",
        "",
        body,
        "",
        f"Posted: {post.published_at.astimezone(ZoneInfo('Asia/Kolkata')).strftime('%d %b, %I:%M %p IST')} | Age: {max(0, int(age_seconds(post) or 0)) // 60}m {max(0, int(age_seconds(post) or 0)) % 60}s" if post.published_at and post.published_at.tzinfo else "Posted: unknown",
        "📍 " + html.escape(location.label) if location else "📍 Price and stock depend on your delivery PIN code.",
    ]
    if post.offer_url:
        parts.append(f'🛒 <a href="{html.escape(post.offer_url, quote=True)}">Offer link (unverified)</a>')
    parts.append(f'🔗 <a href="{html.escape(post.post_url, quote=True)}">Original post</a>')
    return "\n".join(parts)


def render_photo_caption(post: DealPost, category: str, location: LocationDecision | None = None) -> str:
    """Fit the photo caption without cutting HTML tags, entities or source links."""
    for limit in (1100, 700, 400, 150, 0):
        for candidate in (post, replace(post, offer_url=None)):
            caption = render_alert(candidate, category, location, body_limit=limit)
            if len(caption.encode("utf-16-le")) // 2 <= 1024:
                return caption
    # Unusually long metadata: keep the original post link when possible.
    return render_alert(replace(post, offer_url=None), category, None, body_limit=0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Send selected public deal posts to Telegram")
    parser.add_argument("--dry-run", action="store_true", help="Show matching offers without sending or writing state")
    parser.add_argument("--test-alert", action="store_true", help="Send a Telegram connectivity test")
    parser.add_argument("--send-existing", action="store_true", help="Alert on recent posts on initial setup")
    parser.add_argument("--migrate-state", action="store_true", help="Copy existing JSON history to Redis once, without sending alerts")
    args = parser.parse_args()

    load_dotenv()
    if args.migrate_state:
        if args.test_alert or args.dry_run or args.send_existing:
            parser.error("--migrate-state must be used alone")
        migrate_state()
        return 0
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if (args.test_alert or not args.dry_run) and (not token or not chat_id):
        print("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID first.", file=sys.stderr)
        return 2

    if args.test_alert:
        send_telegram(
            "<b>QuickLoot test successful</b>\nFood, grocery and household deal alerts are configured.",
            token=token, chat_id=chat_id,
        )
        print("Test alert sent.")
        return 0

    with CONFIG_PATH.open(encoding="utf-8") as file:
        config = json.load(file)
    channels = config.get("channels", [])
    if not channels:
        print("Add at least one public Telegram channel in config.json", file=sys.stderr)
        return 2

    state = load_state()
    started = state["initialized"]
    seen = state["seen"]
    now = datetime.now(timezone.utc)
    hashes = recent_hashes(state["sent_hashes"], now, float(config.get("duplicate_window_hours", 24)))
    state["sent_hashes"] = hashes
    max_age_seconds = 3600 * float(config.get("max_post_age_hours", 0.25))
    if not 0 < max_age_seconds <= 3600:
        print("Invalid max_post_age_hours: expected >0 and <=1", file=sys.stderr)
        return 2
    print(f"SCAN_START {now.isoformat()} max_age_seconds={max_age_seconds:g}")
    city = str(config.get("preferred_city", "Mumbai"))
    local_mode = city.casefold().strip() in {"navi mumbai", "new mumbai"}
    location_options = {"preferred_pincodes": config.get("preferred_pincodes"),
                        "strict": config.get("strict_location", True),
                        "allow_unknown": config.get("allow_unknown_location", True)}
    max_alerts = max(1, int(config.get("max_alerts_per_run", 12)))
    collected: list[DealPost] = []
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=min(4, len(channels))) as pool:
        futures = {pool.submit(fetch_channel, channel): channel for channel in channels}
        for future in as_completed(futures):
            channel = futures[future]
            try:
                posts = future.result()
                collected.extend(posts)
                newest = max((p.published_at for p in posts if p.published_at and p.published_at.tzinfo), default=None)
                print(f"@{channel}: {len(posts)} messages fetched; newest={newest.isoformat() if newest else 'unknown'}")
            except (requests.RequestException, ValueError) as exc:
                errors.append(channel)
                print(f"WARNING: @{channel}: {type(exc).__name__}", file=sys.stderr)

    if not collected:
        print("No source available, keeping existing state unchanged.", file=sys.stderr)
        return 1

    locations = {p.post_id: assess_location(p.text, **location_options) for p in collected} if local_mode else {}
    collected.sort(key=lambda post: (locations[post.post_id].rank if local_mode else 0, post.published_at.timestamp() if post.published_at and post.published_at.tzinfo else float("-inf")), reverse=True)

    # First run is intentionally quiet: existing deals may be old/expired.
    if not started and not args.send_existing and not args.dry_run:
        for post in collected:
            seen[post.post_id] = now_iso()
        state["initialized"] = True
        save_state(state)
        print(f"First run: saved {len(collected)} existing posts, no historical alerts sent.")
        return 1 if errors else 0

    sent = 0
    matches = 0
    skipped = 0
    failed = 0
    stale = 0
    unknown_time = 0
    already_seen = 0
    location_blocked = 0
    for post in collected:
        if post.post_id in seen and not args.dry_run:
            already_seen += 1
            continue
        if not is_fresh(post, max_age_seconds):
            age = age_seconds(post)
            if age is None:
                unknown_time += 1
            else:
                stale += 1
                print(f"SKIP_TIME {post.post_url} age_seconds={age:.0f}")
                if not args.dry_run and age > max_age_seconds:
                    seen[post.post_id] = now_iso()
            skipped += 1
            continue

        location = locations.get(post.post_id)
        if location is not None and not location.allowed:
            print(f"SKIP_LOCATION {post.post_url} reason={location.reason}")
            location_blocked += 1
            skipped += 1
            if not args.dry_run:
                seen[post.post_id] = now_iso()
            continue
        decision = classify(post.text, preferred_city="" if local_mode else city)
        category = decision.category
        if not category:
            print(f"SKIP_FILTER {post.post_url} reason={decision.reason}")
            if not args.dry_run:
                seen[post.post_id] = now_iso()
            skipped += 1
            continue

        matches += 1
        key = fingerprint(post.text)
        if key in hashes and not args.dry_run:
            seen[post.post_id] = now_iso()
            skipped += 1
            continue

        if args.dry_run:
            print(f"\nMATCH [{category}] {post.post_url} location={location.status if location else 'legacy'}\n{post.text[:220]}")
            continue

        if sent >= max_alerts:
            # Leave extra matches unseen so the next execution can deliver them.
            continue

        if not is_fresh(post, max_age_seconds):
            stale += 1
            skipped += 1
            continue
        try:
            alert = render_alert(post, category, location)
            if post.image_url:
                send_telegram(alert, token=token, chat_id=chat_id,
                              image_url=post.image_url,
                              photo_caption=render_photo_caption(post, category, location))
            else:
                send_telegram(alert, token=token, chat_id=chat_id)
            print(f"SENT [{category}] {post.post_url} published={post.published_at.isoformat()} sent={now_iso()} age_seconds={age_seconds(post):.1f} location={location.status if location else 'legacy'}")
            seen[post.post_id] = now_iso()
            hashes[key] = now_iso()
            sent += 1
            save_state(state)
            time.sleep(0.4)
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            print(f"ERROR sending {post.post_url}: {type(exc).__name__}", file=sys.stderr)
            failed += 1

    if not args.dry_run:
        state["initialized"] = True
        save_state(state)
    print(f"Summary: qualifying={matches}, sent={sent}, skipped={skipped}, already_seen={already_seen}, location_blocked={location_blocked}, stale={stale}, unknown_time={unknown_time}, errors={failed}, source_errors={len(errors)}")
    return 1 if failed or errors else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except StateStorageError as exc:
        print(f"STATE_ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from None

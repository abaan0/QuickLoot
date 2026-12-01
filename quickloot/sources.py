"""Read the public, login-free Telegram preview of selected channels.

Important: the /s/ preview is not an official API and may change, become
restricted, or omit posts that are images without captions.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


@dataclass(frozen=True)
class DealPost:
    post_id: str
    channel: str
    text: str
    post_url: str
    offer_url: str | None
    published_at: datetime | None
    image_url: str | None = None


# Public preview photos are normally CSS backgrounds on photo wrappers.
# Never use the wrapper href (it points to a post), avatars or link previews.
PHOTO_URL = re.compile(r"""background-image\s*:\s*url\(\s*(?:'([^']+)'|"([^"]+)"|([^\s)]+))\s*\)""", re.IGNORECASE)


def extract_image_url(node) -> str | None:
    for element in node.select(".tgme_widget_message_photo_wrap"):
        if element.find_parent(class_="tgme_widget_message_reply") is not None:
            continue
        match = PHOTO_URL.search(str(element.get("style", "")))
        candidates = [next(value for value in match.groups() if value is not None)] if match else []
        candidates.extend(str(img.get("src", "")) for img in element.select("img[src]"))
        for candidate in candidates:
            candidate = candidate.strip()
            if candidate.startswith("//"):
                candidate = "https:" + candidate
            try:
                parsed = urlparse(candidate)
                if (parsed.scheme == "https" and parsed.hostname
                        and not parsed.username and not parsed.password):
                    return candidate
            except ValueError:
                continue
    return None


def parse_preview(html: str, channel: str) -> list[DealPost]:
    soup = BeautifulSoup(html, "html.parser")
    posts: list[DealPost] = []

    for node in soup.select(".tgme_widget_message[data-post]"):
        post_id = str(node.get("data-post", "")).strip()
        if not post_id or "/" not in post_id:
            continue

        # Read this post's own caption, not comments or a forwarded preview.
        text_node = node.select_one(".tgme_widget_message_text")
        if text_node is None:
            continue

        # Reply snippets can contain unrelated words from another message.
        for extra in text_node.select(".tgme_widget_message_reply"):
            extra.decompose()

        text = "\n".join(line.strip() for line in text_node.stripped_strings)
        text = "\n".join(line for line in text.splitlines() if line)
        if not text:
            continue

        # First explicit external link from the message body (if present).
        offer_url = None
        for anchor in text_node.select("a[href]"):
            href = anchor.get("href", "").strip()
            parsed = urlparse(href)
            if parsed.scheme != "https" and parsed.scheme != "http":
                continue
            if parsed.hostname and parsed.hostname.lower().removeprefix("www.") not in {
                "t.me", "telegram.me", "telegram.org", "telegram.dog"
            }:
                offer_url = href
                break

        time_node = node.select_one(".tgme_widget_message_date time[datetime]")
        published = None
        if time_node is not None:
            date_string = time_node.get("datetime", "")
            try:
                published = datetime.fromisoformat(date_string.replace("Z", "+00:00"))
                if published.tzinfo is None:
                    published = published.replace(tzinfo=timezone.utc)
            except ValueError:
                pass

        posts.append(
            DealPost(
                post_id=post_id,
                channel=channel,
                text=text,
                post_url=f"https://t.me/{post_id}",
                offer_url=offer_url,
                published_at=published,
                image_url=extract_image_url(node),
            )
        )

    return posts


def fetch_channel(channel: str, session: requests.Session | None = None) -> list[DealPost]:
    channel = channel.strip().lstrip("@")
    if not channel or not channel.replace("_", "").isalnum():
        raise ValueError(f"Invalid public Telegram channel: {channel!r}")

    def read(client):
        response = client.get(
            f"https://t.me/s/{channel}",
            timeout=(5, 10),
            headers={"User-Agent": "Mozilla/5.0 (compatible; QuickLoot/2.3)",
                     "Cache-Control": "no-cache", "Pragma": "no-cache"},
        )
        response.raise_for_status()
        return parse_preview(response.text, channel)

    if session is not None:
        posts = read(session)
    else:
        with requests.Session() as client:
            client.mount("https://", HTTPAdapter(max_retries=Retry(
                total=1, connect=1, read=1, status=1, backoff_factor=0.5,
                status_forcelist=(500, 502, 503, 504),
                allowed_methods=frozenset({"GET"}), respect_retry_after_header=False,
            )))
            posts = read(client)
    if not posts:
        raise ValueError(
            f"No readable messages on @{channel}. This channel may be private, "
            "unavailable, or Telegram may have changed its HTML."
        )
    return posts

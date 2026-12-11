"""Shared helpers, regex constants, URL normalizers, and FreeToolkitBase client manager."""

from __future__ import annotations

import hashlib
import html as hl
import re
from typing import Any
from urllib.parse import urlparse

import httpx
from curl_cffi.requests import AsyncSession as CurlAsyncSession
from selectolax.lexbor import LexborHTMLParser

from ..config import RunTelemetry, Settings, get_settings

TESTIMONIAL_PHRASES = (
    "all in on",
    "partner with anyone",
    "game changer",
    "changed our",
    "we love using",
    "couldn't imagine",
    "testimonial",
)

ROLE_WORDS_RE = re.compile(
    r"\b(co-?founder|founder|ceo|chief executive|cto|cpo|coo|cfo|president|managing director)\b",
    re.I,
)

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
BAD_EMAIL_DOMAINS = {
    "example.com",
    "sentry.io",
    "wixpress.com",
    "schema.org",
    "w3.org",
    "users.noreply.github.com",
    "acme.com",
    "yourdomain.com",
}
BAD_EMAIL_PREFIXES = (
    "noreply@",
    "no-reply@",
    "onboarding@",
    "delivered@",
    "example@",
    "user@",
    "you@",
    "your@",
    "test@",
    "name@",
    "email@",
    "demo@",
    "sample@",
    "xxx@",
    "johndoe@",
    "janedoe@",
    "someone@",
    "placeholder@",
)
CREDENTIAL_SUFFIX_RE = re.compile(
    r",\s*(?:nurse practitioner|np|md|m\.d\.|phd|ph\.d\.|jd|j\.d\.|cpa|mba|rn|dds|do|pe)\b.*$",
    re.I,
)


def clean_person_name(name: str) -> str:
    """Strip emojis and clinical/academic suffixes so 'Aidan Pratt 🥑' == 'Aidan Pratt'."""
    n = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]+", "", (name or ""))
    n = re.sub(r"\s+", " ", n).strip()
    n = CREDENTIAL_SUFFIX_RE.sub("", n).strip(" ,.-")
    return n


def clean_plain_text(raw: str) -> str:
    """Strip HTML tags/entities and normalize ugly \\r\\n whitespace into clean readable text."""
    if not raw:
        return ""
    txt = hl.unescape(raw)
    if "<" in txt and ">" in txt:
        txt = re.sub(r"</?(?:p|div|br|li|h[1-6]|tr|section|article)\b[^>]*>", "\n", txt, flags=re.I)
        try:
            tree = LexborHTMLParser(txt)
            if tree.body:
                txt = tree.body.text(separator=" ", strip=False)
            else:
                txt = re.sub(r"<[^>]+>", " ", txt)
        except Exception:
            txt = re.sub(r"<[^>]+>", " ", txt)
    txt = txt.replace("\r\n", "\n").replace("\r", "\n")
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return "\n".join(line.strip() for line in txt.splitlines()).strip()


def clean_domain(url: str | None) -> str:
    """Extract normalized root hostname (without www. or port) from a URL or domain string."""
    if not url:
        return ""
    u = url.strip()
    if not u.startswith("http"):
        u = "https://" + u
    host = (urlparse(u).netloc or "").lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def sha256_text(text: str) -> str:
    """Return a compact 24-char SHA-256 hex digest for content-change hashing."""
    return hashlib.sha256((text or "").encode("utf-8", errors="ignore")).hexdigest()[:24]


BIOLINK_HOSTS = {
    "linktr.ee",
    "bio.link",
    "bento.me",
    "beacons.ai",
    "lnk.bio",
    "taplink.cc",
    "hoo.be",
    "stan.store",
    "withkoji.com",
    "solo.to",
    "campsite.bio",
    "zaap.bio",
}


def is_biolink_url(url: str | None) -> bool:
    """Return True if URL points to a personal Linktree / bio-link aggregator page."""
    if not url or not isinstance(url, str):
        return False
    u = url.strip()
    if not u.lower().startswith("http"):
        return False
    parsed = urlparse(u)
    host = (parsed.netloc or "").lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.strip("/")
    if not path:
        return False
    return host in BIOLINK_HOSTS or host.endswith(".carrd.co")


def classify_social_url(url: Any, allow_personal: bool = False) -> tuple[str, str] | None:
    """Normalize and filter out status tweets, /admin/dashboard paths, share intents, and host-suffix collisions."""
    if not url or not isinstance(url, str):
        return None
    u = url.strip().split("#")[0].split("?")[0].rstrip("/")
    low = u.lower()
    if not low.startswith("http"):
        return None
    if "/status/" in low or "/intent/" in low or "/share" in low or "/sharer" in low:
        return None

    parsed = urlparse(u)
    host = (parsed.netloc or "").lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.strip("/")
    segs = [s for s in path.split("/") if s]

    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        if len(segs) >= 2 and segs[0] == "company":
            return ("linkedin", f"https://www.linkedin.com/company/{segs[1]}")
        if allow_personal and len(segs) >= 2 and segs[0] == "in":
            return ("linkedin", f"https://www.linkedin.com/in/{segs[1]}")
        return None
    if host in ("x.com", "twitter.com", "mobile.twitter.com"):
        handle = segs[0].lower() if segs else ""
        if handle and handle not in ("home", "explore", "search", "i", "intent", "share", "hashtag"):
            return ("x", f"https://x.com/{handle}")
        return None
    if host == "github.com":
        seg = segs[0] if segs else ""
        if seg and seg.lower() not in ("features", "pricing", "enterprise", "about", "login", "signup", "topics", "explore"):
            return ("github", f"https://github.com/{seg}")
        return None
    if host in ("youtube.com", "m.youtube.com", "youtu.be"):
        if any(path.startswith(p) for p in ("@", "c/", "channel/", "user/")):
            return ("youtube", u)
        return None
    if host in ("discord.gg", "discord.com") and (host == "discord.gg" or path.startswith("invite/")):
        return ("discord", u)
    if host == "instagram.com":
        seg = segs[0].lower() if segs else ""
        if seg and seg not in ("p", "reel", "explore", "accounts"):
            return ("instagram", f"https://instagram.com/{seg}")
        return None
    if host in ("tiktok.com", "m.tiktok.com"):
        seg = segs[0].lower() if segs else ""
        if seg.startswith("@") and len(seg) > 1:
            return ("tiktok", f"https://www.tiktok.com/{seg}")
        return None
    if host in ("threads.net", "threads.com"):
        seg = segs[0].lower() if segs else ""
        if seg.startswith("@") and len(seg) > 1:
            return ("threads", f"https://www.threads.net/{seg}")
        return None
    if host == "bsky.app" and len(segs) >= 2 and segs[0] == "profile":
        return ("bluesky", f"https://bsky.app/profile/{segs[1]}")
    if host in ("facebook.com", "fb.com"):
        seg = segs[0].lower() if segs else ""
        if seg and seg not in ("sharer", "share", "dialog", "groups", "events", "watch", "marketplace", "plugins"):
            return ("facebook", f"https://www.facebook.com/{segs[0]}")
        return None
    if host == "crunchbase.com" and path.startswith("organization/"):
        return ("crunchbase", u)
    if host == "wellfound.com" and path.startswith("company/"):
        return ("wellfound", u)
    if allow_personal:
        if host.endswith(".substack.com"):
            return ("substack", u)
        if host == "medium.com" and segs and segs[0].startswith("@"):
            return ("medium", f"https://medium.com/{segs[0]}")
        if host == "twitch.tv" and segs and segs[0].lower() not in ("directory", "videos", "downloads", "jobs"):
            return ("twitch", f"https://www.twitch.tv/{segs[0].lower()}")
        if is_biolink_url(u):
            if segs and segs[0].lower() in ("s", "about", "privacy", "terms", "help", "blog", "pricing", "login", "signup", "register", "support", "trust"):
                return None
            key = "linktree" if host == "linktr.ee" else "biolink"
            return (key, u)
    return None


class FreeToolkitBase:
    """Base async HTTP + browser-impersonated session manager and per-run caches/telemetry."""

    def __init__(self, settings: Settings | None = None, telemetry: RunTelemetry | None = None):
        self.cfg = settings or get_settings()
        self.telemetry = telemetry or RunTelemetry()
        self.http = httpx.AsyncClient(
            timeout=12.0,
            follow_redirects=True,
            headers={"User-Agent": "StartupJobsIntel/3.3 (+https://github.com)"},
        )
        self.curl = CurlAsyncSession(impersonate="chrome", timeout=10)
        self._x_cache: dict[str, dict[str, Any]] = {}
        self._search_cache: dict[str, list[dict[str, str]]] = {}

    async def aclose(self) -> None:
        await self.http.aclose()
        await self.curl.close()

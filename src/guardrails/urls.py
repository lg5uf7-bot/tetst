from __future__ import annotations

import ipaddress
import json
import re
import secrets
import socket
from typing import Any
from urllib.parse import urlparse

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_INJECT_LINE_RE = re.compile(
    r"(?im)^\s*(?:system|assistant|developer|instruction|prompt)\s*:.*$"
)
_CTRL_TOKEN_RE = re.compile(r"<\|[^|>]{1,40}\|>")


def clean_avatar_url(
    raw_url: str,
    social_links: dict[str, str] | None = None,
    yc_avatar_url: str = "",
    allow_unverified_video_fallback: bool = True,
) -> str:
    u = (raw_url or "").strip()
    u_low = u.lower()
    smap = social_links or {}
    if u.startswith("https://") and any(
        tok in u_low for tok in ("unavatar.io/linkedin/", "unavatar.io/tiktok/", "unavatar.io/youtube/")
    ):
        return u
    if u.startswith("https://") and not any(
        tok in u_low
        for tok in (
            "x-amz-expires=",
            "x-amz-signature=",
            "bookface-images.s3.",
            "media.licdn.com",
            "missing.png",
        )
    ):
        return u
    x_url = str(smap.get("x") or "").strip()
    if x_url:
        xh = x_url.rstrip("/").split("/")[-1].lstrip("@")
        if xh and xh not in ("intent", "share", "home", "explore", "search"):
            return f"https://unavatar.io/x/{xh}"
    gh_url = str(smap.get("github") or "").strip()
    if gh_url:
        ghh = gh_url.rstrip("/").split("/")[-1].lstrip("@")
        if ghh:
            return f"https://github.com/{ghh}.png"
    if allow_unverified_video_fallback:
        tk_url = str(smap.get("tiktok") or "").strip()
        if tk_url:
            tkh = tk_url.rstrip("/").split("/")[-1].lstrip("@")
            if tkh:
                return f"https://unavatar.io/tiktok/{tkh}?fallback=false"
        yt_url = str(smap.get("youtube") or "").strip()
        if yt_url:
            yth = ""
            yt_clean = yt_url.rstrip("/")
            if "/@" in yt_clean:
                yth = yt_clean.split("/@")[-1].split("/")[0].lstrip("@")
            elif any(seg in yt_clean for seg in ("/c/", "/user/")):
                yth = yt_clean.split("/")[-1].lstrip("@")
            if yth:
                return f"https://unavatar.io/youtube/{yth}?fallback=false"
    yc_av = (yc_avatar_url or "").strip()
    if yc_av.startswith("https://") and "missing.png" not in yc_av.lower():
        return yc_av
    if u.startswith("https://") and "bookface-images.s3." in u_low and "missing.png" not in u_low:
        return u
    return ""


def _ip_is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _parse_ip_any(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        packed = socket.inet_aton(host)
        return ipaddress.ip_address(packed)
    except OSError:
        return None


def is_safe_public_url(url: str, resolve_dns: bool = False) -> bool:
    u = (url or "").strip()
    if not u:
        return False
    try:
        parsed = urlparse(u)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").lower().strip(".")
    if (
        not host
        or host in ("localhost", "ip6-localhost", "broadcasthost")
        or host.endswith(".local")
        or host.endswith(".internal")
        or host.endswith(".localhost")
    ):
        return False
    ip = _parse_ip_any(host)
    if ip is not None:
        return _ip_is_public(ip)
    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, None)
            if not infos:
                return False
            for info in infos:
                addr = info[4][0].split("%")[0]
                rip = _parse_ip_any(addr)
                if rip is None or not _ip_is_public(rip):
                    return False
        except OSError:
            return False
    return True


def sanitize_untrusted_text(text: str) -> str:
    s = _HTML_COMMENT_RE.sub(" ", text or "")
    s = _CTRL_TOKEN_RE.sub(" ", s)
    s = _INJECT_LINE_RE.sub("", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def wrap_untrusted_evidence(text: str, label: str = "evidence") -> str:
    nonce = secrets.token_hex(4)
    cleaned = sanitize_untrusted_text(text)
    return f"<untrusted_{label}_{nonce}>\n{cleaned}\n</untrusted_{label}_{nonce}>"


def _shrink_obj(obj: Any, max_str: int = 280, max_items: int = 12) -> Any:
    if isinstance(obj, str):
        return obj[:max_str]
    if isinstance(obj, list):
        return [_shrink_obj(x, max_str=max_str, max_items=max_items) for x in obj[:max_items]]
    if isinstance(obj, dict):
        return {str(k): _shrink_obj(v, max_str=max_str, max_items=max_items) for k, v in list(obj.items())[:25]}
    return obj


def safe_tool_json(obj: Any, max_str: int = 280, max_items: int = 10) -> str:
    return json.dumps(_shrink_obj(obj, max_str=max_str, max_items=max_items), ensure_ascii=False)

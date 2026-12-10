"""Zero-key public X/Twitter profile extraction via mdfromx.com (primary) and xcrap.cc (fallback)."""

from __future__ import annotations

from typing import Any

from .base import clean_plain_text


class XProfileMixin:
    """Provides cached public X profile lookup with permanent pbs.twimg.com avatars and bios."""

    async def fetch_x_profile(self, handle_or_url: str) -> dict[str, Any]:
        """Fetch public X profile, avatar, bio, location, website, and recent posts with zero API keys."""
        if not handle_or_url:
            return {}
        handle = handle_or_url.rstrip("/").split("/")[-1].lstrip("@").split("?")[0].strip().lower()
        if not handle:
            return {}
        if handle in self._x_cache:
            return self._x_cache[handle]

        out: dict[str, Any] = {}
        try:
            r = await self.http.get(
                f"https://mdfromx.com/api/v1/profiles/{handle}",
                params={"format": "json"},
                headers={"Accept": "application/json"},
                timeout=12.0,
            )
            if r.status_code == 200:
                data = r.json()
                prof = data.get("profile") or {}
                if prof.get("screen_name") or prof.get("name"):
                    posts = [
                        clean_plain_text(p.get("text") or "")[:220]
                        for p in (data.get("posts") or [])[:3]
                        if isinstance(p, dict) and p.get("text")
                    ]
                    raw_web = prof.get("website")
                    web_url = (
                        str(raw_web.get("url") or raw_web.get("expanded_url") or "")
                        if isinstance(raw_web, dict)
                        else str(raw_web or "")
                    )
                    out = {
                        "source": "mdfromx",
                        "handle": prof.get("screen_name") or handle,
                        "name": prof.get("name") or "",
                        "bio": clean_plain_text(prof.get("description") or ""),
                        "location": prof.get("location") or "",
                        "avatar_url": prof.get("avatar_url") or "",
                        "website": web_url,
                        "followers": prof.get("followers"),
                        "recent_posts": posts,
                    }
                    self.telemetry.record_tool_call("mdfromx", ok=True)
            elif r.status_code not in (404,):
                self.telemetry.record_tool_call("mdfromx", ok=False, msg=f"@{handle} HTTP {r.status_code}")
            else:
                self.telemetry.record_tool_call("mdfromx", ok=False, msg=f"@{handle} 404")
        except Exception as exc:
            self.telemetry.record_tool_call("mdfromx", ok=False, msg=f"@{handle} {exc}")

        if not out:
            try:
                xr = await self.http.get("https://xcrap.cc/v1/user", params={"username": handle}, timeout=12.0)
                if xr.status_code == 200:
                    prof = xr.json()
                    if prof.get("screen_name") or prof.get("name"):
                        raw_web = prof.get("website")
                        web_url = (
                            str(raw_web.get("url") or raw_web.get("expanded_url") or "")
                            if isinstance(raw_web, dict)
                            else str(raw_web or "")
                        )
                        out = {
                            "source": "xcrap",
                            "handle": prof.get("screen_name") or handle,
                            "name": prof.get("name") or "",
                            "bio": clean_plain_text(prof.get("description") or ""),
                            "location": prof.get("location") or "",
                            "avatar_url": prof.get("avatar_url") or "",
                            "website": web_url,
                            "followers": prof.get("followers"),
                            "recent_posts": [],
                        }
                        self.telemetry.record_tool_call("xcrap", ok=True)
                elif xr.status_code not in (404,):
                    self.telemetry.record_tool_call("xcrap", ok=False, msg=f"@{handle} HTTP {xr.status_code}")
            except Exception as exc:
                self.telemetry.record_tool_call("xcrap", ok=False, msg=f"@{handle} {exc}")

        if out:
            self.telemetry.mdfromx_ok += 1
        self._x_cache[handle] = out
        return out

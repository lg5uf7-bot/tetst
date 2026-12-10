"""Y Combinator seed catalog (yc-oss) and company data-page scraping tools."""

from __future__ import annotations

import html as hl
import json
import re
from typing import Any

from .base import classify_social_url, clean_person_name, clean_plain_text

YC_OSS_ALL_URL = "https://yc-oss.github.io/api/companies/all.json"


class YCMixin:
    """Provides YC OSS catalog retrieval and YC company data-page extraction."""

    async def fetch_yc_oss_all(self) -> list[dict[str, Any]]:
        """Fetch full public YC company catalog from yc-oss."""
        try:
            r = await self.http.get(YC_OSS_ALL_URL, timeout=45.0)
            r.raise_for_status()
            data = r.json()
            self.telemetry.record_tool_call("yc_oss", ok=True)
            return data if isinstance(data, list) else []
        except Exception as exc:
            self.telemetry.record_tool_call("yc_oss", ok=False, msg=str(exc))
            raise

    async def fetch_yc_data_page(self, yc_slug: str) -> dict[str, Any]:
        """Extract founders, socials, batch, team size, and description from YC's Inertia data-page JSON."""
        if not yc_slug:
            return {}
        url = f"https://www.ycombinator.com/companies/{yc_slug}"
        try:
            r = await self.curl.get(url, allow_redirects=True)
            if r.status_code != 200:
                self.telemetry.record_tool_call("yc_data_page", ok=False, msg=f"{yc_slug} HTTP {r.status_code}")
                return {}
            m = re.search(r'data-page="([^"]+)"', r.text)
            if not m:
                self.telemetry.record_tool_call("yc_data_page", ok=False, msg=f"{yc_slug} missing data-page")
                return {}
            payload = json.loads(hl.unescape(m.group(1)))
            comp = payload.get("props", {}).get("company", {}) or {}
            founders = []
            for f in comp.get("founders") or []:
                if not isinstance(f, dict) or not f.get("full_name"):
                    continue
                social_map: dict[str, str] = {}
                if f.get("linkedin_url"):
                    c = classify_social_url(str(f["linkedin_url"]), allow_personal=True)
                    social_map["linkedin"] = c[1] if c else str(f["linkedin_url"]).strip()
                if f.get("twitter_url"):
                    c = classify_social_url(str(f["twitter_url"]), allow_personal=True)
                    social_map["x"] = c[1] if c else str(f["twitter_url"]).strip()
                yc_av = str(f.get("avatar_thumb_url") or "").strip()
                if not yc_av.startswith("https://") or "missing.png" in yc_av:
                    yc_av = ""
                founders.append(
                    {
                        "full_name": clean_person_name(f.get("full_name", "")),
                        "title": f.get("title") or "Founder",
                        "social_links": social_map,
                        "linkedin_url": social_map.get("linkedin", ""),
                        "twitter_url": social_map.get("x", ""),
                        "yc_avatar_url": yc_av,
                        "bio": clean_plain_text(f.get("founder_bio") or ""),
                        "source": "yc_data_page",
                    }
                )

            comp_socials: dict[str, str] = {}
            for k_yc, k_out in (
                ("linkedin_url", "linkedin"),
                ("twitter_url", "x"),
                ("github_url", "github"),
                ("cb_url", "crunchbase"),
            ):
                val = comp.get(k_yc)
                if val:
                    c = classify_social_url(str(val))
                    if c:
                        comp_socials[k_out] = c[1]

            self.telemetry.record_tool_call("yc_data_page", ok=True)
            return {
                "yc_url": url,
                "founders": founders,
                "github_url": comp.get("github_url") or "",
                "company_socials": comp_socials,
                "year_founded": comp.get("year_founded"),
                "team_size": comp.get("team_size"),
                "long_description": clean_plain_text(comp.get("long_description") or ""),
                "tags": comp.get("tags") or [],
                "batch_name": comp.get("batch_name") or "",
            }
        except Exception as exc:
            self.telemetry.record_tool_call("yc_data_page", ok=False, msg=str(exc))
            return {}

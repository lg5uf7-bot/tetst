"""Wikipedia infobox extraction for startup founders and key executives."""

from __future__ import annotations

import re
from typing import Any

from rapidfuzz import fuzz

from .base import clean_person_name


class WikipediaMixin:
    """Provides domain-verified Wikipedia infobox lookup for founders and executives."""

    async def fetch_wikipedia_founders(self, company_name: str, domain: str) -> list[dict[str, Any]]:
        """Query Wikipedia API and extract verified founder/executive names from company infoboxes."""
        try:
            r = await self.http.get(
                "https://en.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": f'"{company_name}"', "srlimit": 3, "format": "json"},
            )
            if r.status_code != 200:
                return []
            hits = r.json().get("query", {}).get("search", [])
            if not hits:
                return []
            title = hits[0]["title"]
            if fuzz.token_sort_ratio(company_name.lower(), title.lower().split("(")[0].strip()) < 75:
                return []
            raw = await self.http.get(
                "https://en.wikipedia.org/w/api.php",
                params={"action": "query", "prop": "revisions", "rvprop": "content", "titles": title, "format": "json", "rvslots": "main"},
            )
            pages = raw.json().get("query", {}).get("pages", {})
            wikitext = ""
            for p in pages.values():
                wikitext = p.get("revisions", [{}])[0].get("slots", {}).get("main", {}).get("*", "")
                break
            if not wikitext:
                return []
            web_m = re.search(r"\|\s*(?:website|url)\s*=\s*([^\n]+)", wikitext, re.I)
            if web_m and domain and domain.split(".")[0] not in web_m.group(1).lower():
                return []

            out: list[dict[str, Any]] = []
            for field, role_lbl in (("founder", "Founder"), ("founders", "Founder"), ("key_people", "Executive")):
                m = re.search(rf"\|\s*{field}\s*=\s*(.+?)(?=\n\s*\||\n\s*\}}\}})", wikitext, re.S | re.I)
                if not m:
                    continue
                block = re.sub(r"<br\s*/?>", "\n", m.group(1), flags=re.I)
                block = re.sub(r"\[\[([^|\]]+\|)?([^\]]+)\]\]", r"\2", block)
                block = re.sub(r"<[^>]+>|\{\{[^}]+\}\}", " ", block)
                for line in re.split(r"[\n,*•]+", block):
                    line = re.sub(r"\s+", " ", line).strip(" ;")
                    if not line or len(line) < 3 or len(line) > 85:
                        continue
                    if field == "key_people" and not re.search(r"\((?:[^)]*(?:CEO|Founder|Co-founder|President)[^)]*)\)", line, re.I):
                        continue
                    role_m = re.search(r"\(([^)]+)\)", line)
                    name_part = clean_person_name(re.sub(r"\([^)]*\)", "", line).strip())
                    if 2 <= len(name_part.split()) <= 4:
                        out.append(
                            {
                                "full_name": name_part,
                                "title": role_m.group(1).strip() if role_m else role_lbl,
                                "source": "wikipedia_infobox",
                                "evidence_url": f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}",
                            }
                        )
            self.telemetry.record_tool_call("wikipedia", ok=True)
            return out[:10]
        except Exception:
            self.telemetry.record_tool_call("wikipedia", ok=False)
            return []

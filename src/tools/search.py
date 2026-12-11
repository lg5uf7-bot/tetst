"""Free web search waterfall (TinySearch -> Tavily -> Serper -> ddgs) and optional Monid LinkedIn search."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from ddgs import DDGS


class SearchMixin:
    """Provides cached web search across TinySearch (12,000/day free), optional keys, and ddgs."""

    _ddg_cooldown_until: float = 0.0
    _ddg_consec_fails: int = 0

    async def web_search_waterfall(self, query: str, num: int = 5) -> list[dict[str, str]]:
        """Execute a cached search query across TinySearch, Tavily, Serper, and keyless ddgs."""
        qkey = f"{query.strip().lower()}|{num}"
        if qkey in self._search_cache:
            return self._search_cache[qkey]

        if self.cfg.tinyfish_api_key:
            self.telemetry.tinysearch_calls += 1
            try:
                r = await self.http.get(
                    "https://api.search.tinyfish.ai",
                    headers={"X-API-Key": self.cfg.tinyfish_api_key},
                    params={"query": query, "num_results": num},
                    timeout=15.0,
                )
                if r.status_code == 200:
                    rows = r.json().get("results") or []
                    if rows:
                        self.telemetry.tinysearch_ok += 1
                        self.telemetry.record_tool_call("tinysearch", ok=True)
                        out = [
                            {
                                "title": str(x.get("title") or ""),
                                "url": str(x.get("url") or ""),
                                "snippet": str(x.get("snippet") or ""),
                            }
                            for x in rows[:num]
                        ]
                        self._search_cache[qkey] = out
                        return out
                    self.telemetry.record_tool_call("tinysearch", ok=True)
                else:
                    self.telemetry.record_tool_call("tinysearch", ok=False, msg=f"HTTP {r.status_code}: {r.text[:120]}")
            except Exception as exc:
                self.telemetry.record_tool_call("tinysearch", ok=False, msg=str(exc))

        if self.cfg.tavily_api_key:
            try:
                r = await self.http.post(
                    "https://api.tavily.com/search",
                    json={"api_key": self.cfg.tavily_api_key, "query": query, "max_results": num},
                )
                if r.status_code == 200:
                    rows = r.json().get("results") or []
                    if rows:
                        out = [
                            {"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")[:300]}
                            for x in rows[:num]
                        ]
                        self._search_cache[qkey] = out
                        return out
            except Exception:
                pass

        if self.cfg.serper_api_key:
            try:
                r = await self.http.post(
                    "https://google.serper.dev/search",
                    headers={"X-API-KEY": self.cfg.serper_api_key},
                    json={"q": query, "num": num},
                )
                if r.status_code == 200:
                    rows = r.json().get("organic") or []
                    if rows:
                        out = [
                            {"title": x.get("title", ""), "url": x.get("link", ""), "snippet": x.get("snippet", "")}
                            for x in rows[:num]
                        ]
                        self._search_cache[qkey] = out
                        return out
            except Exception:
                pass

        if time.time() >= getattr(self, "_ddg_cooldown_until", 0.0):
            try:
                def _run_ddg() -> list[dict[str, str]]:
                    rows = DDGS(timeout=6).text(query, max_results=num)
                    return [
                        {"title": str(x.get("title") or ""), "url": str(x.get("href") or ""), "snippet": str(x.get("body") or "")}
                        for x in (rows or [])
                    ]

                out = await asyncio.wait_for(asyncio.to_thread(_run_ddg), timeout=7.5)
                self._ddg_consec_fails = 0
                self.telemetry.record_tool_call("ddgs", ok=bool(out))
                if out:
                    self._search_cache[qkey] = out
                    return out
            except Exception as exc:
                self._ddg_consec_fails = getattr(self, "_ddg_consec_fails", 0) + 1
                if self._ddg_consec_fails >= 3:
                    self._ddg_cooldown_until = time.time() + 45.0
                if "no results found" not in str(exc).lower():
                    self.telemetry.record_tool_call("ddgs", ok=False, msg=str(exc))
                else:
                    self.telemetry.record_tool_call("ddgs", ok=True)

        try:
            ctx_headers = {"Accept": "application/json"}
            if self.cfg.context_dev_api_key:
                ctx_headers["Authorization"] = f"Bearer {self.cfg.context_dev_api_key}"
            ctx_params = {"q": query, "num": min(max(1, num), 10)}
            cr = await self.http.get(
                "https://s.context.dev/",
                headers=ctx_headers,
                params=ctx_params,
                timeout=15.0,
            )
            if cr.status_code == 429:
                cr = await self.http.get(
                    "https://s.context.dev/",
                    headers=ctx_headers,
                    params=ctx_params,
                    timeout=15.0,
                )
            if cr.status_code == 200:
                payload = cr.json()
                rows = payload.get("data") or payload.get("results") or []
                if rows:
                    self.telemetry.record_tool_call("context_search", ok=True)
                    out = [
                        {
                            "title": str(x.get("title") or ""),
                            "url": str(x.get("url") or ""),
                            "snippet": str(x.get("description") or x.get("snippet") or "")[:300],
                        }
                        for x in rows[:num]
                    ]
                    self._search_cache[qkey] = out
                    return out
        except Exception:
            pass

        return []

    async def fetch_hn_context(self, name: str, domain: str) -> list[dict[str, Any]]:
        hits: list[dict[str, Any]] = []
        for q in (domain, f'"Launch HN" "{name}"'):
            if not q.strip():
                continue
            try:
                r = await self.http.get(
                    "https://hn.algolia.com/api/v1/search",
                    params={"query": q, "tags": "story", "hitsPerPage": 3},
                    timeout=8.0,
                )
                if r.status_code == 200:
                    for h in r.json().get("hits") or []:
                        title = str(h.get("title") or "").strip()
                        url = str(h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID', '')}")
                        txt = str(h.get("story_text") or "")[:500]
                        if title and (domain.lower() in url.lower() or name.lower() in title.lower()):
                            hits.append({"title": title, "url": url, "text": txt, "points": int(h.get("points") or 0)})
                    if hits:
                        self.telemetry.record_tool_call("hn_algolia", ok=True)
                        break
            except Exception:
                pass
        return hits[:3]

    async def monid_linkedin_search(self, company_name: str, title: str = "Founder CEO") -> list[dict[str, Any]]:
        """Optional Monid LinkedIn people-search endpoint."""
        if not self.cfg.monid_api_key or not company_name:
            return []
        try:
            r = await self.http.post(
                "https://api.monid.ai/v1/run",
                headers={"Authorization": f"Bearer {self.cfg.monid_api_key}"},
                json={"provider": "sft", "endpoint": "/free/linkedin/search", "input": {"company": company_name, "title": title, "limit": 10}},
            )
            if r.status_code == 200:
                data = r.json()
                return data.get("results") or data.get("data") or []
        except Exception:
            pass
        return []

"""Multi-Source Search Corroborator (TinyFish 12k/day -> Tavily -> Serper -> Exa MCP Fallback, Zero Context.dev)."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse

from sources.web_fetcher import ATS_URL_PATTERNS, cached_http


def search_tinyfish(query: str, num_results: int = 5) -> tuple[list[dict], bool]:
    key = os.getenv("TINYFISH_API_KEY", "").strip()
    if not key:
        return [], False
    qs = urllib.parse.urlencode({"query": query, "num_results": num_results})
    url = f"https://api.search.tinyfish.ai?{qs}"
    r = cached_http("GET", url, {"X-API-Key": key, "User-Agent": "v5-pipeline/1.0"}, timeout=15)
    if r["code"] == 429:
        return [], True
    if r["code"] != 200:
        return [], False
    try:
        rows = json.loads(r["body"]).get("results") or []
    except Exception:
        return [], False
    return [
        {
            "title": str(x.get("title") or ""),
            "url": str(x.get("url") or ""),
            "snippet": str(x.get("snippet") or "")[:1000],
            "provider": "tinyfish",
        }
        for x in rows[:num_results]
    ], False


def search_tavily(query: str, num_results: int = 5) -> tuple[list[dict], bool]:
    key = os.getenv("TAVILY_API_KEY", "").strip()
    if not key:
        return [], False
    body = json.dumps({"api_key": key, "query": query, "max_results": num_results}).encode()
    r = cached_http("POST", "https://api.tavily.com/search", {"Content-Type": "application/json"}, body, timeout=15)
    if r["code"] == 429:
        return [], True
    if r["code"] != 200:
        return [], False
    try:
        rows = json.loads(r["body"]).get("results") or []
    except Exception:
        return [], False
    return [
        {
            "title": str(x.get("title") or ""),
            "url": str(x.get("url") or ""),
            "snippet": str(x.get("content") or "")[:1000],
            "provider": "tavily",
        }
        for x in rows[:num_results]
    ], False


def search_serper(query: str, num_results: int = 5) -> tuple[list[dict], bool]:
    key = os.getenv("SERPER_API_KEY", "").strip()
    if not key:
        return [], False
    body = json.dumps({"q": query, "num": num_results}).encode()
    r = cached_http("POST", "https://google.serper.dev/search", {"X-API-KEY": key, "Content-Type": "application/json"}, body, timeout=15)
    if r["code"] == 429:
        return [], True
    if r["code"] != 200:
        return [], False
    try:
        rows = json.loads(r["body"]).get("organic") or []
    except Exception:
        return [], False
    return [
        {
            "title": str(x.get("title") or ""),
            "url": str(x.get("link") or ""),
            "snippet": str(x.get("snippet") or "")[:1000],
            "provider": "serper",
        }
        for x in rows[:num_results]
    ], False


def search_exa_mcp(query: str, num_results: int = 5) -> list[dict]:
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "web_search_exa", "arguments": {"query": query, "numResults": num_results}},
    }
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": "v5-pipeline/1.0"}
    body_bytes = json.dumps(payload).encode()
    r = cached_http("POST", "https://mcp.exa.ai/mcp", headers, body_bytes, timeout=14)
    if r["code"] == 429:
        time.sleep(1.5)
        r = cached_http("POST", "https://mcp.exa.ai/mcp", headers, body_bytes, use_cache=True, timeout=14)
    if r["code"] != 200:
        return []
    raw = r["body"]
    results = []
    text_blocks = []
    for line in raw.splitlines():
        if line.startswith("data: "):
            try:
                obj = json.loads(line[6:])
                for item in ((obj.get("result") or {}).get("content") or []):
                    if item.get("type") == "text":
                        text_blocks.append(item.get("text") or "")
            except Exception:
                pass
    if not text_blocks:
        try:
            obj = json.loads(raw)
            for item in ((obj.get("result") or {}).get("content") or []):
                if item.get("type") == "text":
                    text_blocks.append(item.get("text") or "")
        except Exception:
            text_blocks.append(raw)

    joined = "\n".join(text_blocks)
    chunks = re.split(r"\n(?=Title:\s)", joined)
    for ch in chunks:
        t_m = re.search(r"Title:\s*(.+)", ch)
        u_m = re.search(r"URL:\s*(\S+)", ch)
        txt_m = re.search(r"Text:\s*([\s\S]+)", ch)
        if t_m or u_m:
            results.append({
                "title": (t_m.group(1).strip() if t_m else ""),
                "url": (u_m.group(1).strip() if u_m else ""),
                "snippet": (txt_m.group(1).strip()[:1200] if txt_m else ch[:800]),
                "provider": "exa_mcp",
            })
    return results[:num_results]


def search_waterfall(query: str, num_results: int = 5) -> tuple[list[dict], bool, str]:
    """Keyed-first search waterfall: TinyFish -> Tavily -> Serper -> Exa MCP."""
    for fn, pname in ((search_tinyfish, "tinyfish"), (search_tavily, "tavily"), (search_serper, "serper")):
        hits, hit_429 = fn(query, num_results=num_results)
        if hits:
            return hits, False, pname
        if hit_429:
            continue
    exa_hits = search_exa_mcp(query, num_results=num_results)
    if exa_hits:
        return exa_hits, False, "exa_mcp"
    return [], False, "none"


def search_dual(query: str, max_results: int = 5) -> list[dict]:
    """Backward-compatible helper returning merged hits without Context.dev dependency."""
    hits, _, _ = search_waterfall(query, num_results=max_results)
    return hits


def corroborate_startup_search(name: str, domain: str, yc_batch: str | None, founders: list[str]) -> dict:
    """Gather targeted search evidence for funding, careers/ATS, and founder status/identity."""
    batch_tok = f'"{yc_batch}"' if yc_batch else '"Y Combinator"'
    funding_q = f'"{name}" ({domain} OR {batch_tok}) funding raised seed pre-seed'
    careers_q = f'"{name}" (careers OR jobs OR hiring) (site:jobs.ashbyhq.com OR site:jobs.dover.com OR site:app.dover.com OR site:boards.greenhouse.io OR site:ats.rippling.com OR site:jobs.lever.co OR site:workatastartup.com OR site:{domain})'

    funding_hits = search_dual(funding_q, max_results=5)
    time.sleep(0.1)
    careers_hits = search_dual(careers_q, max_results=5)

    discovered_ats = []
    for h in careers_hits:
        u = h.get("url") or ""
        for prov, pat in ATS_URL_PATTERNS:
            m = pat.search(u)
            if m:
                slug = m.group(1).strip("/")
                if slug and slug not in ("embed", "jobs", "apply", "company", "companies"):
                    discovered_ats.append({"provider": prov, "slug": slug, "url": u, "title": h.get("title", ""), "source": f"search:{h['provider']}"})

    founder_evidence = {}
    for fname in founders[:4]:
        fq = f'"{fname}" "{name}" OR "{domain}" linkedin'
        hits = search_dual(fq, max_results=4)
        founder_evidence[fname] = hits
        time.sleep(0.1)

    return {
        "funding_hits": funding_hits,
        "careers_hits": careers_hits,
        "discovered_ats": discovered_ats,
        "founder_evidence": founder_evidence,
    }

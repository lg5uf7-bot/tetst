"""HTTP/TLS scraping waterfall with keyless & keyed fallbacks, <nav> stripping, JSON-LD, and parked-domain detection."""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any
from urllib.parse import urljoin, urlparse

try:
    import extruct
except ImportError:
    extruct = None
import httpx
from curl_cffi import requests as cffi_requests
from selectolax.lexbor import LexborHTMLParser

DEFAULT_UA = "StartupJobsPipeline/6.0 (contact: pipeline-ops@startupjobs.dev)"

PARKED_MARKERS = (
    "domain is for sale",
    "buy this domain",
    "namebright",
    "godaddy",
    "sedoparking",
    "dan.com",
    "hugedomains",
    "coming soon",
    "parked free",
    "is for sale!",
)

EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")


def canonical_domain(url: str | None) -> str:
    if not url:
        return ""
    u = url.strip()
    if not u.startswith(("http://", "https://")):
        u = f"https://{u}"
    host = urlparse(u).netloc.lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def parse_clean_html(raw_html: str, base_url: str) -> dict[str, Any]:
    tree = LexborHTMLParser(raw_html)
    title = tree.css_first("title").text(strip=True) if tree.css_first("title") else ""

    meta_desc = ""
    for sel in ('meta[name="description"]', 'meta[property="og:description"]', 'meta[name="twitter:description"]'):
        el = tree.css_first(sel)
        if el and el.attributes.get("content"):
            meta_desc = " ".join(el.attributes["content"].split())
            if len(meta_desc) > 20:
                break

    h1 = " ".join(tree.css_first("h1").text(separator=" ").split()) if tree.css_first("h1") else ""
    links = []
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if href:
            links.append(urljoin(base_url, href) if href.startswith("/") else href)

    if extruct is not None:
        try:
            meta = extruct.extract(raw_html, base_url=base_url, syntaxes=["json-ld", "opengraph"], errors="ignore")
        except Exception:
            meta = {"json-ld": [], "opengraph": []}
    else:
        ld_items = []
        for s in tree.css('script[type="application/ld+json"]'):
            try:
                val = json.loads(s.text())
                if isinstance(val, list):
                    ld_items.extend(val)
                elif isinstance(val, dict):
                    ld_items.append(val)
            except Exception:
                pass
        meta = {"json-ld": ld_items, "opengraph": []}

    for n in tree.css("script, style, noscript, header, nav, footer, aside, svg"):
        n.decompose()
    clean_body = " ".join(tree.body.text(separator=" ").split())[:3000] if tree.body else ""

    combined_low = f"{title} {clean_body[:400]}".lower()
    is_parked = any(pm in combined_low for pm in PARKED_MARKERS) and len(clean_body) < 500
    emails = sorted({e for e in EMAIL_RE.findall(raw_html[:120000]) if not e.endswith((".png", ".jpg", ".svg"))})[:5]

    return {
        "title": title,
        "meta_desc": meta_desc,
        "h1": h1,
        "clean_text": "" if is_parked else clean_body,
        "links": links,
        "json_ld": meta.get("json-ld", [])[:5],
        "opengraph": meta.get("opengraph", [])[:2],
        "emails": emails,
        "is_parked": is_parked,
        "raw_html": raw_html[:120000],
    }


async def fetch_page_waterfall(client: httpx.AsyncClient, url: str) -> dict[str, Any]:
    """Waterfall: curl_cffi -> md.replynodes.com -> mareliberum.dev -> r.jina.ai -> keyed proxies."""
    if not url or not url.startswith(("http://", "https://")):
        return {"ok": False, "method": "no_url", "is_parked": False}

    # 1. Static TLS-impersonated curl_cffi
    try:
        r = await asyncio.to_thread(cffi_requests.get, url, impersonate="chrome", timeout=12)
        if r.status_code == 200 and len(r.text) > 250 and "Just a moment..." not in r.text[:400]:
            parsed = parse_clean_html(r.text, str(r.url))
            return {"ok": True, "method": "curl_cffi", "final_url": str(r.url), "status": 200, **parsed}
    except Exception:
        pass

    # 2. Markdown Readers (Jina supports JINA_API_KEY for 500 RPM)
    jina_key = os.getenv("JINA_API_KEY")
    for method, prefix, hdrs in (
        ("replynodes_md", "https://md.replynodes.com/", {}),
        ("mareliberum", "https://mareliberum.dev/r/", {}),
        ("jina", "https://r.jina.ai/", {"Authorization": f"Bearer {jina_key}"} if jina_key else {}),
    ):
        try:
            rr = await client.get(f"{prefix}{url}", headers=hdrs, timeout=14)
            txt = rr.text
            if rr.status_code == 200 and len(txt) > 150 and "Just a moment" not in txt[:250] and "No text could be extracted" not in txt[:250]:
                links = re.findall(r"https?://[^\s\)\"'>]+", txt)
                is_parked = any(pm in txt.lower() for pm in PARKED_MARKERS) and len(txt) < 550
                return {
                    "ok": True,
                    "method": method,
                    "final_url": url,
                    "status": 200,
                    "title": "",
                    "meta_desc": "",
                    "h1": "",
                    "clean_text": "" if is_parked else txt[:3000],
                    "links": links,
                    "json_ld": [],
                    "emails": sorted(set(EMAIL_RE.findall(txt)))[:5],
                    "is_parked": is_parked,
                    "raw_html": "",
                }
        except Exception:
            pass

    # 3. Keyed Scrapers (WebScrapingAPI -> TinyFish -> Firecrawl)
    ws_key = os.getenv("WEBSCRAPINGAPI_KEY")
    if ws_key:
        try:
            wr = await client.get("https://api.webscrapingapi.dev/v1/scrape", params={"api_key": ws_key, "url": url, "format": "html"}, timeout=20)
            if wr.status_code == 200 and len(wr.text) > 250:
                return {"ok": True, "method": "webscrapingapi", "final_url": url, "status": 200, **parse_clean_html(wr.text, url)}
        except Exception:
            pass

    tf_key = os.getenv("TINYFISH_API_KEY")
    if tf_key:
        try:
            tr = await client.post(
                "https://agent.tinyfish.ai/v1/automation/run",
                headers={"X-API-Key": tf_key, "Content-Type": "application/json"},
                json={"url": url, "goal": "Extract the page text, company summary, and any careers or ATS links as JSON."},
                timeout=35,
            )
            if tr.status_code == 200:
                payload = tr.json()
                txt = json.dumps(payload.get("result") or payload)
                if len(txt) > 80:
                    return {
                        "ok": True, "method": "tinyfish", "final_url": url, "status": 200,
                        "title": "", "meta_desc": "", "h1": "", "clean_text": txt[:3000],
                        "links": re.findall(r"https?://[^\s\)\"'>\\]+", txt), "json_ld": [], "emails": [], "is_parked": False, "raw_html": "",
                    }
        except Exception:
            pass

    fc_key = os.getenv("FIRECRAWL_API_KEY")
    if fc_key:
        try:
            fr = await client.post(
                "https://api.firecrawl.dev/v1/scrape",
                headers={"Authorization": f"Bearer {fc_key}"},
                json={"url": url, "formats": ["markdown"]},
                timeout=25,
            )
            if fr.status_code == 200:
                md = (fr.json().get("data") or {}).get("markdown") or ""
                if md:
                    return {
                        "ok": True, "method": "firecrawl", "final_url": url, "status": 200,
                        "title": "", "meta_desc": "", "h1": "", "clean_text": md[:3000],
                        "links": re.findall(r"https?://[^\s\)\"'>]+", md), "json_ld": [], "emails": [], "is_parked": False, "raw_html": "",
                    }
        except Exception:
            pass

    return {"ok": False, "method": "all_failed", "is_parked": False, "links": [], "json_ld": [], "emails": []}


async def tavily_search(client: httpx.AsyncClient, query: str, max_results: int = 3) -> tuple[list[dict[str, str]], str | None]:
    """Keyed Tavily web search (1,000 free/month) for ATS discovery & founder enrichment."""
    key = os.getenv("TAVILY_API_KEY")
    if not key:
        return [], "no_key"
    try:
        r = await client.post(
            "https://api.tavily.com/search",
            json={"api_key": key, "query": query, "max_results": max_results, "search_depth": "basic"},
            timeout=15,
        )
        if r.status_code == 200:
            return [
                {"url": res.get("url", ""), "text": (res.get("content") or "")[:500]}
                for res in (r.json().get("results") or [])
                if res.get("url")
            ], None
        return [], f"HTTP {r.status_code}"
    except Exception as exc:
        return [], str(exc)[:160]


async def fetch_waas_company_meta(client: httpx.AsyncClient, yc_slug: str) -> dict[str, Any] | None:
    """Fetch ONLY company ATS hints + founder profiles from workatastartup.com/companies/{slug} data-page (never scrape WaaS job pages)."""
    if not yc_slug:
        return None
    try:
        r = await asyncio.to_thread(cffi_requests.get, f"https://www.workatastartup.com/companies/{yc_slug}", impersonate="chrome", timeout=12)
        if r.status_code != 200:
            return None
        tree = LexborHTMLParser(r.text)
        el = tree.css_first("[data-page]")
        if not el or not el.attributes.get("data-page"):
            return None
        dp = json.loads(el.attributes["data-page"])
        comp = ((dp.get("props") or {}).get("company") or {}) if isinstance(dp, dict) else {}
        if not comp:
            return None
        links = []
        for k in ("jobsUrl", "careersUrl", "website"):
            if comp.get(k):
                links.append(str(comp[k]))
        return {"founders": comp.get("founders") or [], "links": links}
    except Exception:
        return None


async def fetch_sec_form_d_for_company(client: httpx.AsyncClient, company_name: str) -> bytes | None:
    """Query SEC EDGAR full-text search for Form D filings and return primary XML bytes if found."""
    if not company_name:
        return None
    try:
        hdrs = {"User-Agent": DEFAULT_UA}
        r = await client.get(
            "https://efts.sec.gov/LATEST/search-index",
            params={"q": f'"{company_name}"', "forms": "D"},
            headers=hdrs,
            timeout=12,
        )
        if r.status_code != 200:
            return None
        hits = (r.json().get("hits") or {}).get("hits") or []
        if not hits:
            return None
        h0 = hits[0]
        adsh = (h0.get("_source") or {}).get("adsh") or ""
        ciks = (h0.get("_source") or {}).get("ciks") or []
        if not adsh or not ciks:
            return None
        cik_num = str(int(ciks[0]))
        adsh_nodash = adsh.replace("-", "")
        xr = await client.get(f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{adsh_nodash}/primary_doc.xml", headers=hdrs, timeout=12)
        if xr.status_code == 200 and b"<edgarSubmission" in xr.content[:300]:
            return xr.content
    except Exception:
        pass
    return None


async def fetch_with_etag(
    client: httpx.AsyncClient,
    url: str,
    prev_etag: str | None = None,
    prev_last_modified: str | None = None,
    timeout: int = 18,
) -> dict[str, Any]:
    """Conditional HTTP GET supporting ETag / Last-Modified (304 Not Modified)."""
    hdrs: dict[str, str] = {"User-Agent": DEFAULT_UA}
    if prev_etag:
        hdrs["If-None-Match"] = prev_etag
    if prev_last_modified:
        hdrs["If-Modified-Since"] = prev_last_modified
    try:
        r = await client.get(url, headers=hdrs, timeout=timeout, follow_redirects=True)
        if r.status_code == 304:
            return {"status": 304, "not_modified": True, "content": b"", "etag": prev_etag, "last_modified": prev_last_modified}
        return {
            "status": r.status_code,
            "not_modified": False,
            "content": r.content if r.status_code == 200 else b"",
            "etag": r.headers.get("etag"),
            "last_modified": r.headers.get("last-modified"),
            "error": None if r.status_code == 200 else f"HTTP {r.status_code}",
        }
    except Exception as exc:
        return {"status": 0, "not_modified": False, "content": b"", "etag": None, "last_modified": None, "error": str(exc)[:140]}


async def fetch_wikidata_id(client: httpx.AsyncClient, domain: str) -> str | None:
    """Lookup Wikidata QID by official website domain."""
    if not domain:
        return None
    try:
        sparql = f'SELECT ?item WHERE {{ ?item wdt:P856 ?url . FILTER(CONTAINS(LCASE(STR(?url)), "{domain.lower()}")) }} LIMIT 1'
        r = await client.get(
            "https://query.wikidata.org/sparql",
            params={"query": sparql, "format": "json"},
            headers={"User-Agent": DEFAULT_UA, "Accept": "application/sparql-results+json"},
            timeout=12,
        )
        if r.status_code == 200:
            bindings = (r.json().get("results") or {}).get("bindings") or []
            if bindings:
                uri = bindings[0]["item"]["value"]
                return uri.rstrip("/").split("/")[-1]
    except Exception:
        pass
    return None

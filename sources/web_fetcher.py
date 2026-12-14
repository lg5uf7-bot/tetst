"""Keyless Adaptive Web & URL-to-Markdown Fetcher with Disk Cache (Zero Browser Needed)."""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from bs4 import BeautifulSoup

CACHE_DIR = Path(__file__).resolve().parent.parent / ".http_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

ATS_URL_PATTERNS = [
    ("ashby", re.compile(r"https?://jobs\.ashbyhq\.com/([a-zA-Z0-9._-]+)", re.I)),
    ("greenhouse", re.compile(r"https?://(?:boards|job-boards)\.greenhouse\.io/([a-zA-Z0-9._-]+)", re.I)),
    ("lever", re.compile(r"https?://jobs\.lever\.co/([a-zA-Z0-9._-]+)", re.I)),
    ("rippling", re.compile(r"https?://ats\.rippling\.com/(?:[a-z]{2}-[A-Z]{2}/)?([a-zA-Z0-9._-]+)", re.I)),
    ("dover", re.compile(r"https?://(?:app|jobs)\.dover\.com/(?:jobs/|apply/|careers/)?([a-zA-Z0-9._-]+)", re.I)),
    ("waas", re.compile(r"https?://(?:www\.)?workatastartup\.com/companies/([a-zA-Z0-9._-]+)", re.I)),
    ("workable", re.compile(r"https?://apply\.workable\.com/([a-zA-Z0-9._-]+)", re.I)),
    ("smartrecruiters", re.compile(r"https?://jobs\.smartrecruiters\.com/([a-zA-Z0-9._-]+)", re.I)),
    ("bamboohr", re.compile(r"https?://([a-zA-Z0-9._-]+)\.bamboohr\.com/careers", re.I)),
    ("recruitee", re.compile(r"https?://([a-zA-Z0-9._-]+)\.recruitee\.com", re.I)),
    ("gem", re.compile(r"https?://jobs\.gem\.com/([a-zA-Z0-9._-]+)", re.I)),
    ("pinpoint", re.compile(r"https?://([a-zA-Z0-9._-]+)\.pinpointhq\.com", re.I)),
]

SPA_SHELL_MARKERS = [
    'id="__next"',
    'id="root"',
    'id="app"',
    "data-page=",
    "__NEXT_DATA__",
    "dover.com",
    "webflow",
    "framer",
]

HIGH_VALUE_SLUGS = (
    "/careers",
    "/career",
    "/jobs",
    "/join",
    "/recruitment",
    "/hiring",
    "/pricing",
    "/plans",
    "/about",
    "/team",
    "/company",
    "/blog",
    "/news",
    "/announcements",
)


def _cache_path(key: str) -> Path:
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    return CACHE_DIR / f"{h}.json"


def cached_http(
    method: str,
    url: str,
    headers: dict | None = None,
    body: bytes | None = None,
    timeout: int = 12,
    use_cache: bool = True,
) -> dict:
    cache_key = f"{method}:{url}:{body.decode('utf-8', 'ignore') if body else ''}"
    cp = _cache_path(cache_key)
    if use_cache and cp.exists():
        try:
            return json.loads(cp.read_text())
        except Exception:
            pass

    t0 = time.time()
    req_headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 StartupIntelV5/1.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "ignore")
            res = {"code": r.status, "final_url": r.geturl(), "latency_s": round(time.time() - t0, 3), "body": raw, "err": None}
    except urllib.error.HTTPError as e:
        res = {"code": e.code, "final_url": url, "latency_s": round(time.time() - t0, 3), "body": e.read().decode("utf-8", "ignore"), "err": f"HTTP {e.code}"}
    except Exception as e:
        res = {"code": 0, "final_url": url, "latency_s": round(time.time() - t0, 3), "body": "", "err": repr(e)}

    if use_cache and res["code"] in (200, 404):
        cp.write_text(json.dumps(res))
    return res


def _html_to_markdown(soup: BeautifulSoup) -> str:
    """Zero-dependency structured HTML-to-Markdown preserving headings, links, list items, AND leaf div/span/td text."""
    from bs4 import NavigableString, Tag

    lines = []
    root = soup.body or soup
    emitted_blocks: set[int] = set()

    def _walk(node):
        if isinstance(node, NavigableString):
            txt = " ".join(str(node).split())
            if txt and not (len(txt) > 25 and sum(c.isalnum() for c in txt) < len(txt) * 0.25):
                lines.append(txt)
            return
        if not isinstance(node, Tag):
            return
        name = (node.name or "").lower()
        if name in ("h1", "h2", "h3", "h4"):
            txt = " ".join(node.get_text(" | ", strip=True).split())
            if txt:
                prefix = "#" * int(name[1])
                lines.append(f"{prefix} {txt}")
            return
        if name == "li":
            txt = " ".join(node.get_text(" | ", strip=True).split())
            if txt:
                a_child = node.find("a", href=True)
                href = (a_child.get("href") or "").strip() if a_child else ""
                lines.append(f"* [{txt}]({href})" if href else f"* {txt}")
            return
        if name == "a":
            txt = " ".join(node.get_text(" | ", strip=True).split())
            href = (node.get("href") or "").strip()
            if txt:
                lines.append(f"[{txt}]({href})" if href else txt)
            return
        if name == "p":
            txt = " ".join(node.get_text(" | ", strip=True).split())
            if txt:
                lines.append(txt)
            return
        for child in node.children:
            _walk(child)

    _walk(root)
    md = "\n".join(lines)
    if len(md) < 150:
        md = " ".join(soup.get_text(" ").split())
    return md


def extract_html_signals(raw_html: str, base_url: str) -> dict:
    if not raw_html:
        return {
            "text": "",
            "links": [],
            "ats_candidates": [],
            "social_links": {},
            "emails": [],
            "json_ld": [],
            "meta": {},
            "is_spa_shell": False,
        }

    soup = BeautifulSoup(raw_html, "html.parser")
    base_host = urllib.parse.urlparse(base_url).netloc.lower().lstrip("www.")

    meta = {}
    for m in soup.find_all("meta"):
        k = (m.get("property") or m.get("name") or "").strip().lower()
        v = (m.get("content") or "").strip()
        if k and v and k not in meta:
            meta[k] = v

    # Icon / logo meta
    for link in soup.find_all("link"):
        rel = " ".join(link.get("rel") or []).lower()
        href = (link.get("href") or "").strip()
        if href and any(r in rel for r in ("apple-touch-icon", "icon")):
            meta.setdefault("icon_url", urllib.parse.urljoin(base_url, href))

    json_ld = []
    for s in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            json_ld.append(json.loads(s.string or ""))
        except Exception:
            pass

    links = []
    internal_high_value = []
    ats_candidates = []
    social_links = {}

    for a in soup.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:")):
            continue
        if href.startswith("mailto:"):
            continue
        abs_url = urllib.parse.urljoin(base_url, href)
        anchor = " ".join(a.get_text(" ", strip=True).split())
        links.append({"url": abs_url, "text": anchor[:120]})

        low = abs_url.lower()
        parsed = urllib.parse.urlparse(low)
        host = parsed.netloc.lstrip("www.")

        # ATS matches anywhere in href
        for prov, pat in ATS_URL_PATTERNS:
            m = pat.search(abs_url)
            if m:
                slug = m.group(1).strip("/")
                if slug not in ("embed", "jobs", "apply", "company", "companies"):
                    ats_candidates.append({"provider": prov, "slug": slug, "url": abs_url, "source": "website_link"})

        # Social links
        if "linkedin.com/company/" in low:
            social_links.setdefault("linkedin", abs_url.split("?")[0])
        elif ("twitter.com/" in low or "x.com/" in low) and "/status/" not in low and "intent/" not in low:
            social_links.setdefault("x", abs_url.split("?")[0])
        elif "github.com/" in low and host.endswith("github.com"):
            parts = [p for p in parsed.path.split("/") if p]
            if parts and parts[0] not in ("orgs", "topics", "features", "pricing"):
                social_links.setdefault("github", f"https://github.com/{parts[0]}")
        elif "discord.gg/" in low or "discord.com/invite/" in low:
            social_links.setdefault("discord", abs_url.split("?")[0])

        # Internal high-value pages
        if host == base_host or host.endswith("." + base_host):
            path_low = parsed.path.lower()
            if any(slug in path_low for slug in HIGH_VALUE_SLUGS) or any(
                kw in anchor.lower() for kw in ("career", "jobs", "hiring", "pricing", "about", "team", "join us")
            ):
                clean_u = abs_url.split("#")[0]
                if clean_u not in internal_high_value:
                    internal_high_value.append(clean_u)

    # Also scan raw HTML for embedded ATS URLs (e.g. Ashby/Greenhouse scripts or JSON props)
    for prov, pat in ATS_URL_PATTERNS:
        for m in pat.finditer(raw_html):
            slug = m.group(1).strip("/")
            if slug and slug not in ("embed", "jobs", "apply", "company", "companies"):
                ats_candidates.append({"provider": prov, "slug": slug, "url": m.group(0), "source": "raw_html_embed"})

    emails = sorted({
        e.lower()
        for e in re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", raw_html)
        if not any(x in e.lower() for x in ("sentry", "example.com", "wixpress", ".png", ".jpg", ".svg", "w3.org"))
    })

    for tag in soup(["script", "style", "noscript", "svg", "nav", "header", "footer"]):
        tag.decompose()
    main_links = []
    for a in soup.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:")):
            continue
        abs_url = href if href.startswith("mailto:") else urllib.parse.urljoin(base_url, href)
        anchor = " ".join(a.get_text(" | ", strip=True).split())
        if anchor:
            main_links.append({"url": abs_url, "text": anchor[:180]})

    text = _html_to_markdown(soup)

    is_spa_shell = len(text) < 220

    # Deduplicate ats_candidates
    seen_ats = set()
    dedup_ats = []
    for c in ats_candidates:
        k = (c["provider"], c["slug"].lower())
        if k not in seen_ats:
            seen_ats.add(k)
            dedup_ats.append(c)

    return {
        "text": text,
        "links": links,
        "main_links": main_links,
        "internal_high_value": internal_high_value,
        "ats_candidates": dedup_ats,
        "social_links": social_links,
        "emails": emails[:8],
        "json_ld": json_ld,
        "meta": meta,
        "is_spa_shell": is_spa_shell,
    }


def fetch_markdown_cascade(url: str, force_js: bool = False, timeout: int = 12) -> dict:
    """Rate-limit-resilient fetcher: local static_html first, TinyFish/Jina/Firecrawl fallback on JS-empty SPAs or bot walls (zero context.dev dependency)."""
    static_res = cached_http("GET", url, timeout=timeout)
    final_url = static_res.get("final_url") or url
    signals = extract_html_signals(static_res["body"], final_url) if static_res["code"] == 200 else {
        "text": "", "links": [], "main_links": [], "internal_high_value": [], "ats_candidates": [], "social_links": {}, "emails": [], "json_ld": [], "meta": {}, "is_spa_shell": True
    }

    best_md = signals["text"]
    provider_used = "static_html" if static_res["code"] == 200 and len(best_md) >= 220 else None

    # Escalate ONLY on 200 JS-only SPA shells (<220 chars) or 403/429/503 bot walls (never on 404 or dead DNS code=0)
    is_known_hard_spa = any(d in url.lower() for d in ("dover.com", "workatastartup.com"))
    should_escalate = (
        (static_res["code"] == 200 and (provider_used is None or signals["is_spa_shell"] or (force_js and is_known_hard_spa)))
        or static_res["code"] in (403, 429, 503)
    )
    if should_escalate:
        def _absorb_markdown(md_text: str, prov_name: str) -> bool:
            nonlocal best_md, provider_used
            if len((md_text or "").strip()) > max(200, int(len(best_md) * 0.8)):
                best_md = md_text
                provider_used = prov_name
                for ats_prov, pat in ATS_URL_PATTERNS:
                    for m in pat.finditer(md_text):
                        slug = m.group(1).strip("/")
                        if slug and slug not in ("embed", "jobs", "apply", "company", "companies"):
                            cand = {"provider": ats_prov, "slug": slug, "url": m.group(0), "source": prov_name}
                            if not any(c["provider"] == ats_prov and c["slug"].lower() == slug.lower() for c in signals["ats_candidates"]):
                                signals["ats_candidates"].append(cand)
                return True
            return False

        tinyfish_key = os.getenv("TINYFISH_API_KEY", "").strip()
        if tinyfish_key:
            tr = cached_http(
                "POST",
                "https://api.fetch.tinyfish.ai",
                {"X-API-Key": tinyfish_key, "Content-Type": "application/json", "User-Agent": "v5-pipeline/1.0"},
                json.dumps({"urls": [url], "format": "markdown"}).encode(),
                timeout=18,
            )
            if tr["code"] == 200:
                try:
                    res0 = (json.loads(tr["body"]).get("results") or [{}])[0]
                    _absorb_markdown(res0.get("text") or res0.get("markdown") or "", "tinyfish_fetch")
                except Exception:
                    pass

        if provider_used is None:
            jina_key = os.getenv("JINA_API_KEY", "").strip()
            j_headers = {"Accept": "text/plain", "User-Agent": "v5-pipeline/1.0"}
            if jina_key:
                j_headers["Authorization"] = f"Bearer {jina_key}"
            jr = cached_http("GET", f"https://r.jina.ai/{url}", j_headers, timeout=16)
            if jr["code"] == 200:
                _absorb_markdown(jr["body"], "jina_reader")

        if provider_used is None:
            fc_key = os.getenv("FIRECRAWL_API_KEY", "").strip()
            if fc_key:
                fr = cached_http(
                    "POST",
                    "https://api.firecrawl.dev/v1/scrape",
                    {"Authorization": f"Bearer {fc_key}", "Content-Type": "application/json"},
                    json.dumps({"url": url, "formats": ["markdown"]}).encode(),
                    timeout=18,
                )
                if fr["code"] == 200:
                    try:
                        _absorb_markdown((json.loads(fr["body"]).get("data") or {}).get("markdown") or "", "firecrawl")
                    except Exception:
                        pass

    return {
        "url": url,
        "final_url": final_url,
        "http_code": static_res["code"],
        "provider_used": provider_used or "failed",
        "markdown": best_md[:18000],
        "signals": signals,
    }


def crawl_startup_pages(website_url: str, extra_urls: list[str] | None = None, max_subpages: int = 4) -> dict:
    """Homepage + deterministic discovery of /careers, /pricing, /about, /blog via links + probing."""
    home = fetch_markdown_cascade(website_url, force_js=True)
    pages = [home]
    visited = {website_url.rstrip("/").lower()}

    candidates = list(home["signals"].get("internal_high_value") or [])
    if extra_urls:
        for u in extra_urls:
            if u and u.rstrip("/").lower() not in visited:
                candidates.insert(0, u)

    # Probe standard paths if homepage had zero /careers or /pricing links
    base = website_url.rstrip("/")
    for probe in ("/careers", "/jobs", "/pricing", "/about"):
        cand = base + probe
        if cand.lower() not in {c.rstrip("/").lower() for c in candidates}:
            candidates.append(cand)

    fetched_sub = 0
    for u in candidates:
        if fetched_sub >= max_subpages:
            break
        norm = u.rstrip("/").lower()
        if norm in visited:
            continue
        visited.add(norm)
        # Skip non-HTML assets
        if any(norm.endswith(ext) for ext in (".pdf", ".png", ".jpg", ".svg", ".zip")):
            continue
        res = fetch_markdown_cascade(u, force_js=any(k in norm for k in ("career", "job", "recruit", "pricing")))
        if res["http_code"] == 200 and len(res["markdown"].strip()) >= 150:
            # Avoid soft-404 pages
            low = res["markdown"][:500].lower()
            if "404" in low and ("not found" in low or "page could not be found" in low):
                continue
            pages.append(res)
            fetched_sub += 1

    return {"website_url": website_url, "pages": pages}

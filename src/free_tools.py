"""Free-first waterfall tools for Discovery & Sub-Agents (v3.3: TinySearch/TinyFetch Fixed, mdfromx, xcrap, ddgs, GitHub)."""

from __future__ import annotations

import asyncio
import hashlib
import html as hl
import json
import re
from typing import Any
from urllib.parse import urljoin, urlparse

import extruct
import httpx
import trafilatura
from curl_cffi.requests import AsyncSession as CurlAsyncSession
from ddgs import DDGS
from rapidfuzz import fuzz
from selectolax.lexbor import LexborHTMLParser

from .config import RunTelemetry, Settings, get_settings

YC_OSS_ALL_URL = "https://yc-oss.github.io/api/companies/all.json"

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
BAD_EMAIL_DOMAINS = {"example.com", "sentry.io", "wixpress.com", "schema.org", "w3.org", "users.noreply.github.com", "acme.com", "yourdomain.com"}
BAD_EMAIL_PREFIXES = ("noreply@", "no-reply@", "onboarding@", "delivered@", "example@", "user@", "you@", "test@", "name@", "demo@", "placeholder@")
CREDENTIAL_SUFFIX_RE = re.compile(
    r",\s*(?:nurse practitioner|np|md|m\.d\.|phd|ph\.d\.|jd|j\.d\.|cpa|mba|rn|dds|do|pe)\b.*$",
    re.I,
)


def clean_person_name(name: str) -> str:
    """Strip clinical/academic suffixes so 'Caitlin Swift, Nurse Practitioner' == 'Caitlin Swift'."""
    n = re.sub(r"\s+", " ", (name or "")).strip()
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
    if not url:
        return ""
    u = url.strip()
    if not u.startswith("http"):
        u = "https://" + u
    host = (urlparse(u).netloc or "").lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", errors="ignore")).hexdigest()[:24]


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
            # Strip /admin/dashboard, /about, /jobs suffixes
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
    if host == "tiktok.com" and path.startswith("@"):
        return ("tiktok", u)
    if host == "crunchbase.com" and path.startswith("organization/"):
        return ("crunchbase", u)
    if host == "wellfound.com" and path.startswith("company/"):
        return ("wellfound", u)
    if host.endswith(".substack.com") and allow_personal:
        return ("substack", u)
    return None


class FreeToolkit:
    """Bounded, async-safe toolkit holding free API clients & error telemetry."""

    def __init__(self, settings: Settings | None = None, telemetry: RunTelemetry | None = None):
        self.cfg = settings or get_settings()
        self.telemetry = telemetry or RunTelemetry()
        self.http = httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=True,
            headers={"User-Agent": "StartupJobsIntel/3.3 (+https://github.com)"},
        )
        self.curl = CurlAsyncSession(impersonate="chrome", timeout=20)
        self._x_cache: dict[str, dict[str, Any]] = {}
        self._search_cache: dict[str, list[dict[str, str]]] = {}

    async def aclose(self) -> None:
        await self.http.aclose()
        await self.curl.close()

    # ------------------------------------------------------------------
    # 1. Unlimited Free Open Sources (YC, Local Site, GitHub, Wikipedia)
    # ------------------------------------------------------------------
    async def fetch_yc_oss_all(self) -> list[dict[str, Any]]:
        r = await self.http.get(YC_OSS_ALL_URL, timeout=45.0)
        r.raise_for_status()
        data = r.json()
        return data if isinstance(data, list) else []

    async def fetch_yc_data_page(self, yc_slug: str) -> dict[str, Any]:
        if not yc_slug:
            return {}
        url = f"https://www.ycombinator.com/companies/{yc_slug}"
        try:
            r = await self.curl.get(url, allow_redirects=True)
            if r.status_code != 200:
                return {}
            m = re.search(r'data-page="([^"]+)"', r.text)
            if not m:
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
            for k_yc, k_out in (("linkedin_url", "linkedin"), ("twitter_url", "x"), ("github_url", "github"), ("cb_url", "crunchbase")):
                val = comp.get(k_yc)
                if val:
                    c = classify_social_url(str(val))
                    if c:
                        comp_socials[k_out] = c[1]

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
            self.telemetry.record_tool_error("yc_data_page", str(exc))
            return {}

    async def fetch_site_local(self, url: str) -> dict[str, Any]:
        """Fast local browser-impersonated HTML fetch + markdown + JSON-LD + clean socials + emails."""
        try:
            r = await self.curl.get(url, allow_redirects=True)
            html_bytes = r.content[:1_500_000]
            html_str = html_bytes.decode("utf-8", errors="ignore")
            final_url = str(r.url)
            status = r.status_code
        except Exception as exc:
            return {"ok": False, "url": url, "status": 0, "error": str(exc)}

        if status >= 400 or not html_str.strip():
            return {"ok": False, "url": url, "status": status, "error": f"HTTP {status}"}

        tree = LexborHTMLParser(html_str)
        title = (tree.css_first("title").text(strip=True) if tree.css_first("title") else "")[:200]
        meta_desc = ""
        md_node = tree.css_first('meta[name="description"], meta[property="og:description"]')
        if md_node:
            meta_desc = clean_plain_text(md_node.attributes.get("content") or "")[:400]

        extracted_md = trafilatura.extract(
            html_str, output_format="markdown", include_links=False, favor_precision=True
        ) or ""
        if len(extracted_md) < 120 and tree.body:
            extracted_md = tree.body.text(separator="\n", strip=True)

        careers_links: list[str] = []
        contact_links: list[str] = []
        social_map: dict[str, str] = {}
        emails: list[str] = []
        github_org = ""
        base_dom = clean_domain(final_url)

        for a in tree.css("a[href]"):
            href = (a.attributes.get("href") or "").strip()
            txt = (a.text(strip=True) or "").lower()
            if not href or href.startswith("#"):
                continue
            if href.lower().startswith("mailto:"):
                em = href[7:].split("?")[0].strip().lower()
                if (
                    EMAIL_RE.match(em)
                    and em.split("@")[-1] not in BAD_EMAIL_DOMAINS
                    and not em.startswith(BAD_EMAIL_PREFIXES)
                    and em not in emails
                ):
                    emails.append(em)
                continue
            abs_u = urljoin(final_url, href)
            low_u = abs_u.lower()
            if any(
                k in low_u
                for k in (
                    "/careers", "/jobs", "/hiring", "/recruit", "recruitment", "open-roles", "openings",
                    "jobs.", "careers.", "greenhouse.io", "lever.co", "ashbyhq.com",
                    "rippling.com", "workable.com", "smartrecruiters.com", "bamboohr.com",
                )
            ) or any(k in txt for k in ("career", "jobs", "hiring", "open roles", "join us", "recruitment", "openings")):
                if abs_u not in careers_links:
                    careers_links.append(abs_u)

            if clean_domain(abs_u) == base_dom and any(
                k in low_u for k in ("/contact", "/partnership", "/leadership", "/company", "/support", "/imprint", "/recruit")
            ):
                if abs_u not in contact_links:
                    contact_links.append(abs_u)

            cls = classify_social_url(abs_u, allow_personal=False)
            if cls:
                plat, norm_u = cls
                social_map.setdefault(plat, norm_u)
                if plat == "github" and not github_org:
                    github_org = norm_u.rstrip("/").split("/")[-1]

        for em in EMAIL_RE.findall(re.sub(r"```[\s\S]*?```|`[^`]+`", " ", extracted_md[:5000])):
            eml = em.lower()
            if (
                eml.split("@")[-1] not in BAD_EMAIL_DOMAINS
                and not eml.startswith(BAD_EMAIL_PREFIXES)
                and not eml.endswith((".png", ".jpg", ".svg"))
                and eml not in emails
            ):
                emails.append(eml)

        jsonld_people: list[dict[str, Any]] = []
        try:
            data = extruct.extract(html_str, base_url=final_url, syntaxes=["json-ld"])
            for item in data.get("json-ld") or []:
                self._collect_jsonld_people(item, jsonld_people)
        except Exception:
            pass

        dom_people: list[dict[str, Any]] = []
        path = urlparse(final_url).path.strip("/").lower()
        if path:
            dom_people = self._extract_dom_team_cards(tree, final_url)

        return {
            "ok": True,
            "url": final_url,
            "status": status,
            "title": title,
            "meta_description": meta_desc,
            "markdown": extracted_md[:8000],
            "content_hash": sha256_text(extracted_md[:6000]),
            "careers_links": careers_links[:25],
            "contact_links": contact_links[:10],
            "social_map": social_map,
            "emails": emails[:5],
            "github_org": github_org,
            "jsonld_people": jsonld_people,
            "dom_people": dom_people,
            "raw_html_head": html_str[:250_000],
        }

    def _collect_jsonld_people(self, node: Any, out: list[dict[str, Any]], parent_key: str = "") -> None:
        if isinstance(node, list):
            for x in node:
                self._collect_jsonld_people(x, out, parent_key=parent_key)
            return
        if not isinstance(node, dict):
            return
        t = str(node.get("@type") or "").lower()
        if "person" in t and node.get("name"):
            jt = str(node.get("jobTitle") or ("Founder" if parent_key in ("founder", "founders") else "")).strip()
            if parent_key in ("founder", "founders") or (jt and ROLE_WORDS_RE.search(jt)):
                smap: dict[str, str] = {}
                for su in (node.get("sameAs") or []) if isinstance(node.get("sameAs"), list) else [node.get("sameAs")]:
                    if isinstance(su, str):
                        c = classify_social_url(su, allow_personal=True)
                        if c:
                            smap[c[0]] = c[1]
                out.append(
                    {
                        "full_name": clean_person_name(str(node.get("name"))),
                        "title": jt or "Founder",
                        "social_links": smap,
                        "linkedin_url": smap.get("linkedin", ""),
                        "twitter_url": smap.get("x", ""),
                        "source": "extruct_jsonld",
                    }
                )
        for k in ("founder", "founders", "employee", "employees", "@graph", "mainEntity", "member"):
            if k in node:
                self._collect_jsonld_people(node[k], out, parent_key=k)

    def _extract_dom_team_cards(self, tree: LexborHTMLParser, base_url: str) -> list[dict[str, Any]]:
        people: list[dict[str, Any]] = []
        seen: set[str] = set()
        bad_headings = {
            "our leadership", "our team", "leadership", "executive team",
            "management team", "meet the team", "about us", "advisors", "board of directors",
        }
        investor_words = ("capital", "ventures", "series a", "series b", "series c", "seed round", "investor", "fund")
        for el in tree.css("p, span, div, h3, h4, small"):
            txt = (el.text(strip=True) or "").strip()
            if not txt or len(txt) > 65 or not ROLE_WORDS_RE.search(txt):
                continue
            if re.search(r"founder of\s+[A-Z]", txt) or any(iw in txt.lower() for iw in investor_words):
                continue
            parent = el.parent
            if not parent:
                continue
            anc_txt = (parent.text(separator=" ", strip=True) or "")[:400].lower()
            if any(ph in anc_txt for ph in TESTIMONIAL_PHRASES) or any(iw in anc_txt for iw in investor_words):
                continue
            if '"' in txt or "“" in txt or "”" in txt:
                continue
            cand_parent = parent.parent
            if cand_parent and len(cand_parent.css("h2, h3, h4, h5")) <= 2 and len(cand_parent.css("a[href*='linkedin.com/in/']")) <= 1:
                container = cand_parent
            else:
                container = parent
            if len(container.css("a[href*='linkedin.com/in/']")) > 1:
                # Multiple people share this container; do not assign someone else's LinkedIn/X
                container_links_safe = False
            else:
                container_links_safe = True
            cand_name = ""
            for h in container.css("h2, h3, h4, h5, strong, a"):
                ht = clean_person_name(h.text(strip=True) or "")
                if ht.lower() in bad_headings or any(
                    bw in ht.lower() for bw in ("strategy", "committee", "department", "leadership", "management", "capital", "ventures", "series", "fund", "partners")
                ):
                    continue
                if 3 <= len(ht) <= 45 and ht != txt and not ROLE_WORDS_RE.search(ht):
                    words = ht.split()
                    if 2 <= len(words) <= 4 and all(w[0].isupper() for w in words if w.isalpha()):
                        cand_name = ht
                        break
            if not cand_name or cand_name.lower() in seen:
                continue
            seen.add(cand_name.lower())
            smap: dict[str, str] = {}
            if container_links_safe:
                for a in container.css("a[href]"):
                    href = (a.attributes.get("href") or "").strip()
                    c = classify_social_url(href, allow_personal=True)
                    if c:
                        smap[c[0]] = c[1]
            people.append(
                {
                    "full_name": cand_name,
                    "title": txt,
                    "social_links": smap,
                    "linkedin_url": smap.get("linkedin", ""),
                    "twitter_url": smap.get("x", ""),
                    "evidence_url": base_url,
                    "source": "dom_team_card",
                }
            )
            if len(people) >= 12:
                break
        return people

    async def fetch_github_org(self, org_or_name: str, expected_domain: str = "") -> dict[str, Any]:
        cand = re.sub(r"[^A-Za-z0-9_.-]", "", (org_or_name or "").strip())
        if not cand:
            return {}
        headers = {"Accept": "application/vnd.github+json"}
        if self.cfg.github_token:
            headers["Authorization"] = f"Bearer {self.cfg.github_token}"
        try:
            r = await self.http.get(f"https://api.github.com/orgs/{cand}", headers=headers)
            if r.status_code == 200:
                org = r.json()
                blog = (org.get("blog") or "").lower()
                if expected_domain and blog and expected_domain not in blog:
                    return {}
                login = org.get("login") or cand
                # GitHub Search API properly sorts by stars descending (unlike /orgs/{org}/repos!)
                sr = await self.http.get(
                    "https://api.github.com/search/repositories",
                    params={"q": f"org:{login} fork:false", "sort": "stars", "order": "desc", "per_page": 8},
                    headers=headers,
                )
                if sr.status_code == 200:
                    public_repos = [x for x in (sr.json().get("items") or []) if isinstance(x, dict)]
                else:
                    rr = await self.http.get(
                        f"https://api.github.com/orgs/{cand}/repos?sort=pushed&per_page=30", headers=headers
                    )
                    repos = rr.json() if rr.status_code == 200 else []
                    public_repos = sorted(
                        [x for x in repos if isinstance(x, dict) and not x.get("fork")],
                        key=lambda x: int(x.get("stargazers_count") or 0),
                        reverse=True,
                    )
                total_stars = sum(int(x.get("stargazers_count") or 0) for x in public_repos[:8])
                top_repos = [
                    {
                        "name": x.get("name"),
                        "stars": int(x.get("stargazers_count") or 0),
                        "license": (x.get("license") or {}).get("spdx_id") if isinstance(x.get("license"), dict) else None,
                        "desc": (x.get("description") or "")[:140],
                    }
                    for x in public_repos[:5]
                ]
                return {
                    "github_org": login,
                    "github_url": f"https://github.com/{login}",
                    "github_stars": total_stars,
                    "public_repos_count": len(public_repos),
                    "top_repos": top_repos,
                    "blog": org.get("blog") or "",
                }
            elif r.status_code in (403, 429):
                self.telemetry.record_tool_error("github_org", f"{cand} HTTP {r.status_code}")
        except Exception as exc:
            self.telemetry.record_tool_error("github_org", f"{cand} {exc}")
        return {}

    async def fetch_github_user(self, handle_or_url: str) -> dict[str, Any]:
        """Verified GitHub user profile lookup ONLY from an explicit github.com URL or handle (no blind name search)."""
        q = (handle_or_url or "").strip()
        if not q or " " in q:
            return {}
        headers = {"Accept": "application/vnd.github+json"}
        if self.cfg.github_token:
            headers["Authorization"] = f"Bearer {self.cfg.github_token}"
        try:
            login = q.rstrip("/").split("/")[-1].lstrip("@") if "github.com/" in q.lower() else q.lstrip("@")
            if not login or not re.match(r"^[A-Za-z0-9-]+$", login):
                return {}
            r = await self.http.get(f"https://api.github.com/users/{login}", headers=headers)
            if r.status_code != 200:
                if r.status_code in (403, 429):
                    self.telemetry.record_tool_error("github_user", f"{login} HTTP {r.status_code}")
                return {}
            u = r.json()
            self.telemetry.github_user_ok += 1
            return {
                "github_url": u.get("html_url") or f"https://github.com/{login}",
                "avatar_url": u.get("avatar_url") or "",
                "email": (u.get("email") or "").lower(),
                "blog": u.get("blog") or "",
                "bio": clean_plain_text(u.get("bio") or ""),
                "location": u.get("location") or "",
                "twitter_username": u.get("twitter_username") or "",
            }
        except Exception as exc:
            self.telemetry.record_tool_error("github_user", str(exc))
            return {}

    async def fetch_wikipedia_founders(self, company_name: str, domain: str) -> list[dict[str, Any]]:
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
            return out[:10]
        except Exception:
            return []

    # ------------------------------------------------------------------
    # 2. Zero-Key X/Twitter Profile APIs (mdfromx.com -> xcrap.cc)
    # ------------------------------------------------------------------
    async def fetch_x_profile(self, handle_or_url: str) -> dict[str, Any]:
        """Fetch public X profile, permanent pbs.twimg.com avatar, bio, website, and recent posts with zero keys."""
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
            elif r.status_code not in (404,):
                self.telemetry.record_tool_error("mdfromx", f"@{handle} HTTP {r.status_code}")
        except Exception as exc:
            self.telemetry.record_tool_error("mdfromx", f"@{handle} {exc}")

        if not out:
            try:
                xr = await self.http.get(f"https://xcrap.cc/v1/user", params={"username": handle}, timeout=12.0)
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
                elif xr.status_code not in (404,):
                    self.telemetry.record_tool_error("xcrap", f"@{handle} HTTP {xr.status_code}")
            except Exception as exc:
                self.telemetry.record_tool_error("xcrap", f"@{handle} {exc}")

        if out:
            self.telemetry.mdfromx_ok += 1
        self._x_cache[handle] = out
        return out

    # ------------------------------------------------------------------
    # 3. Free Markdown Fetchers & Web Search (TinySearch/TinyFetch Fixed + Jina + ddgs)
    # ------------------------------------------------------------------
    async def fetch_markdown_waterfall(self, url: str) -> dict[str, Any]:
        local = await self.fetch_site_local(url)
        if local.get("ok") and len(local.get("markdown", "")) >= 300:
            return {"source": "local_html", **local}

        # TinyFish Fetch (1,000 URLs/day FREE, X-API-Key header, returns results[0].text)
        if self.cfg.tinyfish_api_key:
            try:
                tr = await self.http.post(
                    "https://api.fetch.tinyfish.ai",
                    headers={"X-API-Key": self.cfg.tinyfish_api_key, "Content-Type": "application/json"},
                    json={"urls": [url], "format": "markdown"},
                    timeout=25.0,
                )
                if tr.status_code == 200:
                    res = (tr.json().get("results") or [{}])[0]
                    md = res.get("text") or res.get("markdown") or ""
                    if md:
                        return {
                            "ok": True,
                            "source": "tinyfish_fetch",
                            "url": res.get("final_url") or url,
                            "title": res.get("title") or local.get("title", ""),
                            "markdown": md[:8000],
                            "social_map": local.get("social_map", {}),
                            "emails": local.get("emails", []),
                        }
                else:
                    self.telemetry.record_tool_error("tinyfish_fetch", f"HTTP {tr.status_code}: {tr.text[:100]}")
            except Exception as exc:
                self.telemetry.record_tool_error("tinyfish_fetch", str(exc))

        # Jina Reader (20 RPM keyless, 500 RPM with free key)
        try:
            headers = {"Accept": "text/plain"}
            if self.cfg.jina_api_key:
                headers["Authorization"] = f"Bearer {self.cfg.jina_api_key}"
            jr = await self.http.get(f"https://r.jina.ai/{url}", headers=headers, timeout=25.0)
            if jr.status_code == 200 and len(jr.text.strip()) > 150:
                return {"ok": True, "source": "jina_reader", "url": url, "markdown": jr.text[:8000], "social_map": local.get("social_map", {}), "emails": local.get("emails", [])}
        except Exception as exc:
            self.telemetry.record_tool_error("jina_reader", str(exc))

        if self.cfg.firecrawl_api_key:
            try:
                fr = await self.http.post(
                    "https://api.firecrawl.dev/v1/scrape",
                    headers={"Authorization": f"Bearer {self.cfg.firecrawl_api_key}"},
                    json={"url": url, "formats": ["markdown"]},
                    timeout=25.0,
                )
                if fr.status_code == 200:
                    md = fr.json().get("data", {}).get("markdown", "")
                    if md:
                        return {"ok": True, "source": "firecrawl", "url": url, "markdown": md[:8000]}
            except Exception:
                pass

        return local

    async def web_search_waterfall(self, query: str, num: int = 5) -> list[dict[str, str]]:
        qkey = f"{query.strip().lower()}|{num}"
        if qkey in self._search_cache:
            return self._search_cache[qkey]

        # 1. TinySearch (12,000 req/day FREE, GET https://api.search.tinyfish.ai with X-API-Key)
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
                        out = [
                            {"title": str(x.get("title") or ""), "url": str(x.get("url") or ""), "snippet": str(x.get("snippet") or "")}
                            for x in rows[:num]
                        ]
                        self._search_cache[qkey] = out
                        return out
                else:
                    self.telemetry.record_tool_error("tinysearch", f"HTTP {r.status_code}: {r.text[:120]}")
            except Exception as exc:
                self.telemetry.record_tool_error("tinysearch", str(exc))

        # 2. Tavily / Serper (optional)
        if self.cfg.tavily_api_key:
            try:
                r = await self.http.post(
                    "https://api.tavily.com/search",
                    json={"api_key": self.cfg.tavily_api_key, "query": query, "max_results": num},
                )
                if r.status_code == 200:
                    rows = r.json().get("results") or []
                    if rows:
                        out = [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")[:300]} for x in rows[:num]]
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
                        out = [{"title": x.get("title", ""), "url": x.get("link", ""), "snippet": x.get("snippet", "")} for x in rows[:num]]
                        self._search_cache[qkey] = out
                        return out
            except Exception:
                pass

        # 3. Free zero-key ddgs metasearch fallback
        try:
            def _run_ddg() -> list[dict[str, str]]:
                rows = DDGS(timeout=10).text(query, max_results=num)
                return [{"title": str(x.get("title") or ""), "url": str(x.get("href") or ""), "snippet": str(x.get("body") or "")} for x in (rows or [])]

            out = await asyncio.to_thread(_run_ddg)
            if out:
                self._search_cache[qkey] = out
                return out
        except Exception as exc:
            if "no results found" not in str(exc).lower():
                self.telemetry.record_tool_error("ddgs", str(exc))

        return []

    # ------------------------------------------------------------------
    # 4. Zero-Cost Founder Hydration (mdfromx/xcrap + GitHub + TinySearch LinkedIn snippets)
    # ------------------------------------------------------------------
    async def enrich_founders_free(
        self, seed_people: list[dict[str, Any]], domain: str, company_name: str
    ) -> list[str]:
        """Hydrate founder avatar_url, headline, location, website/portfolio, email, and LinkedIn snippets for $0."""
        used: list[str] = []
        for p in seed_people[:4]:
            smap = p.setdefault("social_links", {})
            x_url = p.get("twitter_url") or smap.get("x", "")
            if x_url:
                xp = await self.fetch_x_profile(x_url)
                if xp:
                    if not p.get("avatar_url") and xp.get("avatar_url"):
                        p["avatar_url"] = xp["avatar_url"]
                    if not p.get("location") and xp.get("location"):
                        p["location"] = xp["location"]
                    if not p.get("headline") and xp.get("bio"):
                        p["headline"] = xp["bio"][:220]
                    if xp.get("website"):
                        c = classify_social_url(xp["website"], allow_personal=True)
                        if c:
                            smap.setdefault(c[0], c[1])
                        elif str(xp["website"]).startswith("http") and clean_domain(xp["website"]) != domain:
                            smap.setdefault("portfolio", xp["website"])
                    if xp.get("recent_posts"):
                        p["x_recent_posts"] = xp["recent_posts"]
                    if xp.get("source") and xp["source"] not in used:
                        used.append(xp["source"])

            gh_url = smap.get("github", "")
            if gh_url:
                gh = await self.fetch_github_user(gh_url)
                if gh:
                    if not p.get("avatar_url") and gh.get("avatar_url"):
                        p["avatar_url"] = gh["avatar_url"]
                    if gh.get("email"):
                        smap.setdefault("email", gh["email"])
                    if gh.get("blog"):
                        c = classify_social_url(gh["blog"], allow_personal=True)
                        if c:
                            smap.setdefault(c[0], c[1])
                        elif str(gh["blog"]).startswith("http") and clean_domain(gh["blog"]) != domain:
                            smap.setdefault("portfolio", gh["blog"])
                    if "github_user" not in used:
                        used.append("github_user")

            # TinySearch LinkedIn + personal links snippet (uses 12,000/day free TinySearch)
            li_url = p.get("linkedin_url") or smap.get("linkedin", "")
            li_slug = li_url.rstrip("/").split("/")[-1] if "/in/" in li_url else ""
            if li_slug or p.get("full_name"):
                q = f'site:linkedin.com/in/{li_slug}' if li_slug else f'site:linkedin.com/in/ "{p.get("full_name")}" "{company_name}"'
                hits = await self.web_search_waterfall(q, num=3)
                if hits:
                    p["linkedin_search_snippets"] = [f"{h['title']} — {h['snippet']}" for h in hits[:2]]
                    if not li_url and "/in/" in (hits[0].get("url") or ""):
                        c = classify_social_url(hits[0]["url"], allow_personal=True)
                        if c:
                            smap.setdefault("linkedin", c[1])
                            p["linkedin_url"] = c[1]
                    if "tinysearch_linkedin" not in used:
                        used.append("tinysearch_linkedin")

            # Avatar fallback cascade: mdfromx/xcrap -> GitHub user -> unavatar.io/x -> YC profile portrait
            if not p.get("avatar_url"):
                xh = (smap.get("x") or "").rstrip("/").split("/")[-1].lstrip("@")
                if xh:
                    p["avatar_url"] = f"https://unavatar.io/x/{xh}"
                elif p.get("yc_avatar_url"):
                    p["avatar_url"] = p["yc_avatar_url"]
                    if "yc_avatar" not in used:
                        used.append("yc_avatar")

        return used

    async def monid_linkedin_search(self, company_name: str, title: str = "Founder CEO") -> list[dict[str, Any]]:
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

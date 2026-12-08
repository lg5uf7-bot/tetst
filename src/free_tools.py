"""Free-first waterfall tools for Discovery & Sub-Agents (v3.2: Socials, Emails, OSS, LinkedIn Profiles)."""

from __future__ import annotations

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
from rapidfuzz import fuzz
from selectolax.lexbor import LexborHTMLParser

from .config import Settings, get_settings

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
BAD_EMAIL_DOMAINS = {"example.com", "sentry.io", "wixpress.com", "schema.org", "w3.org"}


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


def classify_social_url(url: str, allow_personal: bool = False) -> tuple[str, str] | None:
    """Normalize and filter out status tweets, share intents, and domain-suffix collisions (e.g. *box.com)."""
    if not url:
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

    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        if path.startswith("company/") or (allow_personal and path.startswith("in/")):
            return ("linkedin", u)
        return None
    if host in ("x.com", "twitter.com", "mobile.twitter.com"):
        handle = path.split("/")[0].lower() if path else ""
        if handle and handle not in ("home", "explore", "search", "i", "intent", "share", "hashtag"):
            return ("x", f"https://x.com/{handle}")
        return None
    if host == "github.com":
        seg = path.split("/")[0].lower() if path else ""
        if seg and seg not in ("features", "pricing", "enterprise", "about", "login", "signup", "topics", "explore"):
            return ("github", f"https://github.com/{path.split('/')[0]}")
        return None
    if host in ("youtube.com", "m.youtube.com", "youtu.be"):
        if any(path.startswith(p) for p in ("@", "c/", "channel/", "user/")):
            return ("youtube", u)
        return None
    if host in ("discord.gg", "discord.com") and (host == "discord.gg" or path.startswith("invite/")):
        return ("discord", u)
    if host == "instagram.com":
        seg = path.split("/")[0].lower() if path else ""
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
    """Bounded, async-safe toolkit holding free API clients & per-run state."""

    def __init__(self, settings: Settings | None = None):
        self.cfg = settings or get_settings()
        self.http = httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=True,
            headers={"User-Agent": "StartupJobsIntel/3.2 (+https://github.com)"},
        )
        self.curl = CurlAsyncSession(impersonate="chrome", timeout=20)
        self._veezee_key: str | None = None
        self._veezee_exhausted = False

    async def aclose(self) -> None:
        await self.http.aclose()
        await self.curl.close()

    # ------------------------------------------------------------------
    # 1. Unlimited Free Open Sources (YC, Local Site, GitHub, Wikidata)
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
                    social_map["linkedin"] = str(f["linkedin_url"]).strip()
                if f.get("twitter_url"):
                    c = classify_social_url(str(f["twitter_url"]), allow_personal=True)
                    social_map["x"] = c[1] if c else str(f["twitter_url"]).strip()
                founders.append(
                    {
                        "full_name": f.get("full_name", "").strip(),
                        "title": f.get("title") or "Founder",
                        "social_links": social_map,
                        "linkedin_url": social_map.get("linkedin", ""),
                        "twitter_url": social_map.get("x", ""),
                        "bio": (f.get("founder_bio") or "").strip(),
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
                "long_description": (comp.get("long_description") or "").strip(),
                "tags": comp.get("tags") or [],
                "batch_name": comp.get("batch_name") or "",
            }
        except Exception:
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
            meta_desc = (md_node.attributes.get("content") or "").strip()[:400]

        extracted_md = trafilatura.extract(
            html_str, output_format="markdown", include_links=False, favor_precision=True
        ) or ""
        if len(extracted_md) < 120 and tree.body:
            extracted_md = tree.body.text(separator="\n", strip=True)

        careers_links: list[str] = []
        social_map: dict[str, str] = {}
        emails: list[str] = []
        github_org = ""

        for a in tree.css("a[href]"):
            href = (a.attributes.get("href") or "").strip()
            txt = (a.text(strip=True) or "").lower()
            if not href or href.startswith("#"):
                continue
            if href.lower().startswith("mailto:"):
                em = href[7:].split("?")[0].strip().lower()
                if EMAIL_RE.match(em) and em.split("@")[-1] not in BAD_EMAIL_DOMAINS and em not in emails:
                    emails.append(em)
                continue
            abs_u = urljoin(final_url, href)
            low_u = abs_u.lower()
            if any(k in low_u for k in ("/careers", "/jobs", "jobs.", "careers.", "greenhouse.io", "lever.co", "ashbyhq.com", "rippling.com", "workable.com", "smartrecruiters.com", "bamboohr.com")) or any(
                k in txt for k in ("career", "jobs", "hiring", "open roles", "join us")
            ):
                if abs_u not in careers_links:
                    careers_links.append(abs_u)

            cls = classify_social_url(abs_u, allow_personal=False)
            if cls:
                plat, norm_u = cls
                social_map.setdefault(plat, norm_u)
                if plat == "github" and not github_org:
                    github_org = norm_u.rstrip("/").split("/")[-1]

        # Also catch plain-text emails on page
        for em in EMAIL_RE.findall(extracted_md[:4000]):
            eml = em.lower()
            if eml.split("@")[-1] not in BAD_EMAIL_DOMAINS and not eml.endswith((".png", ".jpg", ".svg")) and eml not in emails:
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
                        "full_name": str(node.get("name")).strip(),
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
        for el in tree.css("p, span, div, h3, h4, small"):
            txt = (el.text(strip=True) or "").strip()
            if not txt or len(txt) > 65 or not ROLE_WORDS_RE.search(txt):
                continue
            if re.search(r"founder of\s+[A-Z]", txt):
                continue
            parent = el.parent
            if not parent:
                continue
            anc_txt = (parent.text(separator=" ", strip=True) or "")[:400].lower()
            if any(ph in anc_txt for ph in TESTIMONIAL_PHRASES):
                continue
            if '"' in txt or "“" in txt or "”" in txt:
                continue
            container = parent.parent or parent
            cand_name = ""
            for h in container.css("h2, h3, h4, h5, strong, a"):
                ht = (h.text(strip=True) or "").strip()
                if ht.lower() in bad_headings or any(bw in ht.lower() for bw in ("strategy", "committee", "department", "leadership", "management")):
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
                rr = await self.http.get(
                    f"https://api.github.com/orgs/{cand}/repos?sort=stars&per_page=10", headers=headers
                )
                repos = rr.json() if rr.status_code == 200 else []
                public_repos = [x for x in repos if isinstance(x, dict) and not x.get("fork")]
                total_stars = sum(int(x.get("stargazers_count") or 0) for x in public_repos)
                has_oss_license = any(bool(x.get("license")) for x in public_repos)
                langs = list(dict.fromkeys(x.get("language") for x in public_repos if x.get("language")))
                login = org.get("login") or cand
                return {
                    "github_org": login,
                    "github_url": f"https://github.com/{login}",
                    "github_stars": total_stars,
                    "public_repos_count": len(public_repos),
                    "is_open_source": (total_stars >= 10) or (len(public_repos) >= 1 and has_oss_license),
                    "languages": langs[:6],
                    "blog": org.get("blog") or "",
                }
        except Exception:
            pass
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
                    name_part = re.sub(r"\([^)]*\)", "", line).strip()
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
    # 2. Free Markdown Fetchers & Search
    # ------------------------------------------------------------------
    async def fetch_markdown_waterfall(self, url: str) -> dict[str, Any]:
        local = await self.fetch_site_local(url)
        if local.get("ok") and len(local.get("markdown", "")) >= 300:
            return {"source": "local_html", **local}

        try:
            headers = {"Accept": "text/plain"}
            if self.cfg.jina_api_key:
                headers["Authorization"] = f"Bearer {self.cfg.jina_api_key}"
            jr = await self.http.get(f"https://r.jina.ai/{url}", headers=headers, timeout=25.0)
            if jr.status_code == 200 and len(jr.text.strip()) > 150:
                return {"ok": True, "source": "jina_reader", "url": url, "markdown": jr.text[:8000]}
        except Exception:
            pass

        if self.cfg.tinyfish_api_key:
            try:
                tr = await self.http.post(
                    "https://api.tinyfish.ai/v1/fetch",
                    headers={"Authorization": f"Bearer {self.cfg.tinyfish_api_key}"},
                    json={"urls": [url], "format": "markdown"},
                    timeout=25.0,
                )
                if tr.status_code == 200:
                    res = (tr.json().get("results") or [{}])[0]
                    md = res.get("markdown") or res.get("content") or ""
                    if md:
                        return {"ok": True, "source": "tinyfish_fetch", "url": url, "markdown": md[:8000]}
            except Exception:
                pass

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
        if self.cfg.tinyfish_api_key:
            try:
                r = await self.http.post(
                    "https://api.tinyfish.ai/v1/search",
                    headers={"Authorization": f"Bearer {self.cfg.tinyfish_api_key}"},
                    json={"query": query, "num_results": num},
                )
                if r.status_code == 200:
                    rows = r.json().get("results") or []
                    if rows:
                        return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("snippet", "")} for x in rows[:num]]
            except Exception:
                pass

        if self.cfg.tavily_api_key:
            try:
                r = await self.http.post(
                    "https://api.tavily.com/search",
                    json={"api_key": self.cfg.tavily_api_key, "query": query, "max_results": num},
                )
                if r.status_code == 200:
                    rows = r.json().get("results") or []
                    if rows:
                        return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")[:300]} for x in rows[:num]]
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
                        return [{"title": x.get("title", ""), "url": x.get("link", ""), "snippet": x.get("snippet", "")} for x in rows[:num]]
            except Exception:
                pass

        return []

    # ------------------------------------------------------------------
    # 3. Context.dev + Veezee + Monid (Company & LinkedIn Profile Enrichment)
    # ------------------------------------------------------------------
    async def context_company_search(self, domain: str) -> dict[str, Any]:
        if not self.cfg.context_dev_api_key or not domain:
            return {}
        try:
            r = await self.http.post(
                "https://api.context.dev/v1/company/search",
                headers={"Authorization": f"Bearer {self.cfg.context_dev_api_key}"},
                json={"domain": domain},
            )
            return r.json() if r.status_code == 200 else {}
        except Exception:
            return {}

    async def context_people_search(self, domain: str) -> list[dict[str, Any]]:
        if not self.cfg.context_dev_api_key or not domain:
            return []
        try:
            r = await self.http.post(
                "https://api.context.dev/v1/people/search",
                headers={"Authorization": f"Bearer {self.cfg.context_dev_api_key}"},
                json={"company_domains": [domain], "limit": 10},
            )
            if r.status_code == 200:
                data = r.json()
                return data.get("people") or data.get("results") or []
        except Exception:
            pass
        return []

    async def context_people_enrich(self, linkedin_url: str = "", full_name: str = "", domain: str = "") -> dict[str, Any]:
        """Enrich a single founder/CEO via Context.dev /v1/people/enrich (avatar_url, bio, location, role)."""
        if not self.cfg.context_dev_api_key:
            return {}
        payload: dict[str, Any] = {}
        if linkedin_url:
            payload["social_urls"] = [linkedin_url]
        elif full_name:
            payload["name"] = full_name
            if domain:
                payload["company_domain"] = domain
        else:
            return {}
        try:
            r = await self.http.post(
                "https://api.context.dev/v1/people/enrich",
                headers={"Authorization": f"Bearer {self.cfg.context_dev_api_key}"},
                json=payload,
            )
            return r.json() if r.status_code == 200 else {}
        except Exception:
            return {}

    async def _ensure_veezee_key(self) -> str | None:
        if self._veezee_exhausted:
            return None
        if self._veezee_key:
            return self._veezee_key
        try:
            r = await self.http.post("https://api.veezee.io/v1/keys/mint")
            if r.status_code == 200:
                data = r.json()
                self._veezee_key = data.get("api_key") or data.get("key")
                return self._veezee_key
        except Exception:
            pass
        return None

    async def veezee_search_leadership(self, company_name: str) -> list[dict[str, Any]]:
        key = await self._ensure_veezee_key()
        if not key or not company_name:
            return []
        try:
            r = await self.http.get(
                "https://api.veezee.io/v1/linkedin/search",
                headers={"Authorization": f"Bearer {key}"},
                params={"current_company": company_name, "title": "Founder OR CEO", "limit": 10},
            )
            if r.status_code in (402, 429):
                self._veezee_exhausted = True
                return []
            if r.status_code == 200:
                data = r.json()
                return data.get("results") or data.get("people") or []
        except Exception:
            pass
        return []

    async def veezee_get_profile(self, linkedin_url: str) -> dict[str, Any]:
        """Fetch full LinkedIn profile (avatar, headline, location, experience, education) — 4 credits."""
        key = await self._ensure_veezee_key()
        if not key or not linkedin_url:
            return {}
        try:
            r = await self.http.get(
                "https://api.veezee.io/v1/linkedin/profiles",
                headers={"Authorization": f"Bearer {key}"},
                params={"identifier": linkedin_url, "sections": "about,experience,education"},
            )
            if r.status_code in (402, 429):
                self._veezee_exhausted = True
                return {}
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        return {}

    async def enrich_founder_linkedin_profiles(self, seed_people: list[dict[str, Any]], domain: str) -> list[str]:
        """Automatically hydrate avatar_url, headline, location, past_companies, education for known LinkedIn URLs."""
        used_sources: list[str] = []
        # Enrich up to 3 top founders per startup to conserve daily/monthly credits
        for p in seed_people[:3]:
            li = p.get("linkedin_url") or (p.get("social_links") or {}).get("linkedin", "")
            if not li:
                continue
            # Prefer Context.dev if key is configured, else Veezee free daily credits
            if self.cfg.context_dev_api_key:
                ce = await self.context_people_enrich(linkedin_url=li, full_name=p.get("full_name", ""), domain=domain)
                person = ce.get("person") or ce.get("data") or ce
                if isinstance(person, dict) and person.get("match_score", 100) >= 60:
                    if not p.get("avatar_url") and person.get("avatar_url"):
                        p["avatar_url"] = person["avatar_url"]
                    if not p.get("headline") and (person.get("headline") or person.get("current_role")):
                        p["headline"] = str(person.get("headline") or person.get("current_role") or "")
                    if not p.get("location") and person.get("location"):
                        p["location"] = str(person["location"])
                    if not p.get("bio") and person.get("bio"):
                        p["bio"] = str(person["bio"])
                    if "context_dev_enrich" not in used_sources:
                        used_sources.append("context_dev_enrich")
                    continue

            vz = await self.veezee_get_profile(li)
            prof = vz.get("profile") or vz.get("data") or vz
            if isinstance(prof, dict) and (prof.get("full_name") or prof.get("name") or prof.get("headline")):
                if not p.get("avatar_url"):
                    p["avatar_url"] = prof.get("avatar_url") or prof.get("profile_pic_url") or prof.get("photo_url") or ""
                if not p.get("headline") and prof.get("headline"):
                    p["headline"] = str(prof["headline"])
                if not p.get("location") and prof.get("location"):
                    p["location"] = str(prof["location"])
                if not p.get("bio") and prof.get("about"):
                    p["bio"] = str(prof["about"])[:600]
                exp = prof.get("experience") or []
                if isinstance(exp, list) and exp:
                    p["past_companies"] = list(
                        dict.fromkeys(str(e.get("company") or e.get("company_name") or "").strip() for e in exp if isinstance(e, dict) and (e.get("company") or e.get("company_name")))
                    )[:6]
                edu = prof.get("education") or []
                if isinstance(edu, list) and edu:
                    p["education"] = list(
                        dict.fromkeys(str(e.get("school") or e.get("school_name") or "").strip() for e in edu if isinstance(e, dict) and (e.get("school") or e.get("school_name")))
                    )[:4]
                for w in prof.get("websites") or []:
                    if isinstance(w, str):
                        c = classify_social_url(w, allow_personal=True)
                        smap = p.setdefault("social_links", {})
                        if c:
                            smap.setdefault(c[0], c[1])
                        elif w.startswith("http"):
                            smap.setdefault("portfolio", w)
                if "veezee_profile" not in used_sources:
                    used_sources.append("veezee_profile")
        return used_sources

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

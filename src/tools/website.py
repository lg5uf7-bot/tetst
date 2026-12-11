"""Local HTML extraction (Lexbor, Trafilatura, Extruct JSON-LD) and free Markdown fetch waterfall."""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urljoin, urlparse

import extruct
import trafilatura
from selectolax.lexbor import LexborHTMLParser

from .base import (
    BAD_EMAIL_DOMAINS,
    BAD_EMAIL_PREFIXES,
    EMAIL_RE,
    ROLE_WORDS_RE,
    TESTIMONIAL_PHRASES,
    classify_social_url,
    clean_domain,
    clean_person_name,
    clean_plain_text,
    is_biolink_url,
    sha256_text,
)


class WebsiteMixin:
    """Provides local browser-impersonated HTML parsing plus TinyFish/Jina/Firecrawl markdown fetch."""

    async def fetch_site_local(self, url: str) -> dict[str, Any]:
        """Fast local browser-impersonated HTML fetch + parked/bot-wall/redirect check + clean socials + emails."""
        req_dom = clean_domain(url)
        try:
            r = await self.curl.get(url, allow_redirects=True)
            html_bytes = r.content[:1_500_000]
            html_str = html_bytes.decode("utf-8", errors="ignore")
            final_url = str(r.url)
            status = r.status_code
        except Exception as exc:
            self.telemetry.record_tool_call("website_html", ok=False)
            return {"ok": False, "url": url, "status": 0, "liveness": "unreachable", "error": str(exc)}

        if status in (403, 409, 429) or (
            status < 400
            and any(
                bw in html_str[:8000].lower()
                for bw in ("just a moment...", "attention required! | cloudflare", "cf-browser-verification", "enable javascript and cookies to continue")
            )
        ):
            self.telemetry.record_tool_call("website_html", ok=False)
            return {"ok": False, "url": final_url, "status": status, "liveness": "bot_blocked", "error": f"Bot wall HTTP {status}"}

        if status >= 400 or not html_str.strip():
            self.telemetry.record_tool_call("website_html", ok=False)
            return {"ok": False, "url": final_url, "status": status, "liveness": "unreachable", "error": f"HTTP {status}"}

        final_dom = clean_domain(final_url)
        tree = LexborHTMLParser(html_str)
        title = (tree.css_first("title").text(strip=True) if tree.css_first("title") else "")[:200]
        parked_blob = f"{title} {html_str[:12000]}".lower()
        is_parked = any(
            pk in parked_blob
            for pk in (
                "this domain is for sale",
                "buy this domain",
                "domain is parked",
                "godaddy.com/domainsearch",
                "sedoparking.com",
                "parkingcrew.net",
                "hugedomains.com",
                "dan.com/buy-domain",
                "afternic.com",
                "bodis.com",
            )
        )
        if is_parked:
            self.telemetry.record_tool_call("website_html", ok=True)
            return {
                "ok": False,
                "url": final_url,
                "status": status,
                "liveness": "parked",
                "title": title,
                "error": "Parked/for-sale domain",
            }

        self.telemetry.record_tool_call("website_html", ok=True)
        is_cross_domain = bool(req_dom and final_dom and final_dom != req_dom and not final_dom.endswith(f".{req_dom}"))
        liveness = "redirected" if is_cross_domain else "alive"
        meta_desc = ""
        md_node = tree.css_first('meta[name="description"], meta[property="og:description"]')
        if md_node:
            meta_desc = clean_plain_text(md_node.attributes.get("content") or "")[:400]

        extracted_md = (
            trafilatura.extract(html_str, output_format="markdown", include_links=False, favor_precision=True) or ""
        )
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
            if (
                "ycombinator.com" not in low_u
                and (
                    any(
                        k in low_u
                        for k in (
                            "/careers", "/jobs", "/hiring", "/recruit", "recruitment", "open-roles", "openings",
                            "jobs.", "careers.", "greenhouse.io", "lever.co", "ashbyhq.com",
                            "rippling.com", "workable.com", "smartrecruiters.com", "bamboohr.com", "dover.com",
                        )
                    )
                    or any(k in txt for k in ("career", "jobs", "hiring", "open roles", "join us", "recruitment", "openings"))
                )
            ):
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
                # Filter out common site-builder/template/badge footer socials (e.g. Linear/Vercel/Framer clones)
                handle_slug = norm_u.rstrip("/").split("/")[-1].lower()
                base_root = re.sub(r"[^a-z0-9]", "", base_dom.split(".")[0].lower())
                if handle_slug in ("linear", "linearapp", "vercel", "framer", "webflow", "nextjs") and handle_slug not in base_root:
                    continue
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
            "final_domain": final_dom,
            "liveness": liveness,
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
            container_links_safe = len(container.css("a[href*='linkedin.com/in/']")) <= 1
            cand_name = ""
            for h in container.css("h2, h3, h4, h5, strong, a"):
                ht = clean_person_name(h.text(strip=True) or "")
                if ht.lower() in bad_headings or any(
                    bw in ht.lower()
                    for bw in ("strategy", "committee", "department", "leadership", "management", "capital", "ventures", "series", "fund", "partners")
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

    async def fetch_markdown_waterfall(self, url: str) -> dict[str, Any]:
        """Fetch page markdown via local HTML first, falling back to TinyFetch, Jina Reader, and Firecrawl."""
        local = await self.fetch_site_local(url)
        if local.get("ok") and len(local.get("markdown", "")) >= 300:
            return {"source": "local_html", **local}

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
                        self.telemetry.record_tool_call("tinyfish_fetch", ok=True)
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
                    self.telemetry.record_tool_call("tinyfish_fetch", ok=False, msg=f"HTTP {tr.status_code}: {tr.text[:100]}")
            except Exception as exc:
                self.telemetry.record_tool_call("tinyfish_fetch", ok=False, msg=str(exc))

        try:
            ctx_headers = {"Accept": "text/plain", "X-Retain-Images": "none", "X-Timeout": "20"}
            if self.cfg.context_dev_api_key:
                ctx_headers["Authorization"] = f"Bearer {self.cfg.context_dev_api_key}"
            cr = await self.http.get(f"https://r.context.dev/{url}", headers=ctx_headers, timeout=22.0)
            if cr.status_code == 429:
                cr = await self.http.get(f"https://r.context.dev/{url}", headers=ctx_headers, timeout=22.0)
            if cr.status_code == 200 and len(cr.text.strip()) > 150:
                self.telemetry.record_tool_call("context_reader", ok=True)
                return {
                    "ok": True,
                    "source": "context_reader",
                    "url": url,
                    "markdown": cr.text[:8000],
                    "social_map": local.get("social_map", {}),
                    "emails": local.get("emails", []),
                }
        except Exception:
            pass

        try:
            headers = {"Accept": "text/plain"}
            if self.cfg.jina_api_key:
                headers["Authorization"] = f"Bearer {self.cfg.jina_api_key}"
            jr = await self.http.get(f"https://r.jina.ai/{url}", headers=headers, timeout=25.0)
            if jr.status_code == 200 and len(jr.text.strip()) > 150:
                self.telemetry.record_tool_call("jina_reader", ok=True)
                return {
                    "ok": True,
                    "source": "jina_reader",
                    "url": url,
                    "markdown": jr.text[:8000],
                    "social_map": local.get("social_map", {}),
                    "emails": local.get("emails", []),
                }
        except Exception as exc:
            self.telemetry.record_tool_call("jina_reader", ok=False, msg=str(exc))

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

    async def fetch_biolink_socials(self, url: str, company_domain: str = "") -> dict[str, str]:
        """Expand a Linktree / bio.link / bento.me / beacons.ai page and extract all personal social links."""
        if not is_biolink_url(url):
            return {}
        try:
            r = await self.curl.get(url, allow_redirects=True)
            if r.status_code >= 400 or not r.content:
                self.telemetry.record_tool_call("biolink", ok=False, msg=f"HTTP {r.status_code}")
                return {}
            html_str = r.content[:600_000].decode("utf-8", errors="ignore")
        except Exception as exc:
            self.telemetry.record_tool_call("biolink", ok=False, msg=str(exc))
            return {}

        socials: dict[str, str] = {}
        try:
            tree = LexborHTMLParser(html_str)
            for a in tree.css("a[href]"):
                href = (a.attributes.get("href") or "").strip()
                if not href or href.startswith("#"):
                    continue
                if href.lower().startswith("mailto:"):
                    em = href[7:].split("?")[0].strip().lower()
                    if (
                        EMAIL_RE.match(em)
                        and em.split("@")[-1] not in BAD_EMAIL_DOMAINS
                        and not em.startswith(BAD_EMAIL_PREFIXES)
                    ):
                        socials.setdefault("email", em)
                    continue
                abs_u = urljoin(str(r.url), href)
                if is_biolink_url(abs_u):
                    continue
                cls = classify_social_url(abs_u, allow_personal=True)
                if cls:
                    socials.setdefault(cls[0], cls[1])
                elif abs_u.startswith("http"):
                    ldom = clean_domain(abs_u)
                    if ldom and (not company_domain or ldom != company_domain):
                        if not any(b in ldom for b in ("linktr.ee", "bio.link", "bento.me", "beacons.ai", "cookie", "privacy", "terms", "sentry.io", "w3.org")):
                            socials.setdefault("portfolio", abs_u.split("#")[0].rstrip("/"))
        except Exception:
            pass

        # Also scan embedded JSON/text (e.g. Linktree __NEXT_DATA__) for social URLs
        for raw_u in re.findall(r"https?://[^\s\"'<>\\]+", html_str[:250_000]):
            if is_biolink_url(raw_u):
                continue
            cls = classify_social_url(raw_u, allow_personal=True)
            if cls:
                socials.setdefault(cls[0], cls[1])

        if "email" not in socials:
            for em in EMAIL_RE.findall(html_str[:120_000]):
                eml = em.lower()
                if (
                    eml.split("@")[-1] not in BAD_EMAIL_DOMAINS
                    and not eml.startswith(BAD_EMAIL_PREFIXES)
                    and not eml.endswith((".png", ".jpg", ".svg", ".webp"))
                ):
                    socials.setdefault("email", eml)
                    break

        self.telemetry.record_tool_call("biolink", ok=True)
        return socials


"""Modular FreeToolkit package combining YC, website, search, X, GitHub, and Wikipedia tools."""

from __future__ import annotations

from typing import Any

from .base import (
    BAD_EMAIL_DOMAINS,
    BAD_EMAIL_PREFIXES,
    CREDENTIAL_SUFFIX_RE,
    EMAIL_RE,
    ROLE_WORDS_RE,
    TESTIMONIAL_PHRASES,
    FreeToolkitBase,
    classify_social_url,
    clean_domain,
    clean_person_name,
    clean_plain_text,
    is_biolink_url,
    sha256_text,
)
from .github import GitHubMixin
from .search import SearchMixin
from .website import WebsiteMixin
from .wikipedia import WikipediaMixin
from .x_profile import XProfileMixin
from .yc import YC_OSS_ALL_URL, YCMixin


class FreeToolkit(
    YCMixin,
    WebsiteMixin,
    SearchMixin,
    XProfileMixin,
    GitHubMixin,
    WikipediaMixin,
    FreeToolkitBase,
):
    """Unified, free-first async toolkit aggregating all modular enrichment mixins."""

    async def enrich_founders_free(
        self, seed_people: list[dict[str, Any]], domain: str, company_name: str
    ) -> list[str]:
        """Hydrate founder avatar_url, headline, location, portfolio, email, and LinkedIn snippets for $0 in parallel."""
        import asyncio

        used: list[str] = []

        async def _hydrate_one(p: dict[str, Any]) -> None:
            smap = p.setdefault("social_links", {})
            x_url = p.get("twitter_url") or smap.get("x", "")
            gh_url = smap.get("github", "")
            li_url = p.get("linkedin_url") or smap.get("linkedin", "")
            li_slug = li_url.rstrip("/").split("/")[-1] if "/in/" in li_url else ""

            async def _probe_unavatar(platform: str, handle: str) -> str:
                h = (handle or "").strip().lstrip("@")
                if not h:
                    return ""
                cand = f"https://unavatar.io/{platform}/{h}?fallback=false"
                try:
                    r = await self.http.get(cand, follow_redirects=True, timeout=6.0)
                    ctype = (r.headers.get("content-type") or "").lower()
                    if r.status_code == 200 and ctype.startswith("image/") and len(r.content) > 200:
                        return cand
                except Exception:
                    pass
                return ""

            async def _do_li_avatar() -> str:
                return await _probe_unavatar("linkedin", li_slug) if li_slug else ""

            async def _do_x() -> dict[str, Any]:
                return await self.fetch_x_profile(x_url) if x_url else {}

            async def _do_gh() -> dict[str, Any]:
                return await self.fetch_github_user(gh_url) if gh_url else {}

            async def _do_search() -> list[dict[str, str]]:
                if not (li_slug or p.get("full_name")):
                    return []
                q = (
                    f"site:linkedin.com/in/{li_slug}"
                    if li_slug
                    else f'site:linkedin.com/in/ "{p.get("full_name")}" "{company_name}"'
                )
                return await self.web_search_waterfall(q, num=3)

            li_av, xp, gh, hits = await asyncio.gather(_do_li_avatar(), _do_x(), _do_gh(), _do_search())

            if xp:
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

            if gh:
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

            if hits:
                p["linkedin_search_snippets"] = [f"{h['title']} — {h['snippet']}" for h in hits[:2]]
                if not li_url and "/in/" in (hits[0].get("url") or ""):
                    c = classify_social_url(hits[0]["url"], allow_personal=True)
                    if c:
                        smap.setdefault("linkedin", c[1])
                        p["linkedin_url"] = c[1]
                        li_slug_new = c[1].rstrip("/").split("/")[-1]
                        if not li_av and li_slug_new:
                            cand = f"https://unavatar.io/linkedin/{li_slug_new}?fallback=false"
                            try:
                                r = await self.http.get(cand, follow_redirects=True, timeout=6.0)
                                ctype = (r.headers.get("content-type") or "").lower()
                                if r.status_code == 200 and ctype.startswith("image/") and len(r.content) > 200:
                                    li_av = cand
                            except Exception:
                                pass
                if "tinysearch_linkedin" not in used:
                    used.append("tinysearch_linkedin")

            # Expand any Linktree / bio-link hub discovered in founder X bio, GitHub blog, or seed socials
            biolink_candidates: list[str] = []
            for cand_u in (
                smap.get("linktree"),
                smap.get("biolink"),
                smap.get("portfolio"),
                p.get("website"),
                xp.get("website") if xp else "",
                gh.get("blog") if gh else "",
            ):
                if isinstance(cand_u, str) and is_biolink_url(cand_u) and cand_u not in biolink_candidates:
                    biolink_candidates.append(cand_u)
            for bu in biolink_candidates[:2]:
                bio_socials = await self.fetch_biolink_socials(bu, company_domain=domain)
                if bio_socials:
                    for bk, bv in bio_socials.items():
                        smap.setdefault(bk, bv)
                    if bio_socials.get("linkedin") and not p.get("linkedin_url"):
                        p["linkedin_url"] = bio_socials["linkedin"]
                        li_url = bio_socials["linkedin"]
                        if not li_av and "/in/" in li_url:
                            li_av = await _probe_unavatar("linkedin", li_url.rstrip("/").split("/")[-1])
                    if bio_socials.get("x") and not p.get("twitter_url"):
                        p["twitter_url"] = bio_socials["x"]
                    if "biolink" not in used:
                        used.append("biolink")

            xh = (smap.get("x") or "").rstrip("/").split("/")[-1].lstrip("@")
            ghh = (smap.get("github") or "").rstrip("/").split("/")[-1].lstrip("@")
            tkh = (smap.get("tiktok") or "").rstrip("/").split("/")[-1].lstrip("@")
            yth = ""
            yt_u = str(smap.get("youtube") or "").rstrip("/")
            if "/@" in yt_u:
                yth = yt_u.split("/@")[-1].split("/")[0].lstrip("@")
            elif any(seg in yt_u for seg in ("/c/", "/user/")):
                yth = yt_u.split("/")[-1].lstrip("@")

            x_av = (xp.get("avatar_url") if xp else "") or (f"https://unavatar.io/x/{xh}" if xh else "")
            gh_av = (gh.get("avatar_url") if gh else "") or (f"https://github.com/{ghh}.png" if ghh else "")
            if li_av:
                p["avatar_url"] = li_av
                p["linkedin_avatar_url"] = li_av
            elif x_av:
                p["avatar_url"] = x_av
            elif gh_av:
                p["avatar_url"] = gh_av
            else:
                tk_av = await _probe_unavatar("tiktok", tkh) if tkh else ""
                if tk_av:
                    p["avatar_url"] = tk_av
                else:
                    yt_av = await _probe_unavatar("youtube", yth) if yth else ""
                    if yt_av:
                        p["avatar_url"] = yt_av
                    elif p.get("yc_avatar_url"):
                        p["avatar_url"] = p["yc_avatar_url"]
                        if "yc_avatar" not in used:
                            used.append("yc_avatar")
                    else:
                        p["avatar_url"] = ""
            p["_avatar_probed"] = True

        await asyncio.gather(*(_hydrate_one(p) for p in seed_people[:4]))
        return used


__all__ = [
    "BAD_EMAIL_DOMAINS",
    "BAD_EMAIL_PREFIXES",
    "CREDENTIAL_SUFFIX_RE",
    "EMAIL_RE",
    "FreeToolkit",
    "FreeToolkitBase",
    "GitHubMixin",
    "ROLE_WORDS_RE",
    "SearchMixin",
    "TESTIMONIAL_PHRASES",
    "WebsiteMixin",
    "WikipediaMixin",
    "XProfileMixin",
    "YCMixin",
    "YC_OSS_ALL_URL",
    "classify_social_url",
    "clean_domain",
    "clean_person_name",
    "clean_plain_text",
    "is_biolink_url",
    "sha256_text",
]

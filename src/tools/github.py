"""Verified GitHub organization and user profile lookup tools (zero blind name guessing)."""

from __future__ import annotations

import re
from typing import Any

from selectolax.lexbor import LexborHTMLParser

from .base import clean_plain_text


def _parse_star_count(raw: str) -> int:
    s = (raw or "").strip().lower().replace(",", "")
    if not s:
        return 0
    try:
        if s.endswith("k"):
            return int(float(s[:-1]) * 1000)
        if s.endswith("m"):
            return int(float(s[:-1]) * 1_000_000)
        return int(float(s))
    except Exception:
        return 0


class GitHubMixin:
    """Provides verified GitHub organization star/license metadata and explicit user profile lookup."""

    async def fetch_github_org(self, org_or_name: str, expected_domain: str = "") -> dict[str, Any]:
        """Fetch verified GitHub org metadata and top non-fork repositories sorted by stars descending."""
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
                self.telemetry.record_tool_call("github_org", ok=True)
                return {
                    "github_org": login,
                    "github_url": f"https://github.com/{login}",
                    "github_stars": total_stars,
                    "public_repos_count": len(public_repos),
                    "top_repos": top_repos,
                    "blog": org.get("blog") or "",
                }
            elif r.status_code in (403, 429):
                # Fallback to public GitHub org HTML page when unauthenticated API quota is exhausted
                hr = await self.curl.get(
                    f"https://github.com/orgs/{cand}/repositories?sort=stargazers",
                    allow_redirects=True,
                )
                if hr.status_code == 200 and hr.text:
                    tree = LexborHTMLParser(hr.text)
                    top_repos = []
                    total_stars = 0
                    for a in tree.css('a[href$="/stargazers"]')[:8]:
                        href = a.attributes.get("href") or ""
                        parts = [p for p in href.split("/") if p]
                        rname = parts[1] if len(parts) >= 3 else ""
                        st = _parse_star_count(a.text(strip=True))
                        if rname:
                            total_stars += st
                            top_repos.append({"name": rname, "stars": st, "license": None, "desc": ""})
                    if top_repos:
                        self.telemetry.record_tool_call("github_org", ok=True)
                        return {
                            "github_org": cand,
                            "github_url": f"https://github.com/{cand}",
                            "github_stars": total_stars,
                            "public_repos_count": len(top_repos),
                            "top_repos": top_repos[:5],
                            "blog": "",
                        }
                self.telemetry.record_tool_call("github_org", ok=False, msg=f"{cand} HTTP {r.status_code}")
        except Exception as exc:
            self.telemetry.record_tool_call("github_org", ok=False, msg=f"{cand} {exc}")
        return {}

    async def fetch_github_user(self, handle_or_url: str) -> dict[str, Any]:
        """Look up a GitHub user profile ONLY from an explicit github.com URL or handle (no blind name search)."""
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
                    self.telemetry.record_tool_call("github_user", ok=False, msg=f"{login} HTTP {r.status_code}")
                return {}
            u = r.json()
            self.telemetry.github_user_ok += 1
            self.telemetry.record_tool_call("github_user", ok=True)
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
            self.telemetry.record_tool_call("github_user", ok=False, msg=str(exc))
            return {}

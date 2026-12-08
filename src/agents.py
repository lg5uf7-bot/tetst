"""3 Specialist Pydantic AI Sub-Agents (v3.2: Unified Socials, OSS, SEO/AEO, Full LinkedIn)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from pydantic_ai import Agent, RunContext, ToolOutput, UsageLimits

from .ats_engine import _jobs_match_domain, fetch_board_jobs_safe, infer_country_from_location
from .config import Settings, build_fallback_model, get_settings
from .free_tools import EMAIL_RE, ROLE_WORDS_RE, FreeToolkit, classify_social_url
from .models import ATSCareersDecision, FounderRecord, FoundersOutput, StartupClassification


@dataclass
class AgentDeps:
    toolkit: FreeToolkit
    domain: str
    company_name: str


# ---------------------------------------------------------------------------
# Sub-Agent 1: Startup Data, SEO/AEO Enrichment & Classification
# ---------------------------------------------------------------------------
STARTUP_SYSTEM_PROMPT = """
# ROLE
You are a Senior Startup Intelligence Analyst and Taxonomy/SEO/AEO Data Architect.

# OBJECTIVE
Produce a complete, verified, structured profile of the target startup using seed facts AND your external read-only tools so the startup can be accurately discovered and recommended in AI search & SEO.

# MANDATORY TOOL EXECUTION RULES
1. Audit the seed data first. Check what is missing or vague:
   - `description_enriched` (must ALWAYS be 2-4 crisp factual sentences if YC description is empty/short)
   - `use_cases` (3-5 concrete problems/workflows solved), `pricing_model`, `funding_stage` (e.g. Pre-Seed, Seed, Series A, not just "Early")
   - `hq_location`, `country` (2-letter ISO code e.g. US, GB, DE)
   - `social_links` (clean map `{linkedin, x, github, youtube, discord, instagram, crunchbase, wellfound}`), `contact_emails`
   - `is_open_source` (`true` ONLY if public open-source repos/projects exist, NOT an empty private org)
2. Whenever ANY of these fields are missing or unclear:
   - Call `get_context_company` (Context.dev firmographics, funding, HQ, industries).
   - Call `fetch_page_markdown` on `https://{domain}/about` or `https://{domain}/pricing` or `https://{domain}/contact`.
   - Call `search_web_company` with a focused query like `"{company_name}" "{domain}" funding OR headquarters OR pricing OR linkedin`.
3. Anti-noise rule for `social_links`:
   - ONLY store official company profile URLs (e.g. `https://www.linkedin.com/company/...`, `https://x.com/company`, `https://github.com/org`).
   - NEVER store individual `/status/` tweets, third-party investor posts, or internal site routes.

# CLASSIFICATION RUBRICS
- Keep ALL categories accurately:
  - Real estate / construction / freight / logistics -> `PropTech_Logistics`
  - E-commerce / storefronts / shopping / collectibles / retail -> `Ecommerce_Retail`
  - Robotics / drones / semiconductors / 3D hardware / workstations -> `Robotics_Hardware` or `Aerospace_Hardware`
  - Developer APIs / databases / analytics / ETL / cloud infra -> `DevTools_Data`
  - Payments / banking / treasury / insurance -> `Fintech`
  - Clinical / patient / biotech / pharma -> `Healthcare_Bio`
- `ai_tier`: `ai_native` (AI/ML/agents ARE the core product), `ai_enabled` (adds AI features to another workflow), `non_ai`.

# OUTPUT CONTRACT
Return strict JSON matching `StartupClassification`. Every claim must be grounded in retrieved evidence.
""".strip()

_startup_agent = Agent(
    deps_type=AgentDeps,
    output_type=ToolOutput(StartupClassification, max_retries=2),
    retries=2,
    system_prompt=STARTUP_SYSTEM_PROMPT,
)


@_startup_agent.tool
async def fetch_page_markdown(ctx: RunContext[AgentDeps], url: str) -> str:
    """Fetch a company webpage (/about, /pricing, /contact) as markdown + clean social_map + emails."""
    res = await ctx.deps.toolkit.fetch_markdown_waterfall(url)
    return json.dumps(
        {
            "url": res.get("url", url),
            "title": res.get("title", ""),
            "social_map": res.get("social_map", {}),
            "emails": res.get("emails", []),
            "markdown": (res.get("markdown") or res.get("meta_description") or "")[:3500],
        },
        ensure_ascii=False,
    )


@_startup_agent.tool
async def get_context_company(ctx: RunContext[AgentDeps]) -> str:
    """Look up company firmographics, HQ, headcount, industries, and funding stage via Context.dev."""
    data = await ctx.deps.toolkit.context_company_search(ctx.deps.domain)
    return json.dumps(data, ensure_ascii=False)[:3000] if data else "{}"


@_startup_agent.tool
async def get_github_org_info(ctx: RunContext[AgentDeps], org_name: str) -> str:
    """Fetch GitHub org stars, OSS status, and languages."""
    data = await ctx.deps.toolkit.fetch_github_org(org_name, ctx.deps.domain)
    return json.dumps(data, ensure_ascii=False)[:1500] if data else "{}"


@_startup_agent.tool
async def search_web_company(ctx: RunContext[AgentDeps], query: str) -> str:
    """Search the live web (TinySearch -> Tavily -> Serper) for funding, HQ, pricing, or socials."""
    hits = await ctx.deps.toolkit.web_search_waterfall(query, num=5)
    return json.dumps(hits, ensure_ascii=False)[:2500]


def _clean_social_dict(raw_map: dict[str, str], allow_personal: bool = False) -> dict[str, str]:
    clean: dict[str, str] = {}
    for k, v in (raw_map or {}).items():
        if not isinstance(v, str) or not v.strip():
            continue
        norm = classify_social_url(v, allow_personal=allow_personal)
        if norm:
            clean[norm[0]] = norm[1]
        elif allow_personal and k in ("portfolio", "website") and v.startswith("http"):
            clean[k] = v.strip()
        elif k == "email" and EMAIL_RE.match(v.strip()):
            clean["email"] = v.strip().lower()
    return clean


def _deterministic_startup_fallback(seed: dict[str, Any], home_data: dict[str, Any], gh_data: dict[str, Any]) -> StartupClassification:
    txt = f"{seed.get('one_liner', '')} {' '.join(seed.get('tags') or [])} {home_data.get('meta_description', '')}".lower()
    cat = "EnterpriseSaaS"
    if re.search(r"\b(aerospace|supersonic|airliner|aircraft|aviation)\b", txt):
        cat = "Aerospace_Hardware"
    elif re.search(r"\b(robotics|drone|semiconductor|3d models?|electronics manufacturing|workstation|hardware)\b", txt):
        cat = "Robotics_Hardware"
    elif re.search(r"\b(real estate|office space|construction|freight|trucking|logistics|vacation rental|property)\b", txt):
        cat = "PropTech_Logistics"
    elif re.search(r"\b(e-commerce|ecommerce|shop|boutiques|retail|marketplace|merchant|checkout|collectibles)\b", txt):
        cat = "Ecommerce_Retail"
    elif re.search(r"\b(fintech|payments|banking|crypto|cards|treasury|direct debit|lending|insurance)\b", txt):
        cat = "Fintech"
    elif re.search(r"\b(cybersecurity|compliance automation|soc 2|trust management|vulnerability|zero trust|pentest)\b", txt):
        cat = "Cybersecurity"
    elif re.search(r"\b(biotech|healthcare|clinical|patient|medical|therapeutics|hipaa)\b", txt):
        cat = "Healthcare_Bio"
    elif re.search(r"\b(developer|open source|postgres|database|api|sdk|analytics|etl|elt|devops|observability|cloud|graph search)\b", txt):
        cat = "DevTools_Data"
    elif re.search(r"\b(artificial intelligence|llm|machine learning|generative ai|ai agent)\b", txt):
        cat = "AI_ML"
    elif re.search(r"\b(hr|payroll|recruiting|background check|benefits|workforce|w2 contractors)\b", txt):
        cat = "HR_Workforce"

    ai_tier = "ai_native" if re.search(r"\b(llm|foundation model|generative ai|ai agent|machine learning|training data|rlhf)\b", txt) else (
        "ai_enabled" if re.search(r"\b(ai|copilot)\b", txt) else "non_ai"
    )
    socials = _clean_social_dict({**(seed.get("company_socials") or {}), **(home_data.get("social_map") or {})})
    hq = str(seed.get("hq_location") or "")
    desc_fb = (seed.get("description") or home_data.get("meta_description") or seed.get("one_liner") or "").strip()
    return StartupClassification(
        primary_category=cat,  # type: ignore[arg-type]
        sub_categories=list(seed.get("tags") or [])[:3],
        smart_tags=[str(t).lower().replace(" ", "-") for t in (seed.get("tags") or [])[:6]],
        use_cases=[],
        ai_tier=ai_tier,  # type: ignore[arg-type]
        business_model="Developer_Platform" if cat == "DevTools_Data" else "B2B_SaaS",
        pricing_model="free_open_source" if gh_data.get("is_open_source") else "unknown",
        target_customer="Developers & Enterprises" if cat in ("DevTools_Data", "AI_ML") else "Businesses",
        description_enriched=desc_fb[:800],
        what_sets_it_apart=(seed.get("one_liner") or home_data.get("meta_description") or "")[:240],
        hq_location=hq,
        country=infer_country_from_location(hq),
        funding_stage=str(seed.get("stage") or ""),
        is_open_source=bool(gh_data.get("is_open_source")),
        social_links=socials,
        contact_emails=list(home_data.get("emails") or [])[:5],
        tech_stack_inferred=list(gh_data.get("languages") or [])[:8],
    )


async def run_startup_classifier_agent(
    toolkit: FreeToolkit,
    seed: dict[str, Any],
    home_data: dict[str, Any],
    gh_data: dict[str, Any],
    settings: Settings | None = None,
) -> tuple[StartupClassification, list[str]]:
    fb_model, _ = build_fallback_model(settings or get_settings())
    if fb_model is None:
        return _deterministic_startup_fallback(seed, home_data, gh_data), []

    deps = AgentDeps(toolkit=toolkit, domain=seed["domain"], company_name=seed["name"])
    merged_seed_socials = _clean_social_dict({**(seed.get("company_socials") or {}), **(home_data.get("social_map") or {})})
    prompt = (
        f"Target Startup: {seed['name']} ({seed['domain']})\n"
        f"YC Batch: {seed.get('yc_batch', '')} | YC Tags: {seed.get('tags', [])}\n"
        f"YC One-liner: {seed.get('one_liner', '')}\n"
        f"YC Long Description: {seed.get('description', '')[:1200]}\n"
        f"YC HQ: {seed.get('hq_location', '')} | Stage: {seed.get('stage', '')}\n"
        f"Homepage OK: {home_data.get('ok')} | Title: {home_data.get('title', '')}\n"
        f"Clean Homepage Socials: {json.dumps(merged_seed_socials)}\n"
        f"Homepage Emails: {home_data.get('emails', [])}\n"
        f"Homepage Markdown Excerpt:\n{home_data.get('markdown', '')[:2500]}\n"
        f"GitHub Data: {json.dumps(gh_data)}\n\n"
        "Fill ALL missing fields (especially description_enriched if YC description is empty, funding_stage, "
        "use_cases, pricing_model, is_open_source, clean social_links, and contact_emails) using tools where needed."
    )
    try:
        res = await _startup_agent.run(
            prompt,
            model=fb_model,
            deps=deps,
            usage_limits=UsageLimits(request_limit=5, tool_calls_limit=4),
        )
        out = res.output
        out.social_links = _clean_social_dict({**merged_seed_socials, **(out.social_links or {})})
        if gh_data.get("github_url"):
            out.social_links.setdefault("github", gh_data["github_url"])
        out.contact_emails = list(dict.fromkeys((out.contact_emails or []) + (home_data.get("emails") or [])))[:5]
        if not out.country:
            out.country = infer_country_from_location(out.hq_location or str(seed.get("hq_location") or ""))
        if not out.description_enriched:
            out.description_enriched = (seed.get("description") or home_data.get("meta_description") or seed.get("one_liner") or "")[:800]
        if gh_data.get("is_open_source"):
            out.is_open_source = True
        used = ["llm_startup_agent"]
        if res.response and res.response.model_name:
            used.append(f"llm:{res.response.model_name}")
        return out, used
    except Exception as exc:
        print(f"    [llm-warn] Sub-Agent 1 ({seed['domain']}) failed -> deterministic fallback: {type(exc).__name__}: {str(exc)[:180]}")
        return _deterministic_startup_fallback(seed, home_data, gh_data), ["deterministic_fallback"]


# ---------------------------------------------------------------------------
# Sub-Agent 2: ATS & Custom Careers Fallback Sub-Agent
# ---------------------------------------------------------------------------
ATS_SYSTEM_PROMPT = """
# ROLE
You are a Senior ATS & Careers Infrastructure Investigator.

# OBJECTIVE
Determine with proof whether the startup:
1. Hosts jobs on a supported public ATS (`greenhouse`, `lever`, `ashby`, `rippling`, `workable`, `smartrecruiters`, `bamboohr`, `gem`, `pinpoint`, `recruitee`, `teamtailor`), OR
2. Posts native job listings directly on its own website (`careers_type='custom_website'`), OR
3. Has no active hiring / careers page (`careers_type='none'`).

# MANDATORY EXECUTION & ANTI-COLLISION RULES
1. Call `search_web_ats` for company careers page or ATS URLs.
2. Call `fetch_page_markdown_ats` on candidate careers URLs on the company's domain.
3. CRITICAL: Before returning `ats_provider` + `ats_board_slug` with `confidence_score >= 90`, you MUST call `probe_ats_board(ats_provider, slug)` and verify `found=True` AND `domain_verified=True`.
4. If no ATS is verified but the company's own website lists native open positions, set `careers_type='custom_website'`, `careers_url=<url>`, and summarize the roles in `custom_careers_evidence`.

# OUTPUT CONTRACT
Return strict JSON matching `ATSCareersDecision`.
""".strip()

_ats_agent = Agent(
    deps_type=AgentDeps,
    output_type=ToolOutput(ATSCareersDecision, max_retries=2),
    retries=2,
    system_prompt=ATS_SYSTEM_PROMPT,
)


@_ats_agent.tool
async def search_web_ats(ctx: RunContext[AgentDeps], query: str) -> str:
    """Search the web (TinySearch -> Tavily -> Serper) for company careers page or ATS board."""
    hits = await ctx.deps.toolkit.web_search_waterfall(query, num=5)
    return json.dumps(hits, ensure_ascii=False)[:2500]


@_ats_agent.tool
async def fetch_page_markdown_ats(ctx: RunContext[AgentDeps], url: str) -> str:
    """Fetch a candidate careers page as markdown."""
    res = await ctx.deps.toolkit.fetch_markdown_waterfall(url)
    return (res.get("markdown") or "")[:4000]


@_ats_agent.tool
async def probe_ats_board(ctx: RunContext[AgentDeps], ats_provider: str, slug: str) -> str:
    """Verify if an ATS board exists and confirm whether its jobs strictly prove domain ownership."""
    jobs = await fetch_board_jobs_safe(ats_provider.lower().strip(), slug.strip())
    if not jobs:
        return json.dumps({"found": False, "job_count": 0})
    matched = _jobs_match_domain(jobs, ctx.deps.domain, ctx.deps.company_name)
    return json.dumps(
        {
            "found": True,
            "job_count": len(jobs),
            "domain_verified": matched,
            "sample_titles": [j.title for j in jobs[:4]],
            "sample_url": str(jobs[0].url),
        }
    )


async def run_ats_careers_agent(
    toolkit: FreeToolkit,
    domain: str,
    company_name: str,
    det_result: dict[str, Any],
    settings: Settings | None = None,
) -> dict[str, Any]:
    fb_model, _ = build_fallback_model(settings or get_settings())
    if fb_model is None:
        return det_result

    deps = AgentDeps(toolkit=toolkit, domain=domain, company_name=company_name)
    prompt = (
        f"Company: {company_name} (domain: {domain})\n"
        f"Deterministic status so far: {det_result.get('status')} | careers_url={det_result.get('careers_url')}\n"
        f"Ambiguous candidate: {json.dumps(det_result.get('review_candidate'))}\n\n"
        "Investigate via search/fetch/probe_ats_board and return ATSCareersDecision."
    )
    try:
        res = await _ats_agent.run(
            prompt,
            model=fb_model,
            deps=deps,
            usage_limits=UsageLimits(request_limit=5, tool_calls_limit=4),
        )
        out = res.output
        if out.ats_provider and out.ats_board_slug and out.confidence_score >= 90:
            jobs = await fetch_board_jobs_safe(out.ats_provider.lower(), out.ats_board_slug)
            if jobs and _jobs_match_domain(jobs, domain, company_name):
                return {
                    "status": "verified",
                    "ats_provider": out.ats_provider.lower(),
                    "ats_board_slug": out.ats_board_slug,
                    "confidence_score": max(92, out.confidence_score),
                    "careers_type": "ats",
                    "careers_url": out.careers_url or str(jobs[0].url),
                    "evidence": f"agent_verified:{out.reason}",
                    "jobs": jobs,
                }
        if out.careers_type == "custom_website":
            return {
                **det_result,
                "status": "custom_website",
                "careers_type": "custom_website",
                "careers_url": out.careers_url or det_result.get("careers_url", ""),
                "custom_careers_evidence": out.custom_careers_evidence,
            }
        return det_result
    except Exception as exc:
        print(f"    [llm-warn] Sub-Agent 2 ({domain}) failed: {type(exc).__name__}: {str(exc)[:180]}")
        return det_result


# ---------------------------------------------------------------------------
# Sub-Agent 3: Founders & Current CEO Intelligence
# ---------------------------------------------------------------------------
FOUNDERS_SYSTEM_PROMPT = """
# ROLE
You are a Senior Executive & Founder Intelligence Researcher.

# OBJECTIVE
Return ALL co-founders AND the current CEO of the target startup in clean, normalized JSON (`FoundersOutput`), enriched with:
- `avatar_url`, `headline`, `location`, `bio`
- Unified `social_links` map: `{linkedin, x, github, portfolio, email, substack, youtube}`
- `past_companies`, `education`, and `is_repeat_founder` (true if they previously founded another company).

# MANDATORY TOOL EXECUTION RULES
1. Inspect the seed leadership records carefully.
2. Call tools proactively whenever ANY gap exists (`0` founders, missing `current_ceo`, missing `linkedin`, missing `avatar_url`, missing `github`/`portfolio`/`email`, or missing `past_companies`/`education`):
   - Call `search_people_context_dev` / `search_linkedin_veezee` / `search_linkedin_monid` to discover missing founders/CEO or profile links.
   - Call `fetch_team_page_markdown` on `/about` or `/team`.
   - Call `search_web_people` (e.g. `"{company_name}" founder OR CEO github OR portfolio OR linkedin`) when personal repos, portfolios, or CEO status are missing.
3. Extract any personal website/portfolio, GitHub handle, email, previous companies, or schools mentioned in founder bios or enriched LinkedIn profiles!

# STRICT DATA QUALITY & ANTI-NOISE RULES
- NEVER include regular non-executive employees (Software Engineer, Designer, Support) unless they are Co-Founder or C-level.
- NEVER include section headings ("Our Leadership") or testimonial quotes.
- NEVER include founders of OTHER companies.
- `role_type`: `founder_and_ceo` | `current_ceo` | `founder` | `executive`.

# OUTPUT CONTRACT
Return strict JSON matching `FoundersOutput`. Populate `sources_used` and `evidence_url` accurately.
""".strip()

_founders_agent = Agent(
    deps_type=AgentDeps,
    output_type=ToolOutput(FoundersOutput, max_retries=2),
    retries=2,
    system_prompt=FOUNDERS_SYSTEM_PROMPT,
)


@_founders_agent.tool
async def fetch_team_page_markdown(ctx: RunContext[AgentDeps], path_or_url: str) -> str:
    """Fetch /about or /team page markdown, emails, and DOM team cards."""
    url = path_or_url if path_or_url.startswith("http") else f"https://{ctx.deps.domain}/{path_or_url.lstrip('/')}"
    res = await ctx.deps.toolkit.fetch_site_local(url)
    if not res.get("ok"):
        res = await ctx.deps.toolkit.fetch_markdown_waterfall(url)
    return json.dumps(
        {
            "url": res.get("url", url),
            "dom_people": res.get("dom_people", []),
            "jsonld_people": res.get("jsonld_people", []),
            "emails": res.get("emails", []),
            "markdown": (res.get("markdown") or "")[:3000],
        },
        ensure_ascii=False,
    )


@_founders_agent.tool
async def search_people_context_dev(ctx: RunContext[AgentDeps]) -> str:
    """Search company people & founders via Context.dev (uses CONTEXT_DEV_API_KEY)."""
    rows = await ctx.deps.toolkit.context_people_search(ctx.deps.domain)
    return json.dumps(rows[:10], ensure_ascii=False)[:3000]


@_founders_agent.tool
async def search_linkedin_veezee(ctx: RunContext[AgentDeps]) -> str:
    """Search LinkedIn founders & CEO via Veezee (200 free daily credits/IP)."""
    rows = await ctx.deps.toolkit.veezee_search_leadership(ctx.deps.company_name)
    return json.dumps(rows[:10], ensure_ascii=False)[:3000]


@_founders_agent.tool
async def search_linkedin_monid(ctx: RunContext[AgentDeps]) -> str:
    """Search LinkedIn via Monid /free/linkedin/search."""
    rows = await ctx.deps.toolkit.monid_linkedin_search(ctx.deps.company_name)
    return json.dumps(rows[:10], ensure_ascii=False)[:3000]


@_founders_agent.tool
async def search_web_people(ctx: RunContext[AgentDeps], query: str) -> str:
    """Search the web for founder/CEO LinkedIn, GitHub, portfolio, or current CEO verification."""
    hits = await ctx.deps.toolkit.web_search_waterfall(query, num=5)
    return json.dumps(hits, ensure_ascii=False)[:2500]


def _normalize_role_type(title: str) -> str:
    t = (title or "").lower()
    is_f = bool(re.search(r"\b(co-?founder|founder)\b", t))
    is_c = bool(re.search(r"\b(ceo|chief executive)\b", t))
    if is_f and is_c:
        return "founder_and_ceo"
    if is_c:
        return "current_ceo"
    if is_f:
        return "founder"
    return "executive"


def _extract_personal_extras_from_bio(bio: str, existing_socials: dict[str, str]) -> dict[str, str]:
    smap = dict(existing_socials)
    for em in EMAIL_RE.findall(bio or ""):
        smap.setdefault("email", em.lower())
    for u in re.findall(r"https?://[^\s)\]>\"']+", bio or ""):
        c = classify_social_url(u, allow_personal=True)
        if c:
            smap.setdefault(c[0], c[1])
        else:
            smap.setdefault("portfolio", u.rstrip(".,;"))
    return _clean_social_dict(smap, allow_personal=True)


def _deterministic_founders_fallback(seed_people: list[dict[str, Any]]) -> FoundersOutput:
    merged: dict[str, FounderRecord] = {}
    for p in seed_people:
        name = (p.get("full_name") or "").strip()
        if not name or len(name.split()) < 2:
            continue
        title = (p.get("title") or "Founder").strip()
        if not ROLE_WORDS_RE.search(title):
            continue
        k = name.lower()
        src = p.get("source") or "seed"
        bio = (p.get("bio") or "")[:600]
        raw_smap = dict(p.get("social_links") or {})
        if p.get("linkedin_url"):
            raw_smap.setdefault("linkedin", p["linkedin_url"])
        if p.get("twitter_url"):
            raw_smap.setdefault("x", p["twitter_url"])
        smap = _extract_personal_extras_from_bio(bio, raw_smap)
        is_rep = bool(re.search(r"\b(previously founded|2x founder|3x founder|prev\.?\s*founder|co-?founded)\b", bio, re.I))
        if k not in merged:
            merged[k] = FounderRecord(
                full_name=name,
                role_type=_normalize_role_type(title),  # type: ignore[arg-type]
                title=title,
                is_current=True,
                headline=p.get("headline") or "",
                location=p.get("location") or "",
                bio=bio,
                avatar_url=p.get("avatar_url") or "",
                social_links=smap,
                past_companies=list(p.get("past_companies") or [])[:8],
                education=list(p.get("education") or [])[:5],
                is_repeat_founder=is_rep,
                sources_used=[src],
                evidence_url=p.get("evidence_url") or "",
                confidence=0.98 if src == "yc_data_page" else 0.92,
            )
        else:
            rec = merged[k]
            rec.social_links = _clean_social_dict({**rec.social_links, **smap}, allow_personal=True)
            if not rec.avatar_url and p.get("avatar_url"):
                rec.avatar_url = p["avatar_url"]
            if not rec.headline and p.get("headline"):
                rec.headline = p["headline"]
            if not rec.location and p.get("location"):
                rec.location = p["location"]
            if not rec.bio and bio:
                rec.bio = bio
            if p.get("past_companies"):
                rec.past_companies = list(dict.fromkeys(rec.past_companies + list(p["past_companies"])))[:8]
            if p.get("education"):
                rec.education = list(dict.fromkeys(rec.education + list(p["education"])))[:5]
            if is_rep:
                rec.is_repeat_founder = True
            if src not in rec.sources_used:
                rec.sources_used.append(src)
    return FoundersOutput(founders=list(merged.values()), notes="deterministic_merge")


async def run_founders_ceo_agent(
    toolkit: FreeToolkit,
    domain: str,
    company_name: str,
    seed_people: list[dict[str, Any]],
    settings: Settings | None = None,
) -> FoundersOutput:
    # Step A: Automatically hydrate avatar_url/headline/experience/education for known LinkedIn URLs
    profile_sources = await toolkit.enrich_founder_linkedin_profiles(seed_people, domain)
    for p in seed_people:
        if profile_sources and p.get("avatar_url"):
            p["source"] = f"{p.get('source', 'seed')}+{profile_sources[0]}"

    fb_model, _ = build_fallback_model(settings or get_settings())
    if fb_model is None:
        return _deterministic_founders_fallback(seed_people)

    deps = AgentDeps(toolkit=toolkit, domain=domain, company_name=company_name)
    has_li = sum(1 for p in seed_people if p.get("linkedin_url") or (p.get("social_links") or {}).get("linkedin"))
    has_av = sum(1 for p in seed_people if p.get("avatar_url"))
    has_ceo = any("ceo" in (p.get("title") or "").lower() for p in seed_people)
    prompt = (
        f"Target Startup: {company_name} ({domain})\n"
        f"Seed leadership records ({len(seed_people)} found, {has_li} with LinkedIn, {has_av} with avatar, ceo_found={has_ceo}):\n"
        f"{json.dumps(seed_people, ensure_ascii=False)[:4500]}\n\n"
        "Normalize into FoundersOutput. Extract personal portfolio/github/email from bios, "
        "verify repeat-founder status, and call your tools to fill any missing LinkedIn/CEO/bio/social gaps."
    )
    try:
        res = await _founders_agent.run(
            prompt,
            model=fb_model,
            deps=deps,
            usage_limits=UsageLimits(request_limit=5, tool_calls_limit=4),
        )
        if res.output.founders:
            for f in res.output.founders:
                f.social_links = _extract_personal_extras_from_bio(f.bio, f.social_links)
            return res.output
        return _deterministic_founders_fallback(seed_people)
    except Exception as exc:
        print(f"    [llm-warn] Sub-Agent 3 ({domain}) failed -> deterministic fallback: {type(exc).__name__}: {str(exc)[:180]}")
        return _deterministic_founders_fallback(seed_people)

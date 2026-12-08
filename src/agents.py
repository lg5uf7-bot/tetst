"""3 Specialist Pydantic AI Sub-Agents with Engineering Prompts + Dynamic FallbackModel."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from pydantic_ai import Agent, RunContext, ToolOutput, UsageLimits

from .ats_engine import _jobs_match_domain, fetch_board_jobs_safe, infer_country_from_location
from .config import Settings, build_fallback_model, get_settings
from .free_tools import ROLE_WORDS_RE, FreeToolkit
from .models import ATSCareersDecision, FounderRecord, FoundersOutput, StartupClassification


@dataclass
class AgentDeps:
    toolkit: FreeToolkit
    domain: str
    company_name: str


# ---------------------------------------------------------------------------
# Sub-Agent 1: Startup Data, Enrichment & Classification
# ---------------------------------------------------------------------------
STARTUP_SYSTEM_PROMPT = """
# ROLE
You are a Senior Startup Intelligence Analyst and Taxonomy Engineer.

# OBJECTIVE
Produce a complete, verified, high-precision profile of the target startup using the provided seed data AND your external read-only tools.

# MANDATORY TOOL EXECUTION RULES
1. Inspect the seed data first. Identify which critical fields are missing or ambiguous:
   - `primary_category`, `ai_tier`, `business_model`, `target_customer`, `what_sets_it_apart`
   - `hq_location`, `country` (2-letter ISO code e.g. US, GB, DE)
   - `funding_stage`, `tech_stack_inferred`, `linkedin_url`, `twitter_url`, `social_links`
2. If homepage markdown is thin/empty OR `funding_stage` / `country` / `linkedin_url` / `what_sets_it_apart` is missing:
   - Call `fetch_page_markdown` on `https://{domain}/about` or `https://{domain}/pricing` (or homepage if needed).
   - Call `get_context_company` (returns Context.dev firmographics, funding stage, HQ, industries if key is configured).
   - Call `search_web_company` with a targeted query like `"{company_name}" "{domain}" funding OR headquarters OR linkedin` if details are still missing.
   - Call `get_github_org_info` if GitHub org was not yet enriched.
3. Do NOT guess values from memory when a tool can verify them. If a field remains unknown after tool calls, leave it `""` or `[]`.

# CLASSIFICATION RUBRICS
- Keep ALL categories honestly — NEVER force non-DevTools/non-AI companies into `DevTools_Data` or `EnterpriseSaaS`:
  - Real estate / construction / logistics / freight -> `PropTech_Logistics`
  - E-commerce / storefronts / shopping / DTC -> `Ecommerce_Retail`
  - 3D spatial / robotics / drones / chips / electronics manufacturing -> `Robotics_Hardware` or `Aerospace_Hardware`
  - Cloud HPC / developer APIs / databases / analytics / ETL -> `DevTools_Data`
  - Payments / banking / treasury / insurance -> `Fintech`
  - Clinical / patient / biotech / pharma -> `Healthcare_Bio`
- `ai_tier`:
  - `ai_native`: AI/ML/LLM/agents ARE the core product.
  - `ai_enabled`: Core product is another workflow (HR, fintech, CRM, etc.) with AI features added.
  - `non_ai`: Traditional software, hardware, marketplace, or service without AI focus.

# OUTPUT CONTRACT
Return strict JSON matching `StartupClassification`. Write `what_sets_it_apart` as 1-2 concrete, factual sentences grounded in retrieved evidence (no hype/buzzwords).
""".strip()

_startup_agent = Agent(
    deps_type=AgentDeps,
    output_type=ToolOutput(StartupClassification, max_retries=2),
    retries=2,
    system_prompt=STARTUP_SYSTEM_PROMPT,
)


@_startup_agent.tool
async def fetch_page_markdown(ctx: RunContext[AgentDeps], url: str) -> str:
    """Fetch a company webpage (/about, /pricing, /docs, homepage) as clean markdown."""
    res = await ctx.deps.toolkit.fetch_markdown_waterfall(url)
    return json.dumps(
        {
            "url": res.get("url", url),
            "title": res.get("title", ""),
            "social_links": res.get("social_links", []),
            "markdown": (res.get("markdown") or res.get("meta_description") or "")[:3800],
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
    """Fetch GitHub org stars and programming languages for a startup."""
    data = await ctx.deps.toolkit.fetch_github_org(org_name, ctx.deps.domain)
    return json.dumps(data, ensure_ascii=False)[:1500] if data else "{}"


@_startup_agent.tool
async def search_web_company(ctx: RunContext[AgentDeps], query: str) -> str:
    """Search the live web (TinySearch -> Tavily -> Serper) for funding, HQ, or company LinkedIn/X."""
    hits = await ctx.deps.toolkit.web_search_waterfall(query, num=5)
    return json.dumps(hits, ensure_ascii=False)[:2500]


def _extract_socials_from_list(links: list[str]) -> tuple[str, str]:
    li = next((u for u in links if "linkedin.com/company/" in u.lower()), "")
    tw = next((u for u in links if "x.com/" in u.lower() or "twitter.com/" in u.lower()), "")
    return li, tw


def _deterministic_startup_fallback(seed: dict[str, Any], home_data: dict[str, Any], gh_data: dict[str, Any]) -> StartupClassification:
    txt = f"{seed.get('one_liner', '')} {' '.join(seed.get('tags') or [])} {home_data.get('meta_description', '')}".lower()
    cat = "EnterpriseSaaS"
    if re.search(r"\b(aerospace|supersonic|airliner|aircraft|aviation)\b", txt):
        cat = "Aerospace_Hardware"
    elif re.search(r"\b(robotics|drone|semiconductor|3d models?|electronics manufacturing|hardware)\b", txt):
        cat = "Robotics_Hardware"
    elif re.search(r"\b(real estate|office space|construction|freight|trucking|logistics|vacation rental|property)\b", txt):
        cat = "PropTech_Logistics"
    elif re.search(r"\b(e-commerce|ecommerce|shop|boutiques|retail|marketplace|merchant|checkout)\b", txt):
        cat = "Ecommerce_Retail"
    elif re.search(r"\b(fintech|payments|banking|crypto|cards|treasury|direct debit|lending)\b", txt):
        cat = "Fintech"
    elif re.search(r"\b(cybersecurity|compliance automation|soc 2|trust management|vulnerability|zero trust|pentest)\b", txt):
        cat = "Cybersecurity"
    elif re.search(r"\b(biotech|healthcare|clinical|patient|medical|therapeutics|hipaa)\b", txt):
        cat = "Healthcare_Bio"
    elif re.search(r"\b(developer|open source|postgres|database|api|sdk|analytics|etl|elt|devops|observability|high performance computing|cloud)\b", txt):
        cat = "DevTools_Data"
    elif re.search(r"\b(artificial intelligence|llm|machine learning|generative ai|ai agent)\b", txt):
        cat = "AI_ML"
    elif re.search(r"\b(hr|payroll|recruiting|background check|benefits|workforce|w2 contractors)\b", txt):
        cat = "HR_Workforce"

    ai_tier = "ai_native" if re.search(r"\b(llm|foundation model|generative ai|ai agent|machine learning|training data|rlhf)\b", txt) else (
        "ai_enabled" if re.search(r"\b(ai|copilot)\b", txt) else "non_ai"
    )
    socials = list(home_data.get("social_links") or [])
    li, tw = _extract_socials_from_list(socials)
    hq = str(seed.get("hq_location") or "")
    return StartupClassification(
        primary_category=cat,  # type: ignore[arg-type]
        sub_categories=list(seed.get("tags") or [])[:3],
        smart_tags=[str(t).lower().replace(" ", "-") for t in (seed.get("tags") or [])[:6]],
        ai_tier=ai_tier,  # type: ignore[arg-type]
        business_model="Developer_Platform" if cat == "DevTools_Data" else "B2B_SaaS",
        target_customer="Developers & Enterprises" if cat in ("DevTools_Data", "AI_ML") else "Businesses",
        what_sets_it_apart=(seed.get("one_liner") or home_data.get("meta_description") or "")[:240],
        hq_location=hq,
        country=infer_country_from_location(hq),
        funding_stage=str(seed.get("stage") or ""),
        linkedin_url=li,
        twitter_url=tw,
        social_links=socials[:8],
        tech_stack_inferred=list(gh_data.get("languages") or [])[:8],
    )


async def run_startup_classifier_agent(
    toolkit: FreeToolkit,
    seed: dict[str, Any],
    home_data: dict[str, Any],
    gh_data: dict[str, Any],
    settings: Settings | None = None,
) -> StartupClassification:
    fb_model, _ = build_fallback_model(settings or get_settings())
    if fb_model is None:
        return _deterministic_startup_fallback(seed, home_data, gh_data)

    deps = AgentDeps(toolkit=toolkit, domain=seed["domain"], company_name=seed["name"])
    prompt = (
        f"Target Startup: {seed['name']} ({seed['domain']})\n"
        f"YC Batch: {seed.get('yc_batch', '')} | YC Tags: {seed.get('tags', [])}\n"
        f"YC One-liner: {seed.get('one_liner', '')}\n"
        f"YC Description: {seed.get('description', '')[:1200]}\n"
        f"YC HQ: {seed.get('hq_location', '')} | Stage: {seed.get('stage', '')}\n"
        f"Homepage OK: {home_data.get('ok')} | Title: {home_data.get('title', '')}\n"
        f"Homepage Socials Found: {home_data.get('social_links', [])}\n"
        f"Homepage Markdown Excerpt:\n{home_data.get('markdown', '')[:2500]}\n"
        f"GitHub Data: {json.dumps(gh_data)}\n\n"
        "Verify missing fields using your tools (e.g. /about, Context.dev, or web search) and return StartupClassification."
    )
    try:
        res = await _startup_agent.run(
            prompt,
            model=fb_model,
            deps=deps,
            usage_limits=UsageLimits(request_limit=5, tool_calls_limit=4),
        )
        out = res.output
        socials = list(dict.fromkeys(list(out.social_links or []) + list(home_data.get("social_links") or [])))
        li, tw = _extract_socials_from_list(socials)
        if not out.linkedin_url and li:
            out.linkedin_url = li
        if not out.twitter_url and tw:
            out.twitter_url = tw
        out.social_links = socials[:8]
        if not out.country:
            out.country = infer_country_from_location(out.hq_location or str(seed.get("hq_location") or ""))
        return out
    except Exception as exc:
        print(f"    [llm-warn] Sub-Agent 1 ({seed['domain']}) failed -> deterministic fallback: {type(exc).__name__}: {str(exc)[:180]}")
        return _deterministic_startup_fallback(seed, home_data, gh_data)


# ---------------------------------------------------------------------------
# Sub-Agent 2: ATS & Custom Careers Fallback Sub-Agent
# ---------------------------------------------------------------------------
ATS_SYSTEM_PROMPT = """
# ROLE
You are a Senior ATS & Careers Infrastructure Investigator.

# OBJECTIVE
Deterministic URL/slug checks could not verify a public ATS board for this startup. Determine with proof whether the startup:
1. Hosts jobs on a supported public ATS (`greenhouse`, `lever`, `ashby`, `rippling`, `workable`, `smartrecruiters`, `bamboohr`, `gem`, `pinpoint`, `recruitee`, `teamtailor`), OR
2. Posts native job listings directly on its own website (`careers_type='custom_website'`), OR
3. Has no active hiring / careers page (`careers_type='none'`).

# MANDATORY EXECUTION & ANTI-COLLISION RULES
1. Call `search_web_ats` with queries like `"{company_name}" careers OR jobs` or `site:boards.greenhouse.io OR site:jobs.ashbyhq.com OR site:jobs.lever.co "{company_name}"`.
2. If you discover a candidate careers URL on the company's domain, call `fetch_page_markdown_ats` to inspect it for ATS embeds or native job listings.
3. CRITICAL: Before returning ANY `ats_provider` + `ats_board_slug` with `confidence_score >= 90`, you MUST call `probe_ats_board(ats_provider, slug)` and confirm `found=True` AND `domain_verified=True`.
   - NEVER claim a board as verified if `domain_verified=False` (to prevent false collisions like Deschutes Brewery for Chute).
4. If no ATS is verified but the company's own `/careers` or `/jobs` page lists native open positions, set `careers_type='custom_website'`, `careers_url=<exact url>`, and summarize the roles seen in `custom_careers_evidence`.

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
Return ALL co-founders AND the current CEO of the target startup in clean, normalized JSON (`FoundersOutput`), enriched with verified LinkedIn URLs, X/Twitter URLs, bios, and provenance.

# MANDATORY TOOL EXECUTION RULES
1. Audit the seed leadership records first:
   - Are there `0` founders?
   - Is no one identified as `current_ceo` or `founder_and_ceo`?
   - Are `linkedin_url`, `twitter_url`, or `bio` missing for key founders/CEO?
2. Whenever ANY of those gaps exist, you MUST actively call your tools before returning:
   - Call `search_linkedin_veezee` (free daily LinkedIn search) and/or `search_linkedin_monid` to find missing LinkedIn profiles or current CEO changes.
   - Call `search_people_context_dev` to check Context.dev people records by domain.
   - Call `fetch_team_page_markdown` on `/about` or `/team` if not already fetched.
   - Call `search_web_people` with `"{company_name}" founder OR CEO linkedin` if LinkedIn/CEO is still unverified.
3. Preserve all legitimate founders from `yc_data_page` or `wikipedia_infobox`.

# STRICT DATA QUALITY & ANTI-NOISE RULES
- NEVER include regular non-executive employees (e.g., Software Engineer, Designer, Support) unless they are a Co-Founder or C-level executive.
- NEVER include section headings (e.g., "Our Leadership", "Executive Team") or customer testimonial quotes.
- NEVER include founders of OTHER companies.
- Normalize `role_type` strictly:
  - `founder_and_ceo`: Founder who is also current CEO.
  - `current_ceo`: Current CEO who is not a founder (e.g., hired later).
  - `founder`: Co-founder who holds another role (CTO, COO, etc.) or left.
  - `executive`: Only use for verified President / C-suite if founder/CEO context needs it.

# OUTPUT CONTRACT
Return strict JSON matching `FoundersOutput`. Populate `sources_used` and `evidence_url` accurately for every record.
""".strip()

_founders_agent = Agent(
    deps_type=AgentDeps,
    output_type=ToolOutput(FoundersOutput, max_retries=2),
    retries=2,
    system_prompt=FOUNDERS_SYSTEM_PROMPT,
)


@_founders_agent.tool
async def fetch_team_page_markdown(ctx: RunContext[AgentDeps], path_or_url: str) -> str:
    """Fetch /about or /team page markdown and DOM team cards."""
    url = path_or_url if path_or_url.startswith("http") else f"https://{ctx.deps.domain}/{path_or_url.lstrip('/')}"
    res = await ctx.deps.toolkit.fetch_site_local(url)
    if not res.get("ok"):
        res = await ctx.deps.toolkit.fetch_markdown_waterfall(url)
    return json.dumps(
        {
            "url": res.get("url", url),
            "dom_people": res.get("dom_people", []),
            "jsonld_people": res.get("jsonld_people", []),
            "markdown": (res.get("markdown") or "")[:3000],
        },
        ensure_ascii=False,
    )


@_founders_agent.tool
async def search_people_context_dev(ctx: RunContext[AgentDeps]) -> str:
    """Search company people & founders via Context.dev (if CONTEXT_DEV_API_KEY set)."""
    rows = await ctx.deps.toolkit.context_people_search(ctx.deps.domain)
    return json.dumps(rows[:10], ensure_ascii=False)[:3000]


@_founders_agent.tool
async def search_linkedin_veezee(ctx: RunContext[AgentDeps]) -> str:
    """Search LinkedIn founders & CEO via Veezee (200 free daily credits/IP, auto-minted)."""
    rows = await ctx.deps.toolkit.veezee_search_leadership(ctx.deps.company_name)
    return json.dumps(rows[:10], ensure_ascii=False)[:3000]


@_founders_agent.tool
async def search_linkedin_monid(ctx: RunContext[AgentDeps]) -> str:
    """Search LinkedIn via Monid /free/linkedin/search (if MONID_API_KEY set)."""
    rows = await ctx.deps.toolkit.monid_linkedin_search(ctx.deps.company_name)
    return json.dumps(rows[:10], ensure_ascii=False)[:3000]


@_founders_agent.tool
async def search_web_people(ctx: RunContext[AgentDeps], query: str) -> str:
    """Search the web (TinySearch -> Tavily -> Serper) to verify current CEO or founder LinkedIn."""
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
        if k not in merged:
            merged[k] = FounderRecord(
                full_name=name,
                role_type=_normalize_role_type(title),  # type: ignore[arg-type]
                title=title,
                is_current=True,
                linkedin_url=p.get("linkedin_url") or "",
                twitter_url=p.get("twitter_url") or "",
                bio=(p.get("bio") or "")[:500],
                sources_used=[src],
                evidence_url=p.get("evidence_url") or "",
                confidence=0.98 if src == "yc_data_page" else 0.92,
            )
        else:
            rec = merged[k]
            if not rec.linkedin_url and p.get("linkedin_url"):
                rec.linkedin_url = p["linkedin_url"]
            if not rec.twitter_url and p.get("twitter_url"):
                rec.twitter_url = p["twitter_url"]
            if not rec.bio and p.get("bio"):
                rec.bio = p["bio"][:500]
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
    fb_model, _ = build_fallback_model(settings or get_settings())
    if fb_model is None:
        return _deterministic_founders_fallback(seed_people)

    deps = AgentDeps(toolkit=toolkit, domain=domain, company_name=company_name)
    has_li = sum(1 for p in seed_people if p.get("linkedin_url"))
    has_ceo = any("ceo" in (p.get("title") or "").lower() for p in seed_people)
    prompt = (
        f"Target Startup: {company_name} ({domain})\n"
        f"Seed leadership records ({len(seed_people)} found, {has_li} with LinkedIn, ceo_found={has_ceo}):\n"
        f"{json.dumps(seed_people, ensure_ascii=False)[:4000]}\n\n"
        "Inspect gaps above. Use your tools to verify missing founders, current CEO, LinkedIn/X URLs, or bios, "
        "and return clean normalized FoundersOutput."
    )
    try:
        res = await _founders_agent.run(
            prompt,
            model=fb_model,
            deps=deps,
            usage_limits=UsageLimits(request_limit=5, tool_calls_limit=4),
        )
        if res.output.founders:
            return res.output
        return _deterministic_founders_fallback(seed_people)
    except Exception as exc:
        print(f"    [llm-warn] Sub-Agent 3 ({domain}) failed -> deterministic fallback: {type(exc).__name__}: {str(exc)[:180]}")
        return _deterministic_founders_fallback(seed_people)

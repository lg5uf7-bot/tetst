"""3 Specialist Pydantic AI Sub-Agents (Google AI Studio + OpenRouter + Deterministic Fallback)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from pydantic_ai import Agent, RunContext, UsageLimits

from .ats_engine import _jobs_match_domain, fetch_board_jobs_safe
from .config import Settings, build_llm_models, get_settings
from .free_tools import FreeToolkit
from .models import ATSCareersDecision, FounderRecord, FoundersOutput, StartupClassification


@dataclass
class AgentDeps:
    toolkit: FreeToolkit
    domain: str
    company_name: str


# ---------------------------------------------------------------------------
# Sub-Agent 1: Startup Data & Classification
# ---------------------------------------------------------------------------
_startup_agent = Agent(
    deps_type=AgentDeps,
    output_type=StartupClassification,
    retries=1,
    system_prompt=(
        "You are a precision startup intelligence classifier. "
        "Given seed facts about a startup, use your tools ONLY if key details (category, differentiator, "
        "business model, HQ, funding stage, or tech stack) are still missing. "
        "Keep ALL startup categories (do not force DevTools or AI if the company is Fintech, Healthcare, Hardware, etc.). "
        "Set ai_tier='ai_native' ONLY if AI/ML is the core product; 'ai_enabled' if it adds AI features; 'non_ai' otherwise. "
        "Return strict JSON matching the output schema."
    ),
)


@_startup_agent.tool
async def fetch_page_markdown(ctx: RunContext[AgentDeps], url: str) -> str:
    """Fetch a company webpage (homepage, /about, /pricing, /docs) as clean markdown."""
    res = await ctx.deps.toolkit.fetch_markdown_waterfall(url)
    return (res.get("markdown") or res.get("meta_description") or "")[:4500]


@_startup_agent.tool
async def get_context_company(ctx: RunContext[AgentDeps]) -> str:
    """Look up company firmographics, industries, headcount, and funding via Context.dev (if key configured)."""
    data = await ctx.deps.toolkit.context_company_search(ctx.deps.domain)
    return json.dumps(data, ensure_ascii=False)[:3000] if data else "{}"


@_startup_agent.tool
async def get_github_org_info(ctx: RunContext[AgentDeps], org_name: str) -> str:
    """Fetch GitHub org stars and programming languages for a startup."""
    data = await ctx.deps.toolkit.fetch_github_org(org_name, ctx.deps.domain)
    return json.dumps(data, ensure_ascii=False)[:1500] if data else "{}"


def _deterministic_startup_fallback(seed: dict[str, Any], home_data: dict[str, Any], gh_data: dict[str, Any]) -> StartupClassification:
    txt = f"{seed.get('one_liner', '')} {' '.join(seed.get('tags') or [])} {home_data.get('meta_description', '')}".lower()
    cat = "EnterpriseSaaS"
    if re.search(r"\b(aerospace|supersonic|airliner|aircraft|aviation|robotics|drone|semiconductor)\b", txt):
        cat = "Aerospace_Hardware" if re.search(r"\b(supersonic|aerospace|airliner|aviation)\b", txt) else "Robotics_Hardware"
    elif re.search(r"\b(fintech|payments|banking|crypto|cards|treasury|direct debit|lending)\b", txt):
        cat = "Fintech"
    elif re.search(r"\b(cybersecurity|compliance automation|soc 2|trust management|vulnerability|zero trust|pentest)\b", txt):
        cat = "Cybersecurity"
    elif re.search(r"\b(biotech|healthcare|clinical|patient|medical|therapeutics)\b", txt):
        cat = "Healthcare_Bio"
    elif re.search(r"\b(developer|open source|postgres|database|api|sdk|analytics|etl|elt|devops|observability|email for developers)\b", txt):
        cat = "DevTools_Data"
    elif re.search(r"\b(artificial intelligence|llm|machine learning|generative ai|ai agent)\b", txt):
        cat = "AI_ML"
    elif re.search(r"\b(hr|payroll|recruiting|background check|benefits|workforce)\b", txt):
        cat = "HR_Workforce"

    ai_tier = "ai_native" if re.search(r"\b(llm|foundation model|generative ai|ai agent|machine learning|training data|rlhf)\b", txt) else (
        "ai_enabled" if re.search(r"\b(ai|copilot|smart)\b", txt) else "non_ai"
    )
    return StartupClassification(
        primary_category=cat,  # type: ignore[arg-type]
        sub_categories=list(seed.get("tags") or [])[:3],
        smart_tags=[str(t).lower().replace(" ", "-") for t in (seed.get("tags") or [])[:6]],
        ai_tier=ai_tier,  # type: ignore[arg-type]
        business_model="Developer_Platform" if cat == "DevTools_Data" else "B2B_SaaS",
        target_customer="Developers & Enterprises" if cat in ("DevTools_Data", "AI_ML") else "Businesses",
        what_sets_it_apart=(seed.get("one_liner") or home_data.get("meta_description") or "")[:240],
        hq_location=str(seed.get("hq_location") or ""),
        country=str(seed.get("country") or ""),
        funding_stage=str(seed.get("stage") or ""),
        tech_stack_inferred=list(gh_data.get("languages") or [])[:8],
    )


async def run_startup_classifier_agent(
    toolkit: FreeToolkit,
    seed: dict[str, Any],
    home_data: dict[str, Any],
    gh_data: dict[str, Any],
    settings: Settings | None = None,
) -> StartupClassification:
    models = build_llm_models(settings or get_settings())
    if not models:
        return _deterministic_startup_fallback(seed, home_data, gh_data)

    deps = AgentDeps(toolkit=toolkit, domain=seed["domain"], company_name=seed["name"])
    prompt = (
        f"Startup: {seed['name']} ({seed['domain']})\n"
        f"YC Batch: {seed.get('yc_batch', '')}\n"
        f"YC Tags: {seed.get('tags', [])}\n"
        f"One-liner: {seed.get('one_liner', '')}\n"
        f"Description: {seed.get('description', '')[:1200]}\n"
        f"Homepage Title/Meta: {home_data.get('title', '')} | {home_data.get('meta_description', '')}\n"
        f"Homepage Excerpt:\n{home_data.get('markdown', '')[:2500]}\n"
        f"GitHub Data: {json.dumps(gh_data)}\n"
        "Classify this startup accurately into strict JSON."
    )
    for model in models:
        try:
            res = await _startup_agent.run(
                prompt,
                model=model,
                deps=deps,
                usage_limits=UsageLimits(request_limit=4, tool_calls_limit=3),
            )
            return res.output
        except Exception:
            continue
    return _deterministic_startup_fallback(seed, home_data, gh_data)


# ---------------------------------------------------------------------------
# Sub-Agent 2: ATS & Custom Careers Fallback Sub-Agent
# ---------------------------------------------------------------------------
_ats_agent = Agent(
    deps_type=AgentDeps,
    output_type=ATSCareersDecision,
    retries=1,
    system_prompt=(
        "You are an ATS & Careers Page Investigator. Deterministic probing did not verify an ATS board yet. "
        "Use search_web and fetch_page_markdown_ats to check: "
        "(1) Does this company host jobs on Greenhouse, Lever, Ashby, Rippling, Workable, SmartRecruiters, BambooHR, or Gem? "
        "(2) If NOT, does the company post native job openings directly on its own website (/careers or /jobs)? "
        "If native website jobs exist, set careers_type='custom_website', careers_url=<url>, and summarize the evidence. "
        "Never guess an ATS slug without verifying it with probe_ats_board. Return strict JSON."
    ),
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
    """Verify if an ATS board exists and confirm whether its jobs mention the startup's domain."""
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
    """Only runs when deterministic ATS check didn't verify a board (>=90)."""
    models = build_llm_models(settings or get_settings())
    if not models:
        return det_result

    deps = AgentDeps(toolkit=toolkit, domain=domain, company_name=company_name)
    prompt = (
        f"Company: {company_name} (domain: {domain})\n"
        f"Deterministic status so far: {det_result.get('status')} | careers_url={det_result.get('careers_url')}\n"
        f"Ambiguous candidate: {json.dumps(det_result.get('review_candidate'))}\n"
        "Find either a verified ATS board OR confirm if they post native jobs on their own website (careers_type='custom_website')."
    )
    for model in models:
        try:
            res = await _ats_agent.run(
                prompt,
                model=model,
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
        except Exception:
            continue
    return det_result


# ---------------------------------------------------------------------------
# Sub-Agent 3: Founders & Current CEO Sub-Agent
# ---------------------------------------------------------------------------
_founders_agent = Agent(
    deps_type=AgentDeps,
    output_type=FoundersOutput,
    retries=1,
    system_prompt=(
        "You are a Founders & Current CEO Intelligence Agent. "
        "Your job is to return ALL co-founders AND the current CEO of the target startup in clean normalized JSON. "
        "Rules: "
        "1) Preserve every founder from YC data or official team/Wikipedia records. "
        "2) Determine role_type accurately: 'founder_and_ceo' if a founder is also current CEO; 'current_ceo' if an external CEO was hired; 'founder' for other co-founders. "
        "3) Reject testimonial quotes or people from OTHER companies (e.g. 'Founder of OtherCo'). "
        "4) Only call extra search tools (Veezee/Monid/Context.dev/Web) if founders are missing, LinkedIn URLs are missing, or current CEO is unclear. "
        "Return strict JSON matching FoundersOutput."
    ),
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
    """Search company people & founders via Context.dev (1,000 credits/mo free if key set)."""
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
        k = name.lower()
        title = (p.get("title") or "Founder").strip()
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
    models = build_llm_models(settings or get_settings())
    if not models:
        return _deterministic_founders_fallback(seed_people)

    deps = AgentDeps(toolkit=toolkit, domain=domain, company_name=company_name)
    has_li = sum(1 for p in seed_people if p.get("linkedin_url"))
    has_ceo = any("ceo" in (p.get("title") or "").lower() for p in seed_people)
    prompt = (
        f"Target Startup: {company_name} ({domain})\n"
        f"Already collected seed leadership records ({len(seed_people)} found, {has_li} with LinkedIn, ceo_found={has_ceo}):\n"
        f"{json.dumps(seed_people, ensure_ascii=False)[:4000]}\n\n"
        "Normalize these into FoundersOutput. If founders are missing, LinkedIn URLs are missing, "
        "or current CEO is unknown, call your tools (start with team page / Veezee / Monid / Context.dev)."
    )
    for model in models:
        try:
            res = await _founders_agent.run(
                prompt,
                model=model,
                deps=deps,
                usage_limits=UsageLimits(request_limit=5, tool_calls_limit=4),
            )
            if res.output.founders:
                return res.output
        except Exception:
            continue
    return _deterministic_founders_fallback(seed_people)

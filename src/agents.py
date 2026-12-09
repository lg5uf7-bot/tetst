"""3 Specialist LiteLLM Router Sub-Agents (v3.3: Direct LiteLLM + Tool Calling + Visible Error Telemetry)."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ValidationError

from .ats_engine import _jobs_match_domain, fetch_board_jobs_safe, infer_country_from_location
from .config import Settings, build_litellm_router, get_settings
from .free_tools import (
    EMAIL_RE,
    ROLE_WORDS_RE,
    FreeToolkit,
    classify_social_url,
    clean_person_name,
    clean_plain_text,
)
from .models import ATSCareersDecision, FounderRecord, FoundersOutput, StartupClassification

T = TypeVar("T", bound=BaseModel)


class LLMExecutionError(RuntimeError):
    """Raised when LiteLLM Router fails across all configured models — no silent regex fallback."""


def _extract_json_block(text: str) -> str:
    raw = re.sub(r"<think>[\s\S]*?</think>", "", (text or ""), flags=re.I).strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.I)
    if m:
        raw = m.group(1).strip()
    if raw.startswith("{") and raw.endswith("}"):
        return raw
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        return raw[start : end + 1]
    return raw


async def _run_litellm_agent(
    *,
    system_prompt: str,
    user_prompt: str,
    output_model: type[T],
    tool_schemas: list[dict[str, Any]],
    tool_handlers: dict[str, Callable[..., Any]],
    toolkit: FreeToolkit,
    tag: str,
    settings: Settings | None = None,
    max_turns: int = 6,
) -> tuple[T | None, str]:
    """Run bounded tool-calling agent via LiteLLM Router and return (parsed_model, model_used_or_error)."""
    router, labels = build_litellm_router(settings or get_settings())
    if router is None:
        return None, "no_llm_keys"

    primary_group = "free-pool" if any(m["model_name"] == "free-pool" for m in router.model_list) else router.model_list[0]["model_name"]
    schema_str = json.dumps(output_model.model_json_schema(), ensure_ascii=False)
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                f"{system_prompt}\n\n"
                "FINAL OUTPUT REQUIREMENT:\n"
                "After finishing any needed tool calls, respond ONLY with valid raw JSON (no markdown commentary) "
                f"matching this JSON Schema:\n{schema_str}"
            ),
        },
        {"role": "user", "content": user_prompt},
    ]

    model_used = "litellm"
    try:
        for turn in range(max_turns):
            is_last_turn = turn >= max_turns - 1
            kwargs: dict[str, Any] = {
                "model": primary_group,
                "messages": messages,
                "temperature": 0.1,
            }
            if tool_schemas and not is_last_turn:
                kwargs["tools"] = tool_schemas
                kwargs["tool_choice"] = "auto"

            resp = None
            for rl_attempt in range(3):
                try:
                    resp = await asyncio.wait_for(router.acompletion(**kwargs), timeout=50.0)
                    break
                except Exception as rl_exc:
                    msg_low = str(rl_exc).lower()
                    is_rl = any(k in msg_low for k in ("ratelimit", "rate limit", "cooldown", "429", "quota", "timeout"))
                    if is_rl and rl_attempt < 2:
                        await asyncio.sleep(22.0)
                        continue
                    raise
            model_used = str(getattr(resp, "model", "") or model_used)
            choice = resp.choices[0]
            msg = choice.message
            tool_calls = getattr(msg, "tool_calls", None) or []

            if tool_calls and not is_last_turn:
                messages.append(
                    {
                        "role": "assistant",
                        "content": getattr(msg, "content", None) or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"},
                            }
                            for tc in tool_calls
                        ],
                    }
                )
                for tc in tool_calls:
                    fn_name = tc.function.name
                    handler = tool_handlers.get(fn_name)
                    if not handler:
                        res_str = json.dumps({"error": f"Unknown tool: {fn_name}"})
                    else:
                        try:
                            args = json.loads(tc.function.arguments or "{}")
                            res_str = await handler(**args)
                        except Exception as t_exc:
                            res_str = json.dumps({"error": str(t_exc)[:200]})
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": str(res_str)[:3800]})
                continue

            content = getattr(msg, "content", None) or ""
            if not content.strip():
                rc = getattr(msg, "reasoning_content", None) or ""
                if "{" in rc and "}" in rc:
                    content = rc
            if not content.strip():
                messages.append({"role": "user", "content": "Output ONLY the final JSON object matching the schema now."})
                continue

            try:
                parsed = output_model.model_validate_json(_extract_json_block(content))
                toolkit.telemetry.record_llm_ok(model_used)
                return parsed, model_used
            except ValidationError as ve:
                messages.append({"role": "assistant", "content": content[:2000]})
                messages.append(
                    {
                        "role": "user",
                        "content": f"Your JSON failed validation:\n{str(ve)[:600]}\nFix it and output ONLY valid JSON.",
                    }
                )

        raise RuntimeError(f"Exceeded {max_turns} turns without valid JSON")
    except Exception as exc:
        err = f"{tag}: {type(exc).__name__}: {str(exc)[:180]}"
        toolkit.telemetry.record_llm_error(err)
        print(f"    [ERROR][llm] {err}")
        return None, f"error:{type(exc).__name__}"


# ---------------------------------------------------------------------------
# Sub-Agent 1: Startup Data, SEO/AEO Enrichment & Classification
# ---------------------------------------------------------------------------
STARTUP_SYSTEM_PROMPT = """
# ROLE
You are a Senior Startup Intelligence Analyst and Taxonomy/SEO/AEO Data Architect.

# OBJECTIVE
Produce a complete, verified, structured profile of the target startup using seed facts AND your tools so the startup can be accurately discovered in AI search & SEO.

# MANDATORY TOOL EXECUTION RULES
1. Audit the seed data carefully. Whenever ANY of these are missing, vague, or empty:
   - `description_enriched` (must be 2-4 crisp plain-text sentences if YC description is empty/short)
   - `funding_stage` (replace vague "Early" or blank with real stage: Pre-Seed, Seed, Series A, etc.) and `total_raised_usd` (integer USD if publicly announced)
   - `use_cases` (3-5 concrete workflows/problems solved), `pricing_model`, `hq_location`, `country` (2-letter ISO)
   - `social_links` (`linkedin`, `x`, `github`, `youtube`, `discord`, `instagram`, `crunchbase`, `wellfound`), `contact_emails`
2. Call `search_web_company` (e.g. `"{company_name}" "{domain}" funding raised OR seed OR series OR pricing OR headquarters`) when funding, HQ, or pricing is missing!
3. Call `fetch_page_markdown` on `https://{domain}/about` or `https://{domain}/pricing` if homepage lacked pricing, use cases, or description.
4. Call `fetch_x_profile` on the company's X handle if present to extract recent announcements, funding mentions, or location.
5. CRITICAL `is_open_source` RULE:
   - Set `is_open_source=true` ONLY if the startup's CORE PRODUCT or primary platform is open-source (e.g. Firecrawl, Supabase, PostHog, n8n).
   - Set `is_open_source=false` if it is a closed/commercial SaaS/AI startup that merely hosts client SDKs, demos, or cookbooks on GitHub!
6. Anti-noise rule for `social_links`:
   - ONLY store official company profile URLs. NEVER store individual `/status/` tweets or `/admin/dashboard` URLs.

# CLASSIFICATION RUBRICS
- Keep ALL categories accurately:
  - Real estate / construction / freight / logistics -> `PropTech_Logistics`
  - E-commerce / storefronts / shopping / collectibles / retail -> `Ecommerce_Retail`
  - Robotics / drones / semiconductors / 3D hardware / workstations -> `Robotics_Hardware` or `Aerospace_Hardware`
  - Developer APIs / databases / analytics / ETL / cloud infra -> `DevTools_Data`
  - Payments / banking / treasury / insurance -> `Fintech`
  - Clinical / patient / biotech / pharma -> `Healthcare_Bio`
- `ai_tier`: `ai_native` (AI/ML/agents ARE the core product), `ai_enabled` (adds AI features to another workflow), `non_ai`.
""".strip()

STARTUP_TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "search_web_company",
            "description": "Search Google/web (TinySearch -> Tavily -> ddgs) for funding round/amount, HQ, pricing, or socials.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Focused search query"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_page_markdown",
            "description": "Fetch a company webpage (/about, /pricing, /contact) as markdown + clean socials + emails.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Full https URL"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_x_profile",
            "description": "Fetch public X/Twitter profile, bio, location, website, and recent posts for a company handle.",
            "parameters": {
                "type": "object",
                "properties": {"handle_or_url": {"type": "string", "description": "X handle or URL"}},
                "required": ["handle_or_url"],
            },
        },
    },
]


def _clean_social_dict(raw_map: dict[str, str], allow_personal: bool = False, company_domain: str = "") -> dict[str, str]:
    clean: dict[str, str] = {}
    for k, v in (raw_map or {}).items():
        if not isinstance(v, str) or not v.strip():
            continue
        norm = classify_social_url(v, allow_personal=allow_personal)
        if norm:
            clean[norm[0]] = norm[1]
        elif allow_personal and k in ("portfolio", "website") and v.startswith("http"):
            # Never store the startup's own website or yc/social URLs as personal portfolio
            vlow = v.lower()
            if company_domain and company_domain in vlow:
                continue
            if any(b in vlow for b in ("ycombinator.com", "linkedin.com", "x.com", "twitter.com", "github.com")):
                continue
            clean[k] = v.strip()
        elif k == "email" and EMAIL_RE.match(v.strip()):
            clean["email"] = v.strip().lower()
    return clean


def _deterministic_startup_fallback(seed: dict[str, Any], home_data: dict[str, Any], gh_data: dict[str, Any]) -> StartupClassification:
    txt = f"{seed.get('one_liner', '')} {' '.join(seed.get('tags') or [])} {home_data.get('meta_description', '')}".lower()
    cat = "EnterpriseSaaS"
    if re.search(r"\b(aerospace|supersonic|airliner|aircraft|aviation|orbital|spacecraft)\b", txt):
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
    elif re.search(r"\b(biotech|healthcare|clinical|patient|medical|therapeutics|hipaa|clinic|longevity)\b", txt):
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
    desc_fb = clean_plain_text(seed.get("description") or home_data.get("meta_description") or seed.get("one_liner") or "")
    is_oss = "open source" in " ".join(seed.get("tags") or []).lower() or (
        int(gh_data.get("github_stars") or 0) >= 200 and any(r.get("license") for r in (gh_data.get("top_repos") or []))
    )
    return StartupClassification(
        primary_category=cat,  # type: ignore[arg-type]
        sub_categories=list(seed.get("tags") or [])[:3],
        smart_tags=[str(t).lower().replace(" ", "-") for t in (seed.get("tags") or [])[:6]],
        use_cases=[],
        ai_tier=ai_tier,  # type: ignore[arg-type]
        business_model="Developer_Platform" if cat == "DevTools_Data" else "B2B_SaaS",
        pricing_model="free_open_source" if is_oss else "unknown",
        target_customer="Developers & Enterprises" if cat in ("DevTools_Data", "AI_ML") else "Businesses",
        description_enriched=desc_fb[:800],
        what_sets_it_apart=clean_plain_text(seed.get("one_liner") or home_data.get("meta_description") or "")[:240],
        hq_location=hq,
        country=infer_country_from_location(hq),
        funding_stage=str(seed.get("stage") or ""),
        is_open_source=is_oss,
        social_links=socials,
        contact_emails=list(home_data.get("emails") or [])[:5],
    )


async def run_startup_classifier_agent(
    toolkit: FreeToolkit,
    seed: dict[str, Any],
    home_data: dict[str, Any],
    gh_data: dict[str, Any],
    settings: Settings | None = None,
    allow_no_llm: bool = False,
) -> tuple[StartupClassification, list[str]]:
    merged_seed_socials = _clean_social_dict({**(seed.get("company_socials") or {}), **(home_data.get("social_map") or {})})

    router, _ = build_litellm_router(settings or get_settings())
    if router is None:
        if allow_no_llm:
            return _deterministic_startup_fallback(seed, home_data, gh_data), ["offline_no_llm_test"]
        raise LLMExecutionError("No GEMINI_API_KEY or OPENROUTER_API_KEY configured.")

    async def h_search(query: str) -> str:
        return json.dumps(await toolkit.web_search_waterfall(query, num=5), ensure_ascii=False)[:2600]

    async def h_fetch(url: str) -> str:
        res = await toolkit.fetch_markdown_waterfall(url)
        return json.dumps(
            {
                "url": res.get("url", url),
                "title": res.get("title", ""),
                "social_map": res.get("social_map", {}),
                "emails": res.get("emails", []),
                "markdown": (res.get("markdown") or res.get("meta_description") or "")[:3200],
            },
            ensure_ascii=False,
        )

    async def h_x(handle_or_url: str) -> str:
        return json.dumps(await toolkit.fetch_x_profile(handle_or_url), ensure_ascii=False)[:2200]

    # Pre-fetch 1 free TinySearch query + company X profile to cut LLM tool-calling roundtrips
    pre_search = await toolkit.web_search_waterfall(
        f'"{seed["name"]}" "{seed["domain"]}" funding raised OR seed OR series OR pricing OR email OR contact', num=4
    )
    pre_x = await toolkit.fetch_x_profile(merged_seed_socials["x"]) if merged_seed_socials.get("x") else {}

    all_seed_emails = list(dict.fromkeys((seed.get("site_emails") or []) + (home_data.get("emails") or [])))[:8]

    prompt = (
        f"Target Startup: {seed['name']} ({seed['domain']})\n"
        f"YC Batch: {seed.get('yc_batch', '')} | YC Tags: {seed.get('tags', [])}\n"
        f"YC One-liner: {seed.get('one_liner', '')}\n"
        f"YC Long Description: {seed.get('description', '')[:1200]}\n"
        f"YC HQ: {seed.get('hq_location', '')} | YC Stage: {seed.get('stage', '')}\n"
        f"Homepage OK: {home_data.get('ok')} | Title: {home_data.get('title', '')}\n"
        f"Clean Homepage Socials: {json.dumps(merged_seed_socials)}\n"
        f"Site Contact Emails Found: {all_seed_emails}\n"
        f"Homepage Markdown Excerpt:\n{home_data.get('markdown', '')[:2200]}\n"
        f"GitHub Org Info (verified from site/YC only; inspect top_repos for is_open_source): {json.dumps(gh_data)}\n"
        f"Pre-fetched Web Search Snippets (funding/pricing/HQ/email): {json.dumps(pre_search, ensure_ascii=False)[:1800]}\n"
        f"Pre-fetched Company X Profile: {json.dumps(pre_x, ensure_ascii=False)[:1000]}\n\n"
        "Synthesize all evidence into StartupClassification JSON. NEVER invent GitHub URLs or emails not backed by evidence."
    )

    out, model_info = await _run_litellm_agent(
        system_prompt=STARTUP_SYSTEM_PROMPT,
        user_prompt=prompt,
        output_model=StartupClassification,
        tool_schemas=STARTUP_TOOLS_SCHEMA,
        tool_handlers={"search_web_company": h_search, "fetch_page_markdown": h_fetch, "fetch_x_profile": h_x},
        toolkit=toolkit,
        tag=f"startup:{seed['domain']}",
        settings=settings,
    )

    if out is None:
        raise LLMExecutionError(f"Sub-Agent 1 failed for {seed['domain']} ({model_info})")

    out.social_links = _clean_social_dict({**merged_seed_socials, **(out.social_links or {})})
    if gh_data.get("github_url"):
        out.social_links.setdefault("github", gh_data["github_url"])
    out.contact_emails = list(dict.fromkeys(all_seed_emails + (out.contact_emails or [])))[:5]
    out.description_enriched = clean_plain_text(
        out.description_enriched or seed.get("description") or home_data.get("meta_description") or seed.get("one_liner") or ""
    )[:800]
    out.what_sets_it_apart = clean_plain_text(out.what_sets_it_apart or seed.get("one_liner") or "")[:260]
    if not out.country:
        out.country = infer_country_from_location(out.hq_location or str(seed.get("hq_location") or ""))
    return out, ["llm_startup_agent", f"llm:{model_info}"]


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

# RULES
- Call `search_web_ats` and `fetch_page_markdown_ats` to inspect careers URLs.
- Before returning `ats_provider` + `ats_board_slug` with `confidence_score >= 90`, MUST call `probe_ats_board` and verify `domain_verified=True`.
""".strip()

ATS_TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "search_web_ats",
            "description": "Search the web for company careers page or ATS board.",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_page_markdown_ats",
            "description": "Fetch a candidate careers page as markdown.",
            "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "probe_ats_board",
            "description": "Probe an ATS board and verify strict domain ownership.",
            "parameters": {
                "type": "object",
                "properties": {"ats_provider": {"type": "string"}, "slug": {"type": "string"}},
                "required": ["ats_provider", "slug"],
            },
        },
    },
]


async def run_ats_careers_agent(
    toolkit: FreeToolkit,
    domain: str,
    company_name: str,
    det_result: dict[str, Any],
    settings: Settings | None = None,
) -> dict[str, Any]:
    async def h_search(query: str) -> str:
        return json.dumps(await toolkit.web_search_waterfall(query, num=5), ensure_ascii=False)[:2500]

    async def h_fetch(url: str) -> str:
        res = await toolkit.fetch_markdown_waterfall(url)
        return (res.get("markdown") or "")[:3600]

    async def h_probe(ats_provider: str, slug: str) -> str:
        jobs = await fetch_board_jobs_safe(ats_provider.lower().strip(), slug.strip())
        if not jobs:
            return json.dumps({"found": False, "job_count": 0})
        matched = _jobs_match_domain(jobs, domain, company_name)
        return json.dumps(
            {
                "found": True,
                "job_count": len(jobs),
                "domain_verified": matched,
                "sample_titles": [j.title for j in jobs[:4]],
                "sample_url": str(jobs[0].url),
            }
        )

    prompt = (
        f"Company: {company_name} (domain: {domain})\n"
        f"Deterministic status: {det_result.get('status')} | careers_url={det_result.get('careers_url')}\n"
        f"Ambiguous candidate: {json.dumps(det_result.get('review_candidate'))}\n\n"
        "Investigate via search/fetch/probe_ats_board and return ATSCareersDecision JSON."
    )

    out, _ = await _run_litellm_agent(
        system_prompt=ATS_SYSTEM_PROMPT,
        user_prompt=prompt,
        output_model=ATSCareersDecision,
        tool_schemas=ATS_TOOLS_SCHEMA,
        tool_handlers={"search_web_ats": h_search, "fetch_page_markdown_ats": h_fetch, "probe_ats_board": h_probe},
        toolkit=toolkit,
        tag=f"ats:{domain}",
        settings=settings,
        max_turns=5,
    )
    if out is None:
        return det_result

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


# ---------------------------------------------------------------------------
# Sub-Agent 3: Founders & Current CEO Intelligence
# ---------------------------------------------------------------------------
FOUNDERS_SYSTEM_PROMPT = """
# ROLE
You are a Senior Executive & Founder Intelligence Researcher.

# OBJECTIVE
Return ALL co-founders AND the current CEO of the target startup in clean JSON (`FoundersOutput`), richly populated with:
- `headline`, `location`, `bio` (clean plain text, NO raw HTML or \\r\\n artifacts)
- `avatar_url` (prefer permanent URLs from X/GitHub returned in seed or tool results)
- Unified `social_links`: `{linkedin, x, github, portfolio, email, substack, youtube}`
- `past_companies` (previous employers/startups e.g. ["Google", "Stripe", "Circle Medical"])
- `education` (universities/degrees e.g. ["MIT", "Stanford University"])
- `is_repeat_founder` (true if they previously co-founded or were CEO/founder of another company).

# MANDATORY TOOL EXECUTION RULES
1. Inspect the seed leadership records, X profile data, and LinkedIn search snippets already provided.
2. Whenever `past_companies`, `education`, `github`, `portfolio`, `email`, or `current_ceo` is missing:
   - Call `search_web_people` (e.g. `"{full_name}" "{company_name}" github OR email OR portfolio OR linkedin`)
   - Call `fetch_github_user` if you find or infer a GitHub username to extract public `email`, `avatar_url`, and `blog` portfolio!
   - Call `fetch_team_page_markdown` on `/about` or `/team` if `/about` or `/team` hasn't been checked or email/CEO is still missing.
3. STRICT DATA QUALITY:
   - Strip clinical/degree suffixes from `full_name` (e.g. "Caitlin Swift, Nurse Practitioner" -> "Caitlin Swift") and merge duplicate entries for the same person!
   - NEVER include regular non-executive engineers/support staff or section headers ("Our Leadership").
""".strip()

FOUNDERS_TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "search_web_people",
            "description": "Search web (TinySearch -> Tavily -> ddgs) for founder LinkedIn, GitHub, email, portfolio, or CEO info.",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_github_user",
            "description": "Look up a founder's GitHub profile ONLY from an explicit github.com/username URL or handle (no name search).",
            "parameters": {"type": "object", "properties": {"handle_or_name": {"type": "string"}}, "required": ["handle_or_name"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_x_profile",
            "description": "Look up a founder's public X profile (avatar, bio, location, website, recent posts).",
            "parameters": {"type": "object", "properties": {"handle_or_url": {"type": "string"}}, "required": ["handle_or_url"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_team_page_markdown",
            "description": "Fetch /about or /team page markdown, emails, and DOM team cards.",
            "parameters": {"type": "object", "properties": {"path_or_url": {"type": "string"}}, "required": ["path_or_url"]},
        },
    },
]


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
        name = clean_person_name(p.get("full_name") or "")
        if not name or len(name.split()) < 2:
            continue
        title = (p.get("title") or "Founder").strip()
        if not ROLE_WORDS_RE.search(title):
            continue
        k = name.lower()
        src = p.get("source") or "seed"
        bio = clean_plain_text(p.get("bio") or "")[:600]
        raw_smap = dict(p.get("social_links") or {})
        if p.get("linkedin_url"):
            raw_smap.setdefault("linkedin", p["linkedin_url"])
        if p.get("twitter_url"):
            raw_smap.setdefault("x", p["twitter_url"])
        smap = _extract_personal_extras_from_bio(bio, raw_smap)
        is_rep = bool(re.search(r"\b(previously founded|2x founder|3x founder|2x yc|prev\.?\s*(?:co-?)?founder|cofounder/ceo at)\b", f"{bio} {p.get('headline', '')}", re.I))
        if k not in merged:
            merged[k] = FounderRecord(
                full_name=name,
                role_type=_normalize_role_type(title),  # type: ignore[arg-type]
                title=title,
                is_current=True,
                headline=clean_plain_text(p.get("headline") or "")[:220],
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
                rec.headline = clean_plain_text(p["headline"])[:220]
            if not rec.location and p.get("location"):
                rec.location = p["location"]
            if not rec.bio and bio:
                rec.bio = bio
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
    allow_no_llm: bool = False,
) -> FoundersOutput:
    # Step A: Free hydration (mdfromx/xcrap X profiles + GitHub user + TinySearch LinkedIn snippets)
    free_sources = await toolkit.enrich_founders_free(seed_people, domain, company_name)
    for p in seed_people:
        if free_sources:
            base = p.get("source") or "seed"
            for fs in free_sources:
                if fs not in base:
                    base = f"{base}+{fs}"
            p["source"] = base

    router, _ = build_litellm_router(settings or get_settings())
    if router is None:
        if allow_no_llm:
            return _deterministic_founders_fallback(seed_people)
        raise LLMExecutionError("No GEMINI_API_KEY or OPENROUTER_API_KEY configured.")

    async def h_search(query: str) -> str:
        return json.dumps(await toolkit.web_search_waterfall(query, num=5), ensure_ascii=False)[:2500]

    async def h_gh(handle_or_name: str) -> str:
        return json.dumps(await toolkit.fetch_github_user(handle_or_name), ensure_ascii=False)[:1500]

    async def h_x(handle_or_url: str) -> str:
        return json.dumps(await toolkit.fetch_x_profile(handle_or_url), ensure_ascii=False)[:2000]

    async def h_team(path_or_url: str) -> str:
        url = path_or_url if path_or_url.startswith("http") else f"https://{domain}/{path_or_url.lstrip('/')}"
        res = await toolkit.fetch_site_local(url)
        if not res.get("ok"):
            res = await toolkit.fetch_markdown_waterfall(url)
        return json.dumps(
            {
                "url": res.get("url", url),
                "dom_people": res.get("dom_people", []),
                "jsonld_people": res.get("jsonld_people", []),
                "emails": res.get("emails", []),
                "markdown": (res.get("markdown") or "")[:2800],
            },
            ensure_ascii=False,
        )

    prompt = (
        f"Target Startup: {company_name} ({domain})\n"
        f"Seed + Hydrated Leadership Records ({len(seed_people)} entries):\n"
        f"{json.dumps(seed_people, ensure_ascii=False)[:5200]}\n\n"
        "Merge duplicates (strip ', Nurse Practitioner' / ', PhD' / ', MD'), extract past_companies, education, "
        "is_repeat_founder, clean plain-text bio/headline, avatar_url, and full social_links (including github/portfolio/email). "
        "Call tools whenever any founder lacks past_companies, education, github, email, or current CEO confirmation."
    )

    out, model_info = await _run_litellm_agent(
        system_prompt=FOUNDERS_SYSTEM_PROMPT,
        user_prompt=prompt,
        output_model=FoundersOutput,
        tool_schemas=FOUNDERS_TOOLS_SCHEMA,
        tool_handlers={
            "search_web_people": h_search,
            "fetch_github_user": h_gh,
            "fetch_x_profile": h_x,
            "fetch_team_page_markdown": h_team,
        },
        toolkit=toolkit,
        tag=f"founders:{domain}",
        settings=settings,
    )

    if out and out.founders:
        seed_by_name = {clean_person_name(p.get("full_name") or "").lower(): p for p in seed_people if p.get("full_name")}
        for f in out.founders:
            f.full_name = clean_person_name(f.full_name)
            f.bio = clean_plain_text(f.bio)[:600]
            f.headline = clean_plain_text(f.headline)[:220]
            f.social_links = _clean_social_dict(
                _extract_personal_extras_from_bio(f.bio, f.social_links),
                allow_personal=True,
                company_domain=domain,
            )
            sp = seed_by_name.get(f.full_name.lower())
            if sp:
                if not f.avatar_url and sp.get("avatar_url"):
                    f.avatar_url = sp["avatar_url"]
                if not f.avatar_url and sp.get("yc_avatar_url"):
                    f.avatar_url = sp["yc_avatar_url"]
                if not f.location and sp.get("location"):
                    f.location = sp["location"]
                if not f.headline and sp.get("headline"):
                    f.headline = clean_plain_text(sp["headline"])[:220]
            if not f.avatar_url and f.social_links.get("x"):
                xh = f.social_links["x"].rstrip("/").split("/")[-1].lstrip("@")
                if xh:
                    f.avatar_url = f"https://unavatar.io/x/{xh}"
            if f"llm:{model_info}" not in f.sources_used:
                f.sources_used.append(f"llm:{model_info}")
        return out
    if out is None:
        raise LLMExecutionError(f"Sub-Agent 3 failed for {domain} ({model_info})")
    return FoundersOutput(founders=[], notes=f"llm:{model_info}:no_founders_found")

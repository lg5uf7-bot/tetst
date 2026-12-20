"""Strict fact-grounded synthesis via Google AI Studio + OpenRouter (ONLY for missing/thin bios & startup summaries).
Zero hallucination policy: system prompt forbids inventing any company, school, metric, or product claim not present in verified evidence.
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from src.schemas import FounderRecord, StartupRecord

FOUNDER_SYSTEM_PROMPT = (
    "You write concise, accurate 2-3 sentence founder biographies for a startup directory. "
    "STRICT RULE: Use ONLY facts explicitly present in the provided JSON evidence (role, company, past_companies, education, X bio, GitHub bio, search snippets). "
    "NEVER invent employers, universities, degrees, funding amounts, or achievements. If a detail is not in the evidence, omit it. Plain prose only."
)

STARTUP_SYSTEM_PROMPT = (
    "You summarize startups from verified scraped evidence. "
    "STRICT RULE: Return valid JSON with keys `description` (2-3 clear sentences) and `what_sets_it_apart` (1 crisp sentence). "
    "Use ONLY facts in the provided JSON evidence. NEVER invent features, customers, or metrics."
)


async def _call_google_ai_studio(client: httpx.AsyncClient, system_prompt: str, user_text: str) -> str | None:
    key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_AI_STUDIO_API_KEY")
    if not key:
        return None
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    try:
        r = await client.post(
            url,
            json={
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_text}]}],
                "generationConfig": {"temperature": 0.1, "maxOutputTokens": 260},
            },
            timeout=25,
        )
        if r.status_code == 200:
            cands = r.json().get("candidates") or []
            if cands:
                return cands[0]["content"]["parts"][0]["text"].strip()
    except Exception:
        pass
    return None


async def _call_openrouter(client: httpx.AsyncClient, system_prompt: str, user_text: str) -> str | None:
    key = os.getenv("OPENROUTER_API_KEY")
    if not key:
        return None
    model = os.getenv("OPENROUTER_MODEL", "google/gemini-2.0-flash-exp:free")
    try:
        r = await client.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_text}],
                "temperature": 0.1,
                "max_tokens": 260,
            },
            timeout=25,
        )
        if r.status_code == 200:
            return r.json()["choices"][0]["message"]["content"].strip()
    except Exception:
        pass
    return None


async def synthesize_founder_bio_if_needed(client: httpx.AsyncClient, f: FounderRecord, company_name: str, extra_evidence: dict[str, Any] | None = None) -> FounderRecord:
    """Only runs when bio is empty or a tiny stub (<40 chars)."""
    if f.bio and len(f.bio.strip()) >= 40 and f.bio_source == "primary":
        return f

    facts = {
        "full_name": f.full_name,
        "title": f.title,
        "company": company_name,
        "existing_bio_stub": f.bio,
        "past_companies": f.past_companies,
        "education": f.education,
        "location": f.location,
        **(extra_evidence or {}),
    }
    has_signal = any([f.bio, f.past_companies, f.education, (extra_evidence or {}).get("x_bio")])
    if not has_signal:
        f.bio = f"{f.full_name} is {f.title} at {company_name}."
        f.bio_source = "verified_assembled"
        f.field_sources["bio"] = "verified_assembled"
        return f

    prompt_input = f"Verified founder facts:\n{facts}"
    out = await _call_google_ai_studio(client, FOUNDER_SYSTEM_PROMPT, prompt_input)
    provider = "aistudio"
    if not out:
        out = await _call_openrouter(client, FOUNDER_SYSTEM_PROMPT, prompt_input)
        provider = "openrouter"

    if out:
        f.bio = out
        f.bio_source = f"ai_synthesized:{provider}"
        f.field_sources["bio"] = f"ai_synthesized:{provider}"
        return f

    # Deterministic factual assembly fallback (zero hallucination, works offline / keyless)
    parts = [f"{f.full_name} is {f.title} at {company_name}."]
    if f.past_companies:
        parts.append(f"Previously: {', '.join(f.past_companies[:4])}.")
    if f.education:
        parts.append(f"Education: {', '.join(f.education[:2])}.")
    if (extra_evidence or {}).get("x_bio"):
        parts.append(f"Profile: {extra_evidence['x_bio']}.")
    f.bio = " ".join(parts)
    f.bio_source = "verified_assembled"
    f.field_sources["bio"] = "verified_assembled"
    return f


async def synthesize_startup_summary_if_needed(client: httpx.AsyncClient, s: StartupRecord) -> StartupRecord:
    """Runs when description is thin (<80 chars) or what_sets_it_apart is missing."""
    if s.liveness_status == "parked":
        return s
    needs_desc = not s.description or len(s.description.strip()) < 80
    needs_diff = not s.what_sets_it_apart
    if not needs_desc and not needs_diff:
        return s

    facts = {
        "name": s.name,
        "domain": s.domain,
        "yc_batch": s.yc_batch,
        "one_liner": s.one_liner,
        "description": (s.description or "")[:900],
        "tags": s.smart_tags,
        "is_open_source": s.is_open_source,
        "github_stars": s.github_stars,
    }
    raw = await _call_google_ai_studio(client, STARTUP_SYSTEM_PROMPT, f"Verified startup facts:\n{facts}")
    provider = "aistudio"
    if not raw:
        raw = await _call_openrouter(client, STARTUP_SYSTEM_PROMPT, f"Verified startup facts:\n{facts}")
        provider = "openrouter"

    if raw:
        import json
        try:
            cleaned = raw.strip().removeprefix("```json").removesuffix("```").strip()
            parsed = json.loads(cleaned)
            if needs_desc and parsed.get("description"):
                s.description = str(parsed["description"]).strip()
                s.description_source = f"ai_synthesized:{provider}"
                s.field_sources["description"] = s.description_source
            if parsed.get("what_sets_it_apart"):
                s.what_sets_it_apart = str(parsed["what_sets_it_apart"]).strip()
                s.field_sources["what_sets_it_apart"] = f"ai_synthesized:{provider}"
        except Exception:
            pass

    if not s.what_sets_it_apart and s.one_liner:
        s.what_sets_it_apart = s.one_liner
        s.field_sources["what_sets_it_apart"] = "yc_one_liner"
    s.compute_hash()
    return s

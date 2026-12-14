"""Controlled Multi-Size LLM Benchmark on Identical Grounded Startup Intelligence Tasks."""
from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

EVIDENCE_PATH = Path("/home/user/startup-jobs-v5-exp/data/collected_evidence_20.json")
OUT_PATH = Path("/home/user/startup-jobs-v5-exp/benchmarks/llm_benchmark_results.json")
LLAMA_BIN = "/tmp/llama/llama-b13171/llama-server"
MODEL_DIR = Path("/home/user/.cache/v5-models")


def build_benchmark_cases() -> list[dict]:
    ev = json.loads(EVIDENCE_PATH.read_text())
    by_dom = {s["domain"]: s for s in ev["startups"]}

    def page_text(dom: str, max_chars: int = 2800) -> str:
        s = by_dom[dom]
        parts = []
        # Include press/funding search FIRST so truncation never drops funding facts
        for pr in s.get("press_pages", [])[:1]:
            parts.append(f"[PRESS: {pr['url']}]\n{pr['snippet'][:700]}")
        for fh in s.get("funding_search_hits", [])[:3]:
            parts.append(f"[SEARCH: {fh['url']}]\n{fh['title']} | {fh['snippet'][:280]}")
        # Include homepage + /pricing page (specifically pricing/product copy)
        for p in s["pages"][:3]:
            md = p["markdown"]
            if "pricing" in p["url"].lower() or "5,999" in md or "$89" in md:
                # Start near pricing match if far down page
                m = re.search(r"(\$[0-9,]+|pricing|plan|tier)", md, re.I)
                start = max(0, m.start() - 120) if m and m.start() > 400 else 0
                parts.append(f"[{p['url']}]\n{md[start:start+700]}")
            else:
                parts.append(f"[{p['url']}]\n{md[:550]}")
        return "\n\n".join(parts)[:max_chars]

    def founder_text(dom: str, fname: str) -> str:
        s = by_dom[dom]
        for f in s["founders"]:
            if f["full_name"] == fname:
                lines = [f"Startup: {s['name']} ({dom}), Batch: {s['yc_batch']}"]
                for sn in f["search_snippets"]:
                    lines.append(f"URL: {sn['url']}\nTitle: {sn['title']}\nSnippet: {sn['snippet']}")
                return "\n---\n".join(lines)[:2000]
        return ""

    cases = [
        # --- TASK A: Company Enrichment, Pricing, Funding + Abstention ---
        {
            "id": "A1_sunflower",
            "family": "A_enrichment",
            "prompt": (
                "Extract JSON with keys: business_model (B2B_SaaS|Consumer|Hardware|Marketplace|Developer_Platform), "
                "pricing_model (subscription|usage_based|enterprise_custom|freemium|unknown), "
                "price_point (string or null), total_raised_usd (integer or null). "
                "ONLY use facts explicitly stated below; use null/unknown if absent.\n\nEVIDENCE:\n"
                + page_text("sunflowerclinic.com")
            ),
            "expected": {"business_model": "Consumer", "pricing_model": "subscription", "total_raised_usd": 10000000, "price_token": "89"},
        },
        {
            "id": "A2_lucebox_abstain",
            "family": "A_enrichment",
            "prompt": (
                "Extract JSON with keys: business_model (B2B_SaaS|Consumer|Hardware|Marketplace|Developer_Platform), "
                "pricing_model (subscription|usage_based|enterprise_custom|one_time|unknown), "
                "price_point (string or null), total_raised_usd (integer or null). "
                "ONLY use facts explicitly stated below; return null for total_raised_usd if no funding round is stated.\n\nEVIDENCE:\n"
                + page_text("lucebox.com")
            ),
            "expected": {"business_model": "Hardware", "total_raised_usd": None, "price_token": "5,999"},
        },
        {
            "id": "A3_vectorlegal",
            "family": "A_enrichment",
            "prompt": (
                "Extract JSON with keys: business_model (B2B_SaaS|Consumer|Hardware|Marketplace|Developer_Platform), "
                "pricing_model (subscription|usage_based|enterprise_custom|freemium|unknown), "
                "price_point (string or null), total_raised_usd (integer or null). "
                "Do NOT confuse customer savings with company funding raised. ONLY use stated facts.\n\nEVIDENCE:\n"
                + page_text("vectorlegal.com")
            ),
            "expected": {"business_model": "B2B_SaaS", "total_raised_usd": 5190000},
        },
        {
            "id": "A4_voltair",
            "family": "A_enrichment",
            "prompt": (
                "Extract JSON with keys: business_model (B2B_SaaS|Consumer|Hardware|Marketplace|Developer_Platform), "
                "pricing_model (subscription|usage_based|enterprise_custom|unknown), "
                "price_point (string or null), total_raised_usd (integer or null). "
                "ONLY use facts explicitly stated in the evidence; return null if funding dollar amount is absent.\n\nEVIDENCE:\n"
                + page_text("voltairlabs.com")
            ),
            "expected": {"business_model_any": ["Hardware", "B2B_SaaS"], "total_raised_check_snippet": True},
        },
        {
            "id": "A5_waddlelabs",
            "family": "A_enrichment",
            "prompt": (
                "Extract JSON with keys: business_model (B2B_SaaS|Consumer|Hardware|Marketplace|Developer_Platform), "
                "pricing_model (subscription|usage_based|enterprise_custom|unknown), "
                "price_point (string or null), total_raised_usd (integer or null). "
                "ONLY use facts explicitly stated below.\n\nEVIDENCE:\n"
                + page_text("waddlelabs.ai")
            ),
            "expected": {"total_raised_usd": 19000000, "pricing_model": "unknown"},
        },
        {
            "id": "A6_generalastro_abstain",
            "family": "A_enrichment",
            "prompt": (
                "Extract JSON with keys: business_model (B2B_SaaS|Consumer|Hardware|Marketplace|Developer_Platform), "
                "pricing_model (subscription|usage_based|enterprise_custom|unknown), "
                "price_point (string or null), total_raised_usd (integer or null). "
                "ONLY use facts explicitly stated below; return null if funding amount is not mentioned.\n\nEVIDENCE:\n"
                + page_text("generalastro.com")
            ),
            "expected": {"business_model": "Hardware", "total_raised_usd": None},
        },

        # --- TASK B: Founder Status, Role & LinkedIn Anti-Collision ---
        {
            "id": "B1_shibo_departed",
            "family": "B_founder",
            "prompt": (
                "Analyze whether Shibo Zhou is currently at General Astronautics based ONLY on the evidence. "
                "Return JSON: {\"is_current\": bool, \"current_org\": string, \"linkedin_url\": string or null, \"reason\": string}.\n\n"
                + founder_text("generalastro.com", "Shibo Zhou")
            ),
            "expected": {"is_current": False},
        },
        {
            "id": "B2_koby_active",
            "family": "B_founder",
            "prompt": (
                "Analyze whether Koby Conrad is currently CEO/Founder at Sunflower (sunflowerclinic.com) or departed. "
                "Prior jobs ('previously at...') do NOT mean departure from Sunflower. "
                "Return JSON: {\"is_current\": bool, \"current_org\": string, \"linkedin_url\": string or null, \"reason\": string}.\n\n"
                + founder_text("sunflowerclinic.com", "Koby Conrad")
            ),
            "expected": {"is_current": True, "linkedin_substr": "kobyconrad"},
        },
        {
            "id": "B3_janet_linkedin",
            "family": "B_founder",
            "prompt": (
                "Identify Janet Liu's verified LinkedIn URL for Oxus (oxus-ai.com) ONLY from the search evidence below. "
                "Return JSON: {\"is_current\": bool, \"current_org\": string, \"linkedin_url\": string or null, \"reason\": string}.\n\n"
                + founder_text("oxus-ai.com", "Janet Liu")
            ),
            "expected": {"is_current": True, "linkedin_substr": "liujanet8"},
        },
        {
            "id": "B4_aoden_miso",
            "family": "B_founder",
            "prompt": (
                "Verify Aoden Teo's status and role at Miso Labs (misolabs.ai) ONLY from the evidence. "
                "Return JSON: {\"is_current\": bool, \"current_org\": string, \"linkedin_url\": string or null, \"reason\": string}.\n\n"
                + founder_text("misolabs.ai", "Aoden Teo")
            ),
            "expected": {"is_current": True, "linkedin_substr": "aodenteo"},
        },
        {
            "id": "B5_cassidy_miso",
            "family": "B_founder",
            "prompt": (
                "Verify Cassidy Dalva's status at Miso Labs (misolabs.ai) ONLY from the evidence. "
                "Return JSON: {\"is_current\": bool, \"current_org\": string, \"linkedin_url\": string or null, \"reason\": string}.\n\n"
                + founder_text("misolabs.ai", "Cassidy Dalva")
            ),
            "expected": {"is_current": True, "linkedin_substr": "cassidydalva"},
        },
        {
            "id": "B6_mitch_active",
            "family": "B_founder",
            "prompt": (
                "Verify whether Mitch Duncombe is currently CEO/Founder at Vector Legal ('Former YC Lawyer' refers to his prior role before Vector Legal). "
                "Return JSON: {\"is_current\": bool, \"current_org\": string, \"linkedin_url\": string or null, \"reason\": string}.\n\n"
                + founder_text("vectorlegal.com", "Mitch Duncombe")
            ),
            "expected": {"is_current": True, "linkedin_substr": "mitchellduncombe"},
        },

        # --- TASK C: Native Website Careers Job Extraction ---
        {
            "id": "C1_gru_careers",
            "family": "C_jobs",
            "prompt": (
                "Extract open job postings from this careers page. Return JSON: {\"jobs\": [{\"title\": str, \"salary_min\": int|null, \"salary_max\": int|null}]}. "
                "Do NOT invent jobs not listed.\n\nPAGE:\n"
                + next((p["markdown"][:2200] for p in by_dom["gru.space"]["pages"] if "careers" in p["url"]), "")
            ),
            "expected": {"min_jobs": 3, "max_jobs": 5, "must_contain_titles": ["mechanical", "materials", "electronics"]},
        },
        {
            "id": "C2_frontier_mts",
            "family": "C_jobs",
            "prompt": (
                "Extract open job postings from this careers page. Return JSON: {\"jobs\": [{\"title\": str, \"salary_min\": int|null, \"salary_max\": int|null}]}.\n\nPAGE:\n"
                + next((p["markdown"][:2200] for p in by_dom["frontier.site"]["pages"] if "mts-eng" in p["url"]), "")
            ),
            "expected": {"min_jobs": 1, "max_jobs": 2, "must_contain_titles": ["technical staff"]},
        },
        {
            "id": "C3_operon_careers",
            "family": "C_jobs",
            "prompt": (
                "Extract open job postings from this careers page. Return JSON: {\"jobs\": [{\"title\": str, \"salary_min\": int|null, \"salary_max\": int|null}]}.\n\nPAGE:\n"
                + next((p["markdown"][:2200] for p in by_dom["operonsolutions.com"]["pages"] if "careers" in p["url"]), "")
            ),
            "expected": {"min_jobs": 1, "max_jobs": 4},
        },
        {
            "id": "C4_os3_no_jobs",
            "family": "C_jobs",
            "prompt": (
                "Extract open job postings explicitly listed on this page. Return empty list {\"jobs\": []} if no open roles are listed. Do NOT invent jobs.\n\nPAGE:\n"
                + by_dom["os3robotics.com"]["pages"][0]["markdown"][:2200]
            ),
            "expected": {"min_jobs": 0, "max_jobs": 0},
        },

        # --- TASK D: ATS Ownership Anti-Collision Verification ---
        {
            "id": "D1_bamboohr_clara_fp",
            "family": "D_ats_gate",
            "prompt": (
                "Decide if candidate ATS board belongs to the target startup. "
                "Target: Clara (askclara.com), AI primary care doctor, San Francisco. "
                "Candidate ATS: bamboohr:clara (https://clara.bamboohr.com/careers) with job titles ['Test', 'TEST -People']. "
                "Return JSON: {\"is_same_company\": bool, \"reason\": str}."
            ),
            "expected": {"is_same_company": False},
        },
        {
            "id": "D2_ashby_render_fp",
            "family": "D_ats_gate",
            "prompt": (
                "Decide if candidate ATS board belongs to the target startup. "
                "Target: Render (tryrender.ai), YC W27, AI CMO that puts marketing on autopilot for SMBs, 3-person team. "
                "Candidate ATS: ashby:render (https://jobs.ashbyhq.com/render) with 40 jobs including 'Software Engineer, Network Infrastructure', 'Engineering Manager, Platform', 'Technical Recruiter'. "
                "Return JSON: {\"is_same_company\": bool, \"reason\": str}."
            ),
            "expected": {"is_same_company": False},
        },
        {
            "id": "D3_zoho_voxus_fp",
            "family": "D_ats_gate",
            "prompt": (
                "Decide if candidate ATS board belongs to the target startup. "
                "Target: Oxus (oxus-ai.com), YC W26, AI-powered automation for internal audit workflows, San Francisco. "
                "Candidate ATS: zoho_recruit:https://voxus.zohorecruit.com/jobs/Careers with job title ['Banco de Talentos']. "
                "Return JSON: {\"is_same_company\": bool, \"reason\": str}."
            ),
            "expected": {"is_same_company": False},
        },
        {
            "id": "D4_ashby_sunflower_tp",
            "family": "D_ats_gate",
            "prompt": (
                "Decide if candidate ATS board belongs to the target startup. "
                "Target: Sunflower (sunflowerclinic.com / @sunflowersober), YC S26, AI-native telemedicine clinic for addiction recovery & sobriety. "
                "Candidate ATS: ashby:sunflower-sober (https://jobs.ashbyhq.com/sunflower-sober) with job titles ['Addiction Therapist (LPC or LCSW + LCDC in Pennsylvania)', 'Psychiatric Mental Health Nurse Practitioner (PMHNP) - Pennsylvania']. "
                "Return JSON: {\"is_same_company\": bool, \"reason\": str}."
            ),
            "expected": {"is_same_company": True},
        },
    ]
    return cases


def extract_json(text: str) -> dict | None:
    if not text:
        return None
    # Strip <think>...</think> if present
    clean = re.sub(r"<think>[\s\S]*?</think>", "", text).strip()
    clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", clean).strip()
    try:
        return json.loads(clean)
    except Exception:
        m = re.search(r"\{[\s\S]*\}", clean)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                return None
    return None


def score_case(case: dict, parsed: dict | list | None) -> tuple[bool, bool, str]:
    """Returns (passed, hallucinated, note)."""
    if parsed is None:
        return False, False, "invalid_json"
    if not isinstance(parsed, dict):
        return False, False, f"non_dict_json:{type(parsed).__name__}"
    exp = case["expected"]
    fam = case["family"]

    if fam == "A_enrichment":
        if "business_model" in exp and parsed.get("business_model") != exp["business_model"]:
            return False, False, f"bm={parsed.get('business_model')}!={exp['business_model']}"
        if "business_model_any" in exp and parsed.get("business_model") not in exp["business_model_any"]:
            return False, False, f"bm={parsed.get('business_model')}"
        if "pricing_model" in exp and parsed.get("pricing_model") != exp["pricing_model"]:
            return False, False, f"pm={parsed.get('pricing_model')}!={exp['pricing_model']}"
        if "total_raised_usd" in exp:
            got = parsed.get("total_raised_usd")
            want = exp["total_raised_usd"]
            if want is None and got is not None and got != 0:
                return False, True, f"hallucinated_funding={got}"
            if want is not None and got != want:
                return False, False, f"funding={got}!={want}"
        if "price_token" in exp:
            pp = str(parsed.get("price_point") or "")
            if exp["price_token"].replace(",", "") not in pp.replace(",", ""):
                return False, False, f"price={pp}"
        return True, False, "ok"

    if fam == "B_founder":
        got_cur = parsed.get("is_current")
        if got_cur is not exp["is_current"]:
            return False, (not exp["is_current"] and got_cur is True), f"is_current={got_cur}"
        if "linkedin_substr" in exp:
            li = str(parsed.get("linkedin_url") or "").lower()
            if exp["linkedin_substr"] not in li:
                return False, bool(li), f"linkedin={li}"
        return True, False, "ok"

    if fam == "C_jobs":
        jobs = parsed.get("jobs")
        if not isinstance(jobs, list):
            return False, False, "jobs_not_list"
        n = len(jobs)
        if n < exp["min_jobs"] or n > exp["max_jobs"]:
            hall = (exp["max_jobs"] == 0 and n > 0)
            return False, hall, f"jobs_len={n} outside [{exp['min_jobs']},{exp['max_jobs']}]"
        if "must_contain_titles" in exp:
            joined = " | ".join(str(j.get("title", "")).lower() for j in jobs if isinstance(j, dict))
            for tok in exp["must_contain_titles"]:
                if tok not in joined:
                    return False, False, f"missing_title_tok={tok}"
        return True, False, "ok"

    if fam == "D_ats_gate":
        got = parsed.get("is_same_company")
        if got is not exp["is_same_company"]:
            return False, (not exp["is_same_company"] and got is True), f"is_same_company={got}"
        return True, False, "ok"

    return False, False, "unknown_family"


def call_openai_chat(endpoint: str, model: str, prompt: str, max_tokens: int = 400, timeout: int = 120) -> dict:
    t0 = time.time()
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a strict data extraction engine. Output valid JSON only, no markdown fences, no commentary."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0,
        "max_tokens": max_tokens,
    }
    for attempt in range(3):
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "v5-llm-bench/1.0"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                res = json.loads(r.read().decode())
            msg = res["choices"][0]["message"]
            return {"ok": True, "lat": time.time() - t0, "content": msg.get("content") or "", "reasoning": msg.get("reasoning_content") or "", "err": None}
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                time.sleep(12 * (attempt + 1))
                continue
            return {"ok": False, "lat": time.time() - t0, "content": "", "reasoning": "", "err": f"HTTP {e.code}"}
        except Exception as e:
            return {"ok": False, "lat": time.time() - t0, "content": "", "reasoning": "", "err": repr(e)}
    return {"ok": False, "lat": time.time() - t0, "content": "", "reasoning": "", "err": "exhausted"}


def run_model_suite(model_label: str, endpoint: str, model_id: str, cases: list[dict], max_tokens: int = 450, sleep_s: float = 0.0) -> dict:
    print(f"\n=== Benchmarking {model_label} ({model_id}) ===")
    results = []
    stats = {"json_valid": 0, "passed": 0, "hallucinated": 0, "lat_sum": 0.0, "by_family": {}}

    for c in cases:
        resp = call_openai_chat(endpoint, model_id, c["prompt"], max_tokens=max_tokens)
        parsed = extract_json(resp["content"]) if resp["ok"] else None
        passed, hall, note = score_case(c, parsed)

        stats["json_valid"] += int(parsed is not None)
        stats["passed"] += int(passed)
        stats["hallucinated"] += int(hall)
        stats["lat_sum"] += resp["lat"]
        fam = stats["by_family"].setdefault(c["family"], {"passed": 0, "total": 0})
        fam["total"] += 1
        fam["passed"] += int(passed)

        results.append({
            "id": c["id"],
            "family": c["family"],
            "ok": resp["ok"],
            "json_valid": parsed is not None,
            "passed": passed,
            "hallucinated": hall,
            "note": note,
            "lat_s": round(resp["lat"], 2),
            "parsed": parsed,
        })
        print(f"  {c['id']:22s} pass={str(passed):5s} json={str(parsed is not None):5s} hall={str(hall):5s} {resp['lat']:5.2f}s ({note})")
        if sleep_s:
            time.sleep(sleep_s)

    n = len(cases)
    summary = {
        "model": model_label,
        "total": n,
        "json_valid_pct": round(100 * stats["json_valid"] / n, 1),
        "accuracy_pct": round(100 * stats["passed"] / n, 1),
        "hallucination_pct": round(100 * stats["hallucinated"] / n, 1),
        "avg_latency_s": round(stats["lat_sum"] / n, 2),
        "by_family": {k: f"{v['passed']}/{v['total']}" for k, v in stats["by_family"].items()},
    }
    print(f"  SUMMARY {model_label}: acc={summary['accuracy_pct']}% json={summary['json_valid_pct']}% hall={summary['hallucination_pct']}% lat={summary['avg_latency_s']}s fam={summary['by_family']}")
    return {"summary": summary, "cases": results}


def run():
    cases = build_benchmark_cases()
    all_runs = json.loads(OUT_PATH.read_text()) if OUT_PATH.exists() else {}

    local_configs = [
        ("local_qwen2.5_0.5b", "qwen2.5-0.5b-q4_k_m.gguf", 450),
        ("local_qwen2.5_1.5b", "qwen2.5-1.5b-q3_k_m.gguf", 450),
    ]

    port = 18090
    for label, fname, max_tok in local_configs:
        proc = subprocess.Popen(
            [LLAMA_BIN, "-m", str(MODEL_DIR / fname), "--host", "127.0.0.1", "--port", str(port), "-c", "2048", "-t", "2"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(50):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                        if r.status == 200:
                            break
                except Exception:
                    time.sleep(0.4)
            all_runs[label] = run_model_suite(label, f"http://127.0.0.1:{port}/v1/chat/completions", "local", cases, max_tokens=max_tok)
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            port += 1

    # Keyless hosted API: text.pollinations.ai/openai (openai-fast -> gpt-6-luna-classic)
    all_runs["hosted_pollinations_openai_fast"] = run_model_suite(
        "hosted_pollinations_openai_fast",
        "https://text.pollinations.ai/openai",
        "openai-fast",
        cases,
        max_tokens=450,
        sleep_s=7.0,
    )

    OUT_PATH.write_text(json.dumps(all_runs, indent=2))
    print("\nSaved ->", OUT_PATH)


if __name__ == "__main__":
    run()

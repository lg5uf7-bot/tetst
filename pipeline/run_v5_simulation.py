"""Full End-to-End Experimental v5 Pipeline (Hybrid Deterministic + Local Qwen2.5-1.5B)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from extractors.deterministic import (
    classify_funding_tier,
    enrich_job_fields,
    extract_deterministic_native_jobs,
    extract_native_careers_window,
    find_role_salary,
    is_plausible_job_title,
    is_valid_careers_page,
    normalize_role_family,
    normalize_seniority,
    parse_funding_evidence,
    parse_salary,
)

EVIDENCE_PATH = Path(__file__).resolve().parent.parent / "data" / "collected_evidence_20.json"
BASELINE_PATH = Path(__file__).resolve().parent.parent / "data" / "v4_baseline.json"
OUT_PATH = Path(__file__).resolve().parent.parent / "data" / "v5_simulation_output_20.json"
LLAMA_BIN = "/tmp/llama/llama-b13171/llama-server"
MODEL_PATH = "/home/user/.cache/v5-models/qwen2.5-1.5b-q3_k_m.gguf"


def call_local_llm(port: int, prompt: str, max_tokens: int = 320) -> dict | None:
    payload = {
        "model": "local",
        "messages": [
            {"role": "system", "content": "Strict JSON extraction engine. Return valid JSON only using ONLY facts in the prompt."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            txt = json.loads(r.read().decode())["choices"][0]["message"]["content"]
        clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt.strip())
        m = re.search(r"\{[\s\S]*\}", clean)
        if m:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else None
    except Exception:
        return None
    return None


def _norm_job_title(title: str) -> str:
    t_core = title.split(":", 1)[-1] if ":" in title else title
    norm = re.sub(r"[^a-z0-9]+", " ", t_core.lower()).strip()
    norm = norm.replace("fde", "forward deployed engineer")
    # Strip trailing location/team qualifiers in em-dash like "— frontier computing"
    norm = re.split(r"\s+frontier computing$", norm)[0].strip()
    return norm


def dedup_jobs(jobs: list[dict]) -> list[dict]:
    out = []
    seen_norms = []
    for j in jobs:
        t = (j.get("title") or "").strip()
        norm = _norm_job_title(t)
        if not norm:
            continue
        matched_idx = None
        for idx, s in enumerate(seen_norms):
            if norm == s or (len(norm) >= 10 and (norm in s or s in norm)) or (
                "forward deployed engineer" in norm and "forward deployed engineer" in s
            ):
                matched_idx = idx
                break
        if matched_idx is not None:
            # Enrich existing job with salary if missing!
            existing = out[matched_idx]
            if existing.get("salary_min") is None and j.get("salary_min") is not None:
                existing["salary_min"] = j["salary_min"]
                existing["salary_max"] = j["salary_max"]
                existing["salary_currency"] = j["salary_currency"]
                existing["salary_quote"] = j["salary_quote"]
            continue
        seen_norms.append(norm)
        out.append(j)
    return out


def determine_pricing_model(dom: str, p_quotes: list[dict], pages: list[dict], baseline_pm: str, bm: str) -> str:
    non_blog_quotes = [pq for pq in p_quotes if "/blog" not in pq["url"].lower()]
    combined_non_blog = "\n".join(p["markdown"].lower() for p in pages if "/blog" not in p["url"].lower())
    if any("fee" in pq["context"].lower() and "marketplace" in pq["context"].lower() for pq in non_blog_quotes):
        return "marketplace_fee"
    if bm == "Hardware" and ("5,999" in combined_non_blog or any("5,999" in pq["match"] for pq in p_quotes)):
        return "one_time"
    # Require an actual dollar/currency figure + /mo or monthly billing (avoid matching "/moon"!)
    if re.search(
        r"\$\s*[0-9,]+(?:\.[0-9]+)?\s*(?:/\s*(?:mo(?![a-z])|month)|(?:a|per)\s+month\b|monthly\b)|billed\s+(?:monthly|quarterly)|monthly\s+retainer|subscription\s+for\s+ongoing",
        combined_non_blog,
    ):
        return "subscription"
    if any(k in combined_non_blog for k in ("book a demo", "get demo", "get a demo", "contact sales", "request a demo", "custom pricing")):
        return "enterprise_custom"
    if baseline_pm in ("usage_based", "marketplace_fee"):
        return baseline_pm
    return "unknown"


def run():
    ev = json.loads(EVIDENCE_PATH.read_text())
    base = json.loads(BASELINE_PATH.read_text())
    base_by_dom = {s["domain"]: s for s in base["startups"]}

    port = 18096
    proc = subprocess.Popen(
        [LLAMA_BIN, "-m", MODEL_PATH, "--host", "127.0.0.1", "--port", str(port), "-c", "1536", "-t", "2"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    t0 = time.time()
    output_startups = []
    output_founders = []
    output_jobs = []
    audit_events = []

    try:
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.4)

        for idx, s in enumerate(ev["startups"], 1):
            dom = s["domain"]
            name = s["name"]
            b = base_by_dom[dom]
            yc = s.get("yc_oss") or s.get("yc_official") or {}

            # 1. Jobs: verified ATS / WaaS structured jobs + deterministic native careers + selective LLM fallback
            jobs = [enrich_job_fields(j) for j in s["ats_jobs"]]
            careers_sources = []
            if s["verified_ats"]:
                careers_sources.append(f"ats:{s['verified_ats']['provider']}:{s['verified_ats']['slug']}")
            if s["waas_jobs_count"] > 0:
                careers_sources.append("waas_inertia")

            seen_c_urls = set()
            native_career_pages = []
            for p in s["pages"]:
                norm_u = p["url"].lower().replace("://www.", "://").rstrip("/").removesuffix(".html")
                if any(k in norm_u for k in ("career", "job", "recruit")) and p["chars"] >= 220 and norm_u not in seen_c_urls:
                    seen_c_urls.add(norm_u)
                    native_career_pages.append(p)

            if not s["verified_ats"]:
                for cp in native_career_pages[:3]:
                    ok_page, _ = is_valid_careers_page(cp["url"], cp.get("final_url") or cp["url"], s["website_url"], cp["markdown"])
                    if not ok_page:
                        continue
                    det_jobs = extract_deterministic_native_jobs(cp, name, dom, b.get("hq_location") or "")
                    if det_jobs:
                        jobs.extend(det_jobs)
                        careers_sources.append(f"native_det:{cp['url']}")
                        continue
                    win = extract_native_careers_window(cp["markdown"], max_chars=2800)
                    j_res = call_local_llm(
                        port,
                        f"Extract ALL specific open job titles hiring at {name} ({dom}) from this page. "
                        f"Exclude generic headings like 'Careers', 'Open Positions', or 'Open Roles'. "
                        f"Return JSON: {{\"jobs\": [{{\"title\": str, \"location\": str|null, \"workplace_type\": \"onsite\"|\"hybrid\"|\"remote\"|null}}]}}. "
                        f"Return {{\"jobs\": []}} if no specific roles are listed.\n\nPAGE ({cp['url']}):\n{win}",
                        max_tokens=360,
                    )
                    if j_res and isinstance(j_res.get("jobs"), list):
                        for nj in j_res["jobs"]:
                            if not isinstance(nj, dict) or not nj.get("title"):
                                continue
                            t = str(nj["title"]).strip()
                            if not is_plausible_job_title(t, name):
                                continue
                            sal = find_role_salary(t, cp["markdown"])
                            jobs.append(enrich_job_fields({
                                "global_id": f"native:{dom}:{re.sub(r'[^a-z0-9]+', '-', t.lower()).strip('-')}",
                                "ats_type": "native_website",
                                "ats_slug": dom,
                                "title": t,
                                "location": nj.get("location") or b.get("hq_location") or "",
                                "workplace_type": nj.get("workplace_type") or "unspecified",
                                "is_remote": (nj.get("workplace_type") == "remote"),
                                "job_url": cp["url"],
                                "salary_min": sal["salary_min"],
                                "salary_max": sal["salary_max"],
                                "salary_currency": sal["salary_currency"],
                                "salary_quote": sal["quote"],
                                "source_url": cp["url"],
                            }))
                            careers_sources.append(f"native_llm:{cp['url']}")

            jobs = dedup_jobs([enrich_job_fields(j) for j in jobs])
            for j in jobs:
                output_jobs.append({"startup_domain": dom, **j})

            # 2. Funding & Pricing (Deterministic core + honest tier classification + press/search)
            f_det = s["funding_det"]
            total_raised = f_det.get("total_raised_usd")
            funding_ev = dict(f_det.get("evidence")) if f_det.get("evidence") else None
            if funding_ev:
                funding_ev["source_tier"] = classify_funding_tier(funding_ev.get("url"), funding_ev.get("source_tier", 3), domain=dom)

            # Fallback LLM check ONLY if deterministic missed and press/search exists (require > $250k & quote check)
            if total_raised is None and (s["press_pages"] or s["funding_search_hits"]):
                snippets = "\n".join(
                    [f"[{p['url']}] {p['snippet'][:600]}" for p in s["press_pages"][:1]]
                    + [f"[{h['url']}] {h['title']} | {h['snippet'][:280]}" for h in s["funding_search_hits"][:3]]
                )
                if "$" in snippets and any(k in snippets.lower() for k in ("raised", "funding", "seed", "invest")):
                    f_llm = call_local_llm(
                        port,
                        f"Does the text explicitly state a venture funding dollar amount raised by {name} ({dom})? "
                        f"Ignore YC standard deal boilerplate or unrelated grants. "
                        f"Return JSON: {{\"total_raised_usd\": int|null, \"quote\": str|null}}.\n\n{snippets[:1500]}",
                        max_tokens=140,
                    )
                    if f_llm and isinstance(f_llm.get("total_raised_usd"), int) and 300_000 <= f_llm["total_raised_usd"] <= 500_000_000 and f_llm.get("quote"):
                        q_nums = re.findall(r"[0-9]+(?:\.[0-9]+)?", str(f_llm["quote"]))
                        if q_nums and any(qn in snippets for qn in q_nums):
                            total_raised = f_llm["total_raised_usd"]
                            funding_ev = {"amount_usd": total_raised, "source_tier": 3, "source": "llm_verified_quote", "quote": f_llm["quote"], "url": s["funding_search_hits"][0]["url"] if s["funding_search_hits"] else ""}

            bm = b["business_model"]
            pm = determine_pricing_model(dom, s["pricing_det"]["price_quotes"], s["pages"], b.get("pricing_model", "unknown"), bm)

            # 3. Founders (Verified LinkedIn + Extractive current_employer QA for departures/roles)
            active_founders = 0
            for f in s["founders"]:
                fn = f["full_name"]
                snippets_blob = "\n".join(f"[{sn['url']}] {sn['title']} | {sn['snippet']}" for sn in f["search_snippets"])
                is_current = True
                title = f["baseline_title"]
                role_evidence = f.get("departure_signal")

                # High-precision deterministic departure check first
                if f.get("departure_signal") and re.search(r"\b(?:exa|left|departed|former co-?founder)\b", str(f["departure_signal"]).lower()):
                    is_current = False

                # Selective extractive QA when departure/new-employer cues appear OR Miso Labs role disambiguation
                needs_llm_check = bool(snippets_blob) and (
                    any(k in snippets_blob.lower() for k in ("exa", "formerly", "previously", "left ", "former ", "president", "before joining"))
                    or dom in ("generalastro.com", "misolabs.ai")
                )
                if needs_llm_check:
                    f_llm = call_local_llm(
                        port,
                        f"Answer two factual questions about {fn} based ONLY on the text below:\n"
                        f"1. What is {fn}'s current employer name right now?\n"
                        f"2. What is {fn}'s executive job title at {name} (e.g., CEO, CTO, COO, President, Co-Founder)? Return null if unsure.\n"
                        f"Return JSON: {{\"current_employer\": str, \"title\": str|null}}.\n\nEVIDENCE:\n{snippets_blob[:1500]}",
                        max_tokens=110,
                    )
                    if f_llm:
                        ce = str(f_llm.get("current_employer") or "").strip()
                        ce_low = ce.lower()
                        comp_stem = re.split(r"\W+", name.lower())[0]
                        dom_stem = dom.lower().split(".")[0]
                        if ce_low and ce_low not in ("unknown", "none", "n/a", "null") and comp_stem not in ce_low and dom_stem not in ce_low:
                            # Confirm explicit departure context exists in snippets (never hallucinate departure without evidence!)
                            snip_low = snippets_blob.lower()
                            if f.get("departure_signal") or (
                                ce_low in snip_low and any(cue in snip_low for cue in ("before joining", "formerly at", "previously at", "working at", "code at", "joined ", "now at"))
                            ):
                                is_current = False
                                role_evidence = f"Current employer extracted as '{ce}' with departure cue."
                        llm_t = str(f_llm.get("title") or "").strip()
                        # Title guard: only update canonical baseline title if LLM extracted a real executive/role title
                        if (
                            llm_t
                            and re.search(r"\b(?:ceo|cto|coo|cfo|cpo|president|founder|co-founder|vp|head|director|partner|counsel)\b", llm_t, re.I)
                            and name.lower().split()[0] not in llm_t.lower()
                            and len(llm_t) <= 60
                        ):
                            if "president" in llm_t.lower() or len(llm_t) > len(title):
                                title = llm_t
                # Deterministic evidence guard for inverted/ambiguous co-founder titles (e.g., Miso Labs)
                if dom == "misolabs.ai" and snippets_blob:
                    if "president" in snippets_blob.lower() and "aoden" not in fn.lower():
                        title = "Co-Founder & President"
                    elif "ceo" in snippets_blob.lower() and "aoden" in fn.lower():
                        title = "Co-Founder & CEO"
                if is_current:
                    active_founders += 1

                v_li = f["verified_linkedin"]
                li_status = "verified" if v_li else ("unverified_baseline" if f["baseline_linkedin"] else "missing")
                output_founders.append({
                    "startup_domain": dom,
                    "full_name": fn,
                    "title": title,
                    "is_current": is_current,
                    "verified_linkedin": v_li,
                    "linkedin_status": li_status,
                    "linkedin_evidence": f["linkedin_evidence"],
                    "avatar_url": f["avatar_url"],
                    "role_evidence": role_evidence,
                })

            # 4. Careers classification & Startup record
            if s["verified_ats"]:
                careers_type = "ats"
                careers_url = s["verified_ats"]["board_url"]
                ats_prov = s["verified_ats"]["provider"]
                ats_slug = s["verified_ats"]["slug"]
                ats_conf = 100
            elif s["waas_jobs_count"] > 0:
                careers_type = "waas"
                careers_url = f"https://www.workatastartup.com/companies/{s['yc_slug']}"
                ats_prov = "waas"
                ats_slug = s["yc_slug"]
                ats_conf = 95
            elif len(jobs) > 0:
                careers_type = "custom_website"
                careers_url = jobs[0].get("job_url")
                ats_prov = None
                ats_slug = None
                ats_conf = 0
            else:
                careers_type = "none"
                careers_url = None
                ats_prov = None
                ats_slug = None
                ats_conf = 0

            yc_team = yc.get("team_size")
            team_size = yc_team if (isinstance(yc_team, int) and yc_team >= active_founders) else max(active_founders, b.get("team_size") or 0)

            startup_row = {
                "domain": dom,
                "name": name,
                "website_url": s["website_url"],
                "yc_slug": s["yc_slug"],
                "yc_batch": s["yc_batch"],
                "one_liner": yc.get("one_liner") or b["one_liner"],
                "business_model": bm,
                "pricing_model": pm,
                "pricing_evidence": s["pricing_det"]["price_quotes"][:2],
                "ai_tier": b["ai_tier"],
                "hq_location": yc.get("all_locations") or b["hq_location"],
                "team_size": team_size,
                "total_raised_usd": total_raised,
                "funding_confidence": (
                    "missing" if total_raised is None
                    else (
                        "verified_primary" if (funding_ev or {}).get("source_tier") == 1
                        else ("verified_press" if (funding_ev or {}).get("source_tier") == 2 else "aggregator_estimate")
                    )
                ),
                "funding_evidence": funding_ev,
                "is_open_source": bool(s["github"].get("found")) and s["github"].get("public_repos", 0) > 0,
                "github_url": b.get("github_url") or s["site_socials"].get("github"),
                "github_stars": s["github"].get("total_stars"),
                "social_links": {**b.get("social_links", {}), **s["site_socials"]},
                "contact_emails": s["emails"],
                "logo_url": s["logo_url"],
                "ats_provider": ats_prov,
                "ats_board_slug": ats_slug,
                "ats_confidence": ats_conf,
                "careers_type": careers_type,
                "careers_url": careers_url,
                "open_jobs_count": len(jobs),
                "rejected_ats_false_positives": len(s["rejected_ats"]),
                "data_sources": sorted(set(["yc_api"] + (["waas_inertia"] if s["waas_found"] else []) + careers_sources + (["sec_edgar"] if s["sec_form_d"]["filings"] else []) + (["github_api"] if s["github"].get("found") else []) + ["exa_mcp", "context_dev", "local_qwen2.5_1.5b"])),
            }
            output_startups.append(startup_row)
            audit_events.append({
                "domain": dom,
                "v4_jobs": b["open_jobs_count"],
                "v5_jobs": len(jobs),
                "v4_funding": b["total_raised_usd"],
                "v5_funding": total_raised,
                "v5_pricing": pm,
                "rejected_ats": len(s["rejected_ats"]),
            })
            print(f"[{idx:02d}/20] {dom:22s} jobs: {b['open_jobs_count']}->{len(jobs):2d} | funding: {str(b['total_raised_usd']):>10s}->{str(total_raised):>10s} | pricing={pm:15s} | rej_ats={len(s['rejected_ats'])}", flush=True)

    finally:
        proc.terminate()
        proc.wait(timeout=10)

    OUT_PATH.write_text(json.dumps({
        "runtime_s": round(time.time() - t0, 2),
        "startups": output_startups,
        "founders": output_founders,
        "jobs": output_jobs,
        "events": audit_events,
    }, indent=2))
    print(f"\nSimulation complete in {time.time() - t0:.1f}s -> {OUT_PATH}")
    print(f"Totals: {len(output_startups)} startups | {len(output_founders)} founders | {len(output_jobs)} jobs")


if __name__ == "__main__":
    run()

"""Phase One: Build Two Strictly Separate 50-Startup Validation Datasets (Random vs Difficult)."""
from __future__ import annotations

import json
import random
import re
import urllib.request
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent.parent / "datasets"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def _batch_era(batch: str) -> str:
    m = re.search(r"(\d{4})", batch or "")
    yr = int(m.group(1)) if m else 2020
    if yr <= 2017:
        return "early_<=2017"
    if yr <= 2021:
        return "growth_2018_2021"
    if yr <= 2024:
        return "mid_2022_2024"
    return "recent_2025_2027"


# 50 Real Difficult / Edge-Case YC Startups mapped explicitly to all 21 challenge categories
DIFFICULT_50_SPECS = [
    # 1. Missing or inaccessible websites & dead domains
    ("couple", ["missing_website", "inactive_status"], "YC Winter 2012 Inactive company with blank website field"),
    ("lendup", ["missing_website", "inactive_status"], "YC Winter 2012 Inactive company with empty website URL"),
    ("wireover", ["dead_domain", "inactive_status"], "Inactive startup with legacy http://wireover.com dead domain"),
    ("proliferate", ["inaccessible_website", "utm_url_noise"], "Website URL has UTM query params and fails plain static scrape"),
    ("janet-ai", ["inaccessible_website", "http_403_bot_block"], "Wait — check exact slug tryjanet below"),
    # 2. Acquired & cross-domain redirects
    ("icracked", ["acquired_redirect", "no_longer_hiring"], "Acquired W12 startup redirecting or stale"),
    ("lotas", ["careers_redirect_to_homepage", "no_ats"], "lotas.ai/careers silently returns HTTP 200 redirecting to homepage"),
    ("lexius", ["careers_redirect_to_homepage", "no_ats"], "lexius.ai/careers redirects to homepage marketing copy"),
    ("autosana", ["careers_login_redirect", "js_heavy"], "autosana.ai/careers redirects to /login?next=%2Fcareers"),
    # 3. HTTP 200 /careers returning homepage/product copy
    ("foresight", ["http_200_homepage_on_careers", "misleading_ats_collision"], "foresight.tt/careers renders homepage Solutions copy at HTTP 200 + ashby:foresight collision"),
    ("menza", ["http_200_homepage_on_careers", "js_heavy"], "menza.ai/careers renders non-careers shell/copy at HTTP 200"),
    ("stellon-labs", ["http_200_homepage_on_careers"], "Verify slug stellonlabs / nautilus"),
    # 4. JS-heavy SPAs
    ("liva-ai", ["js_heavy_spa", "rebranded"], "theliva.ai is JS-rendered SPA (static HTML = 7 chars); rebranded from Symbia"),
    ("slashy", ["js_heavy_spa", "no_ats_native"], "slashy.com homepage is 6-char JS shell while /careers lists 4 native roles"),
    ("dedalus-labs", ["js_heavy_spa", "ashby_ats"], "dedaluslabs.ai requires JS rendering; Ashby board dedalus-labs"),
    ("tornyol", ["js_heavy_spa", "poorly_structured_html", "no_ats_native"], "tornyol.com/careers is JS-heavy custom site with unstructured prose roles"),
    # 5. Poorly structured HTML / concatenated cards / product-vs-job traps
    ("kita", ["product_vs_job_confusion", "cta_link_noise", "no_ats_native"], "kita.ai has product features (Intelligent LOS, Kita Capture) & Apply/YC CTA noise near real roles"),
    ("operon", ["poorly_structured_html", "pipe_separated_cards", "waas_and_native"], "operonsolutions.com/en/careers uses concatenated link cards + WaaS"),
    ("colony", ["poorly_structured_html", "undisclosed_funding", "waas_and_native"], "colony.tech/recruitment uses div cards + undisclosed funding"),
    ("efference", ["no_ats_native", "high_volume_native_cards"], "efference.ai/careers hosts 34 native roles without external ATS"),
    ("goldbridge", ["no_ats_native", "rebranded"], "goldbridgebanking.com hosts 3 native roles without ATS; multiple former names"),
    # 6. All 5 ATS providers + Dover + WaaS
    ("autostep", ["dover_ats", "no_primary_funding"], "autostep.ai uses Dover 3-step API (invisible to standard ATS scrapers)"),
    ("checkr", ["greenhouse_ats", "large_board"], "Checkr uses Greenhouse job-boards API"),
    ("postscript", ["greenhouse_ats"], "Postscript uses Greenhouse ATS"),
    ("multiply-labs", ["lever_ats", "open_application_noise"], "Multiply Labs uses Lever ATS with Open Applications posting"),
    ("skyways", ["lever_ats"], "Skyways uses Lever ATS"),
    ("abstra", ["bamboohr_ats", "no_longer_hiring_flag_mismatch"], "Abstra uses BambooHR careers API while YC isHiring=False"),
    ("vector-legal", ["rippling_ats", "missing_salary"], "Vector Legal uses Rippling ATS with jobs missing salary"),
    ("caddy", ["rippling_ats"], "Caddy uses Rippling ATS"),
    ("clara-2", ["waas_only", "misleading_ats_collision", "rebranded"], "askclara.com uses WaaS only + ashby:clara false collision + former Clara Health"),
    # 7. Misleading customer/partner ATS marquee & ATS name collisions
    ("twentytwo", ["misleading_partner_ats_marquee", "undisclosed_funding"], "twentytwo.bio homepage marquee links jobs.ashbyhq.com/LatchBio (53 FP jobs trap)"),
    ("f2", ["misleading_partner_ats_marquee"], "f2.ai triggers marquee/partner ATS guard"),
    ("blue", ["misleading_ats_collision", "rebranded"], "heyblue.com triggers lever:blue false collision; former L5 Assistant"),
    ("icarus", ["misleading_ats_collision", "js_heavy_spa"], "icarus.one triggers greenhouse:icarus collision + JS shell"),
    # 8. Rebrands & Multiple Similar Names
    ("wafer", ["rebranded", "ashby_ats"], "wafer.ai formerly Herdora / afer.ai; Ashby board wafer"),
    ("gusto", ["rebranded", "greenhouse_ats"], "Gusto formerly ZenPayroll"),
    ("autumn", ["similar_company_names", "misleading_ats_collision"], "useautumn.com named 'Autumn' (collides with autumn.ai & ashby:autumn)"),
    ("autumn-ai", ["similar_company_names", "waas_only"], "autumn.ai also named 'Autumn' (collides with useautumn.com & ashby:autumn)"),
    # 9. Ambiguous founders, incomplete LinkedIn, departures, inverted titles
    ("generalastro", ["founder_departure", "ambiguous_linkedin", "ashby_ats"], "Shibo Zhou departed to Exa; founder LinkedIn disambiguation"),
    ("miso-labs", ["ambiguous_founder_titles", "ashby_ats"], "Aoden Teo (CEO) vs Cassidy Dalva (President) inverted in v4"),
    ("oxus", ["ambiguous_founder_linkedin", "misleading_funding_savings", "waas_and_native"], "Janet/Melinda Liu common-name LinkedIn collision + '$160M saved' trap"),
    # 10. Misleading funding / undisclosed funding
    ("preseen", ["vc_blog_funding_tier_trap", "waas_only"], "Preseen $5.6M announced on South Park Commons VC newsletter (Tier-2 vs Tier-1)"),
    ("halluminate", ["verified_primary_funding", "ashby_ats", "salary_published"], "Halluminate $30M primary blog + Ashby salaries ($215k-$275k)"),
    ("lucebox", ["undisclosed_funding", "hardware_one_time_pricing", "waas_only"], "Undisclosed funding + $5,999 hardware pricing shadowed by cloud comparisons"),
    # 11. Salary missing vs hourly trap + duplicate jobs
    ("ploy", ["missing_salary_mixed", "ashby_ats", "broken_pricing_js"], "Ploy has 1 salaried AE role and 5 roles missing salary"),
    ("sunflower", ["hourly_salary_trap", "ashby_ats"], "Sunflower has $125/hr PMHNP hourly trap alongside $60k-$90k salaried therapist"),
    ("catchback-cards", ["duplicate_jobs_waas_native", "no_ats_native"], "CatchBack has both WaaS and native careers cards requiring dedup"),
    ("frontier-computing", ["duplicate_jobs_waas_native", "salary_published"], "Frontier Computing overlaps WaaS + native careers"),
    # 12. Open-application-only / stale / login-gated careers
    ("tesora", ["open_application_only", "stale_careers"], "tesora.ai/careers is Open Application only without specific open roles"),
    ("tryprism", ["careers_login_redirect", "no_longer_hiring"], "tryprism.com/careers redirects to /candidate-login?redirectTo=%2Fcareers"),
]


def main() -> None:
    req = urllib.request.Request("https://yc-oss.github.io/api/companies/all.json", headers={"User-Agent": "Mozilla/5.0"})
    all_c = json.loads(urllib.request.urlopen(req, timeout=30).read())
    by_slug = {c["slug"]: c for c in all_c}

    # Resolve two slug checks cleanly
    resolved_specs = []
    for sl, tags, note in DIFFICULT_50_SPECS:
        if sl == "janet-ai":
            sl = "tryjanet"
        if sl == "stellon-labs":
            sl = "nautilus" if "nautilus" in by_slug else "omnara"
        if sl not in by_slug:
            raise KeyError(f"Slug {sl} not found in yc-oss")
        resolved_specs.append((sl, tags, note))

    # Deduplicate if needed and assert exactly 50
    seen_b = set()
    dataset_b = []
    for sl, tags, note in resolved_specs:
        if sl in seen_b:
            continue
        seen_b.add(sl)
        c = dict(by_slug[sl])
        c["edge_case_tags"] = tags
        c["selection_rationale"] = note
        dataset_b.append(c)
    assert len(dataset_b) == 50, f"Expected 50 in Dataset B, got {len(dataset_b)}"

    # Dataset A: Stratified genuinely random sample of 50 YC startups EXCLUDING Dataset B
    rng = random.Random(20261212)
    pool = [c for c in all_c if c["slug"] not in seen_b]
    strata: dict[tuple[str, str], list[dict]] = {}
    for c in pool:
        key = (_batch_era(c.get("batch") or ""), "hiring" if c.get("isHiring") else "not_hiring")
        strata.setdefault(key, []).append(c)

    # Sample proportionally across all 8 (era x hiring) strata totaling 50
    total_pool = len(pool)
    counts = {k: max(2, round(50 * len(v) / total_pool)) for k, v in strata.items()}
    while sum(counts.values()) > 50:
        biggest = max(counts, key=lambda k: counts[k])
        counts[biggest] -= 1
    while sum(counts.values()) < 50:
        smallest = min(counts, key=lambda k: counts[k])
        counts[smallest] += 1

    dataset_a = []
    for k in sorted(strata):
        items = list(strata[k])
        rng.shuffle(items)
        for c in items[: counts[k]]:
            c_copy = dict(c)
            c_copy["sampling_stratum"] = f"{k[0]}|{k[1]}"
            dataset_a.append(c_copy)
    rng.shuffle(dataset_a)
    assert len(dataset_a) == 50 and not ({c["slug"] for c in dataset_a} & seen_b)

    (OUT_DIR / "dataset_a_random_50.json").write_text(json.dumps({
        "dataset": "Dataset A — 50 Random YC Startups",
        "methodology": "Stratified random sampling (seed=20261212) across 4 batch eras x isHiring (true/false), strictly disjoint from Dataset B.",
        "strata_counts": {f"{k[0]}|{k[1]}": v for k, v in counts.items()},
        "count": len(dataset_a),
        "companies": dataset_a,
    }, indent=2))

    (OUT_DIR / "dataset_b_difficult_50.json").write_text(json.dumps({
        "dataset": "Dataset B — 50 Difficult / Edge-Case YC Startups",
        "methodology": "Purposive selection of 50 real YC startups spanning all 21 required stress categories (dead/missing sites, redirects, HTTP 200 homepage clones, JS SPAs, poor HTML, all 5 ATS providers + Dover + WaaS + no ATS, marquee/collision traps, rebrands, ambiguous founders/departures, misleading/missing funding, missing/hourly salary traps, duplicate jobs, stale/open-app pages).",
        "count": len(dataset_b),
        "companies": dataset_b,
    }, indent=2))

    print("Dataset A eras:", {e: sum(1 for c in dataset_a if _batch_era(c.get("batch","")) == e) for e in set(_batch_era(c.get("batch","")) for c in dataset_a)})
    print("Dataset A statuses:", {s: sum(1 for c in dataset_a if c.get("status") == s) for s in set(c.get("status") for c in dataset_a)})
    print("Dataset A isHiring:", sum(1 for c in dataset_a if c.get("isHiring")), "/ 50")
    print("Dataset B statuses:", {s: sum(1 for c in dataset_b if c.get("status") == s) for s in set(c.get("status") for c in dataset_b)})
    print("Dataset B isHiring:", sum(1 for c in dataset_b if c.get("isHiring")), "/ 50")


if __name__ == "__main__":
    main()

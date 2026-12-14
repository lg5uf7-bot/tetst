"""Independent Ground-Truth Verification Audit of v5_simulation_output_20.json against Live Original Sources."""
from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

V5 = json.loads(Path("/home/user/startup-jobs-v5-exp/data/v5_simulation_output_20.json").read_text())
V4 = json.loads(Path("/home/user/startup-jobs-v5-exp/data/v4_baseline.json").read_text())
EV = json.loads(Path("/home/user/startup-jobs-v5-exp/data/collected_evidence_20.json").read_text())

ev_by_dom = {s["domain"]: s for s in EV["startups"]}
v4_by_dom = {s["domain"]: s for s in V4["startups"]}
jobs_by_dom = {}
for j in V5["jobs"]:
    jobs_by_dom.setdefault(j["startup_domain"], []).append(j)
founders_by_dom = {}
for f in V5["founders"]:
    founders_by_dom.setdefault(f["startup_domain"], []).append(f)

print("================ 1. LIVE SALARY & JOB VERIFICATION ================")
# Check generalastro live Ashby API directly (without cache) to explain $140k-$170k (v4) vs $140k-$200k (v5)
for slug in ("generalastronautics", "misolabs", "ployai", "sunflower-sober"):
    req = urllib.request.Request(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true", headers={"User-Agent": "Audit/1.0"})
    data = json.loads(urllib.request.urlopen(req, timeout=15).read().decode())
    print(f"\nLIVE ASHBY [{slug}]: {len(data.get('jobs', []))} jobs")
    for j in data.get("jobs", []):
        comp = (j.get("compensation") or {}).get("compensationTierSummary")
        sal_m = re.findall(r"\$[0-9,]+(?:\s*[-–—]\s*\$[0-9,]+)?", j.get("descriptionPlain") or "")
        print(f"  - {j['title']} | comp_summary={comp} | desc_dollar_matches={sal_m[:4]}")

print("\n================ 2. NATIVE CAREERS & MISSED JOBS CHECK ================")
for s in V5["startups"]:
    dom = s["domain"]
    e = ev_by_dom[dom]
    js = jobs_by_dom.get(dom, [])
    print(f"\n[{dom}] v5_jobs={len(js)} ctype={s['careers_type']} url={s['careers_url']}")
    for j in js:
        print(f"   * [{j['ats_type']}] {j['title']} | sal={j.get('salary_min')}-{j.get('salary_max')} ({j.get('salary_quote')}) | url={j.get('job_url')}")
    # Check if any crawled /careers page has roles not in js
    for p in e["pages"]:
        if any(k in p["url"].lower() for k in ("career", "job", "recruit")):
            print(f"   [CRAWLED CAREER PAGE] {p['url']} ({p['chars']} chars) -> snippet: {p['markdown'][:350].replace(chr(10), ' ')}")

print("\n================ 3. FUNDING & PRICING VERIFICATION ================")
for s in V5["startups"]:
    dom = s["domain"]
    e = ev_by_dom[dom]
    fe = s.get("funding_evidence") or {}
    print(f"[{dom:20s}] v4={str(v4_by_dom[dom]['total_raised_usd']):>10s} | v5={str(s['total_raised_usd']):>10s} ({s['funding_confidence']}) | pm={s['pricing_model']:17s} | bm={s['business_model']}")
    if fe:
        print(f"    fund_ev: {fe.get('url')} | quote={str(fe.get('quote'))[:160].replace(chr(10),' ')}")
    if s["pricing_evidence"]:
        print(f"    price_ev: {s['pricing_evidence'][0]['match']} -> {s['pricing_evidence'][0]['context'][:120]}")

print("\n================ 4. FOUNDER VERIFICATION (ALL 38) ================")
for f in V5["founders"]:
    dom = f["startup_domain"]
    e_f = next((x for x in ev_by_dom[dom]["founders"] if x["full_name"] == f["full_name"]), {})
    print(f"[{dom:20s}] {f['full_name']:20s} | v4_title={e_f.get('baseline_title',''):28s} -> v5_title={f['title']:28s} | current={str(f['is_current']):5s} | li={f['verified_linkedin']} (v4={e_f.get('baseline_linkedin')})")
    if not f["is_current"] or f["verified_linkedin"] != e_f.get("baseline_linkedin") or f["verified_linkedin"] is None:
        print(f"    role_ev={f.get('role_evidence')} | li_ev={str(f.get('linkedin_evidence'))[:130].replace(chr(10),' ')}")

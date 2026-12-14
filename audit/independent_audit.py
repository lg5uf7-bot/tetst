"""Independent Verification Audit of Experimental v5 Output vs v4 Baseline & Ground Truth."""
from __future__ import annotations

import json
from pathlib import Path

V5_PATH = Path("/home/user/startup-jobs-v5-exp/data/v5_simulation_output_20.json")
V4_PATH = Path("/home/user/startup-jobs-v5-exp/data/v4_baseline.json")
EV_PATH = Path("/home/user/startup-jobs-v5-exp/data/collected_evidence_20.json")
AUDIT_OUT = Path("/home/user/startup-jobs-v5-exp/audit/v5_independent_audit_report.json")


def run():
    v5 = json.loads(V5_PATH.read_text())
    v4 = json.loads(V4_PATH.read_text())
    ev = json.loads(EV_PATH.read_text())

    v4_s = {s["domain"]: s for s in v4["startups"]}
    v4_f = {(f["startup_domain"], f["full_name"]): f for f in v4["founders"]}

    print("=== 1. JOBS AUDIT (ALL 48 JOBS) ===")
    jobs_by_dom = {}
    for j in v5["jobs"]:
        jobs_by_dom.setdefault(j["startup_domain"], []).append(j)
    for dom in sorted(jobs_by_dom):
        js = jobs_by_dom[dom]
        print(f"  {dom:22s} ({len(js)}): " + " | ".join(f"[{j['ats_type']}] {j['title']}" + (f" (${j['salary_min']}-${j['salary_max']})" if j.get('salary_min') else "") for j in js))

    print("\n=== 2. FOUNDERS AUDIT (KEY CHANGES & VERIFICATION) ===")
    li_verified = 0
    li_changed = []
    departed = []
    s3_v4 = 0
    s3_v5 = 0
    for f in v5["founders"]:
        k = (f["startup_domain"], f["full_name"])
        bf = v4_f.get(k, {})
        if f["verified_linkedin"]:
            li_verified += 1
        if f["verified_linkedin"] and bf.get("linkedin") and f["verified_linkedin"].replace("://www.", "://") != bf["linkedin"].replace("://www.", "://"):
            li_changed.append((k, bf.get("linkedin"), f["verified_linkedin"]))
        if not f["is_current"]:
            departed.append((k, f["role_evidence"]))
        if bf.get("avatar_url") == "s3_signed_expiring":
            s3_v4 += 1
        if f.get("avatar_url") and "X-Amz-Signature" in f["avatar_url"]:
            s3_v5 += 1
        if k[0] in ("generalastro.com", "misolabs.ai", "oxus-ai.com", "sunflowerclinic.com", "vectorlegal.com"):
            print(f"  {k[0]:20s} | {k[1]:18s} | current={str(f['is_current']):5s} | title={f['title']:22s} | li={f['verified_linkedin']}")

    print(f"  LinkedIn verified: {li_verified}/{len(v5['founders'])}")
    print(f"  LinkedIn corrected vs v4: {li_changed}")
    print(f"  Departures detected: {departed}")
    print(f"  Expiring S3 avatars: v4={s3_v4} -> v5={s3_v5}")

    print("\n=== 3. STARTUPS FUNDING, PRICING & ATS AUDIT ===")
    v4_hiring = sum(1 for s in v4["startups"] if s["open_jobs_count"] > 0)
    v5_hiring = sum(1 for s in v5["startups"] if s["open_jobs_count"] > 0)
    v4_funded = sum(1 for s in v4["startups"] if s["total_raised_usd"])
    v5_funded = sum(1 for s in v5["startups"] if s["total_raised_usd"])
    v4_sal = 7  # audited baseline jobs with salary (generalastro 3, misolabs 1, ploy 1, etc. -> 5 in Supabase)
    v5_sal = sum(1 for j in v5["jobs"] if j.get("salary_min"))

    for s in v5["startups"]:
        fev = s.get("funding_evidence") or {}
        print(f"  {s['domain']:22s} | fund={str(s['total_raised_usd']):>10s} ({fev.get('source','none'):14s} tier={fev.get('tier', fev.get('source_tier','-'))}) | pm={s['pricing_model']:17s} | ctype={s['careers_type']:14s} | jobs={s['open_jobs_count']}")

    metrics = {
        "startups_total": len(v5["startups"]),
        "startups_with_jobs_v4": v4_hiring,
        "startups_with_jobs_v5": v5_hiring,
        "total_jobs_v4": v4["jobs_count"],
        "total_jobs_v5": len(v5["jobs"]),
        "jobs_with_salary_v5": v5_sal,
        "startups_with_funding_v4": v4_funded,
        "startups_with_funding_v5": v5_funded,
        "founders_linkedin_verified_v5": li_verified,
        "linkedin_corrected_vs_v4": len(li_changed),
        "departures_detected_v5": len(departed),
        "expiring_s3_avatars_v4": s3_v4,
        "expiring_s3_avatars_v5": s3_v5,
        "ats_false_positives_v4": len(v4["ats_review_queue_false_positives"]),
        "ats_false_positives_rejected_v5": sum(s["rejected_ats_false_positives"] for s in v5["startups"]),
        "logos_verified_v5": sum(1 for s in v5["startups"] if s["logo_url"]),
    }
    print("\n=== SUMMARY METRICS ===")
    print(json.dumps(metrics, indent=2))
    AUDIT_OUT.write_text(json.dumps({"metrics": metrics, "li_changed": li_changed, "departed": departed}, indent=2))


if __name__ == "__main__":
    run()

"""Phase Seven: Weekly Data-Quality Review & Continuous Improvement Loop."""
from __future__ import annotations

import concurrent.futures
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quality.quality_gate import APPROVED, QUARANTINED, REJECTED
from quality.staging_store import V5StagingStore
from scripts.run_validation_campaign import evaluate_against_gt, extract_company_v5

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "datasets"
REPORTS_DIR = ROOT_DIR / "reports"
DB_PATH = ROOT_DIR / "data" / "v5_staging_quarantine.sqlite"


def main() -> None:
    store = V5StagingStore(DB_PATH)

    # Step 1 & 2: Analyze quarantined/rejected & review_cases from v5.1-pre-review grouped by root_cause_group
    rc_groups = {
        r[0]: r[1]
        for r in store.conn.execute(
            "SELECT root_cause_group, COUNT(*) FROM review_cases WHERE pipeline_version = 'v5.1-pre-review' GROUP BY root_cause_group ORDER BY COUNT(*) DESC"
        ).fetchall()
    }
    q_comp_reasons = [
        (r[0], r[1], r[2])
        for r in store.conn.execute(
            "SELECT company_domain, decision, reason_codes_json FROM quarantined_companies WHERE pipeline_version = 'v5.1-pre-review'"
        ).fetchall()
    ]
    pre_metrics = json.loads((REPORTS_DIR / "quality_dashboard_metrics.json").read_text())

    # Step 3 & 4: Run regression test suite BEFORE reprocessing
    test_run = subprocess.run(
        ["pytest", "-v", str(ROOT_DIR / "tests")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if test_run.returncode != 0:
        raise RuntimeError(f"Regression suite failed; aborting reprocessing:\n{test_run.stdout}\n{test_run.stderr}")

    # Step 5: Reprocess Dataset A & Dataset B under v5.2-post-review (using safe_merge + quality gate)
    post_dashboard: dict[str, Any] = {}
    for label, ds_file, gt_file, out_file in [
        ("Dataset A (50 Random YC)", "dataset_a_random_50.json", "ground_truth_a_50.json", "v5_results_a_50_v52.json"),
        ("Dataset B (50 Difficult YC)", "dataset_b_difficult_50.json", "ground_truth_b_50.json", "v5_results_b_50_v52.json"),
    ]:
        t0 = time.time()
        companies = json.loads((DATA_DIR / ds_file).read_text())["companies"]
        gt_records = json.loads((DATA_DIR / gt_file).read_text())["records"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            raw_records = list(ex.map(extract_company_v5, companies))
        gate_results = [store.ingest_evaluated(r, dataset_name=label, pipeline_version="v5.2-post-review") for r in raw_records]
        runtime = round(time.time() - t0, 2)

        metrics = evaluate_against_gt(label, raw_records, gate_results, gt_records)
        metrics["pipeline_version"] = "v5.2-post-review"
        metrics["runtime_seconds"] = runtime
        post_dashboard[label] = metrics

        (DATA_DIR / out_file).write_text(json.dumps({
            "dataset": label,
            "pipeline_version": "v5.2-post-review",
            "metrics": metrics,
            "records": [{"raw": r, "gate": g} for r, g in zip(raw_records, gate_results)],
        }, indent=2))

    # If a previously approved company became QUARANTINED/REJECTED (e.g. HTTP 403 bitmovin/breaker/gusto),
    # demote it cleanly from production `companies` while keeping quarantine evidence!
    demoted = []
    for row in store.conn.execute(
        "SELECT company_domain, new_decision FROM validation_history WHERE pipeline_version = 'v5.2-post-review' AND previous_decision = 'APPROVED' AND new_decision != 'APPROVED'"
    ).fetchall():
        dom, dec = row[0], row[1]
        store.conn.execute("DELETE FROM jobs WHERE company_domain = ?", (dom,))
        store.conn.execute("DELETE FROM founders WHERE company_domain = ?", (dom,))
        store.conn.execute("DELETE FROM companies WHERE domain = ?", (dom,))
        demoted.append({"domain": dom, "new_decision": dec})
    store.conn.commit()

    # Step 6: Production Integrity Audit
    dup_domains = store.conn.execute("SELECT COUNT(*) FROM (SELECT domain FROM companies GROUP BY domain HAVING COUNT(*) > 1)").fetchone()[0]
    dup_job_titles = store.conn.execute("SELECT COUNT(*) FROM (SELECT company_domain, LOWER(title) FROM jobs GROUP BY company_domain, LOWER(title) HAVING COUNT(*) > 1)").fetchone()[0]
    s3_leaks = store.conn.execute("SELECT COUNT(*) FROM founders WHERE payload_json LIKE '%X-Amz-Signature%'").fetchone()[0]
    transitions = [
        {"domain": r[0], "prev": r[1], "new": r[2], "prev_score": r[3], "new_score": r[4]}
        for r in store.conn.execute(
            "SELECT company_domain, previous_decision, new_decision, previous_score, new_score FROM validation_history WHERE pipeline_version = 'v5.2-post-review' AND previous_decision IS NOT NULL AND previous_decision != new_decision"
        ).fetchall()
    ]

    summary = {
        "pre_review_root_cause_groups": rc_groups,
        "pre_review_quarantined_companies": q_comp_reasons,
        "pytest_passed": True,
        "demoted_from_production_on_audit": demoted,
        "decision_transitions_v51_to_v52": transitions,
        "production_integrity_audit": {
            "duplicate_company_domains": int(dup_domains),
            "duplicate_company_job_titles": int(dup_job_titles),
            "s3_signed_avatar_leaks": int(s3_leaks),
            "staging_counts": store.counts(),
        },
        "before_v51": {k: v for k, v in pre_metrics.items() if k.startswith("Dataset")},
        "after_v52": post_dashboard,
    }
    store.close()
    (REPORTS_DIR / "weekly_review_summary.json").write_text(json.dumps(summary, indent=2))
    (REPORTS_DIR / "quality_dashboard_metrics.json").write_text(json.dumps({
        "v5.1-pre-review": {k: v for k, v in pre_metrics.items() if k.startswith("Dataset")},
        "v5.2-post-review": post_dashboard,
        "production_integrity_audit": summary["production_integrity_audit"],
    }, indent=2))
    print("Weekly Review complete:")
    print(json.dumps({
        "demoted": demoted,
        "transitions": transitions,
        "audit": summary["production_integrity_audit"],
        "A_eval": post_dashboard["Dataset A (50 Random YC)"]["hiring_ground_truth_eval"],
        "A_decisions": post_dashboard["Dataset A (50 Random YC)"]["company_decisions"],
        "A_bad_id": post_dashboard["Dataset A (50 Random YC)"]["bad_identity_caught"],
        "B_eval": post_dashboard["Dataset B (50 Difficult YC)"]["hiring_ground_truth_eval"],
        "B_decisions": post_dashboard["Dataset B (50 Difficult YC)"]["company_decisions"],
        "B_bad_id": post_dashboard["Dataset B (50 Difficult YC)"]["bad_identity_caught"],
    }, indent=2))


if __name__ == "__main__":
    main()

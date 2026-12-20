"""Seam tests for Automated Accuracy vs Coverage, ATS expansion, Closed-Job Lifecycle, Founder Identity, Incremental Update System, Cost, and Slim .zip Bundle."""
import asyncio
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from src.db.supabase_client import compute_closed_job_updates, next_ats_poll_hours
from src.evaluation.metrics import compute_classification_metrics, evaluate_automated_benchmark
from src.models_client.hf_spaces import SpecialistModelClient
from src.normalizers.ats import detect_ats_from_links
from src.normalizers.founders import merge_founders
from src.pipeline import process_startup, select_due_cohort
from src.reporting.notify import export_run_zip_bundle, format_run_summary_markdown
from src.schemas import CostBreakdown, JobRecord, RunReport, StartupRecord


def test_accuracy_vs_coverage_exposes_15pct_error_even_at_100pct_coverage():
    y_true = ["engineering"] * 10 + ["gtm_sales"] * 10
    y_pred = ["engineering"] * 8 + ["gtm_sales", "gtm_sales"] + ["gtm_sales"] * 9 + ["engineering"]
    m = compute_classification_metrics("role_family", y_true, y_pred)
    assert m.coverage_pct == 100.0
    assert m.accuracy == 0.85
    assert m.f1 < 0.86


def test_automated_benchmark_passes_high_f1_without_human_audit():
    res = evaluate_automated_benchmark()
    assert res["role_family"].f1 >= 0.95
    assert res["seniority"].f1 >= 0.95
    assert res["workplace_type"].f1 >= 0.95


def test_workday_pinpoint_successfactors_detection():
    assert detect_ats_from_links(["https://stripe.wd5.myworkdayjobs.com/en-US/External/job/123"], "") == ("workday", "stripe.wd5.myworkdayjobs.com/en-US/External")
    assert detect_ats_from_links(["https://acme.pinpointhq.com/postings/42"], "") == ("pinpoint", "acme")
    assert detect_ats_from_links(["https://career4.successfactors.com/career?company=sapdemo"], "") == ("successfactors", "sapdemo")


def test_closed_job_detection_uses_two_missed_runs_before_closing():
    existing = [
        {"global_id": "ashby:co:1", "missed_runs_count": 0},
        {"global_id": "ashby:co:2", "missed_runs_count": 1},
        {"global_id": "ashby:co:3", "missed_runs_count": 0},
    ]
    updates, closed_cnt = compute_closed_job_updates(existing, active_global_ids={"ashby:co:3"}, missed_threshold=2)
    assert closed_cnt == 1
    by_id = {u["global_id"]: u for u in updates}
    assert "ashby:co:3" not in by_id
    assert by_id["ashby:co:1"]["missed_runs_count"] == 1 and "status" not in by_id["ashby:co:1"]
    assert by_id["ashby:co:2"]["missed_runs_count"] == 2 and by_id["ashby:co:2"]["status"] == "closed"


def test_founder_identity_resolution_never_merges_conflicting_linkedin_profiles():
    founders = merge_founders(
        domain="acme.ai",
        company_name="Acme",
        yigi_founders=[{"name": "John Smith", "role": "CEO", "linkedin": "https://linkedin.com/in/john-smith-a"}],
        waas_founders=[{"name": "John Smith", "bio": "Second John Smith", "linkedin": "https://linkedin.com/in/john-smith-b"}],
    )
    assert len(founders) == 2
    assert {f.name_key for f in founders} == {"john-smith", "john-smith-2"}
    assert [f for f in founders if f.name_key == "john-smith-2"][0].classification_route == "review"


def test_select_due_cohort_avoids_starvation_and_adaptive_cadence():
    now = datetime.now(timezone.utc)
    future = (now + timedelta(days=3)).isoformat()
    past = (now - timedelta(hours=2)).isoformat()
    candidates = [
        {"name": "FreshCo", "website": "https://fresh.ai", "isHiring": True},
        {"name": "DueCo", "website": "https://due.ai", "isHiring": True},
        {"name": "NewCo", "website": "https://new.ai", "isHiring": True},
    ]
    existing = {
        "fresh.ai": {"next_due_at": future, "ats_next_due_at": future},
        "due.ai": {"next_due_at": future, "ats_next_due_at": past},
    }
    cohort, fresh_skipped = select_due_cohort(candidates, existing, limit=2, now_iso=now.isoformat())
    assert fresh_skipped == 1
    assert [c["name"] for c in cohort] == ["NewCo", "DueCo"]
    assert next_ats_poll_hours("parked", None, 0) == 720
    assert next_ats_poll_hours("active", "ashby", 5) == 12
    assert next_ats_poll_hours("active", None, 0) == 72


def test_incremental_freshness_skips_when_not_due_and_ats_only_patch_preserves_startup():
    now = datetime.now(timezone.utc)
    future = (now + timedelta(days=2)).isoformat()
    past = (now - timedelta(hours=1)).isoformat()
    rep = RunReport(workflow_name="skip_test")

    async def _run_skip():
        async with httpx.AsyncClient() as c:
            return await process_startup(
                c,
                {"name": "Acme", "website": "https://acme.ai", "slug": "acme"},
                {}, {}, SpecialistModelClient(), rep,
                existing_startup={"domain": "acme.ai", "next_due_at": future, "ats_next_due_at": future},
                use_search=False, use_secondary_apis=False,
            )

    s, p, ch, unch, fs = asyncio.run(_run_skip())
    assert s is None and p is None and ch == [] and unch == [] and fs == []
    assert rep.startups_skipped_fresh == 1

    # Now test web_due=False, ats_due=True -> emits ats_only_patch (never overwrites full startup)
    async def _run_ats_only():
        async with httpx.AsyncClient() as c:
            return await process_startup(
                c,
                {"name": "Acme", "website": "https://acme.ai", "slug": "acme"},
                {}, {}, SpecialistModelClient(), rep,
                existing_startup={"domain": "acme.ai", "next_due_at": future, "ats_next_due_at": past, "liveness_status": "parked"},
                use_search=False, use_secondary_apis=False,
            )

    s2, p2, _, _, fs2 = asyncio.run(_run_ats_only())
    assert s2 is None and p2 is not None and p2["liveness_status"] == "parked" and fs2 == []


def test_slim_zip_bundle_excludes_entity_jsons_and_includes_diagnostics(tmp_path: Path):
    s = StartupRecord(domain="acme.ai", name="Acme", website_url="https://acme.ai")
    j = JobRecord(global_id="ashby:acme:1", startup_domain="acme.ai", ats_type="ashby", ats_slug="acme", ats_id="1", url="https://jobs.ashbyhq.com/acme/1", apply_url="https://jobs.ashbyhq.com/acme/1", title="Engineer")
    rep = RunReport(
        workflow_name="v6_prod",
        status="success",
        startups_total=1,
        startups_gained=1,
        jobs_total=1,
        jobs_gained=1,
        jobs_closed_detected=2,
        accuracy_metrics=evaluate_automated_benchmark([j]),
        cost=CostBreakdown(jevos_calls=5, gliner_batches=2, jina_calls=3, tavily_calls=1, tinyfish_calls=1, estimated_cost_usd=0.0012),
    )
    zpath = export_run_zip_bundle(rep, [s], [j], [], out_dir=tmp_path)
    assert Path(zpath).exists()
    with zipfile.ZipFile(zpath) as zf:
        assert set(zf.namelist()) == {
            "SUMMARY.md",
            "api_and_llm_status.json",
            "gains_and_misses.json",
            "report.json",
        }
    md = format_run_summary_markdown(rep)
    assert "Precision" in md and "F1-Score" in md and "$0.0012" in md and "tinyfish=1" in md

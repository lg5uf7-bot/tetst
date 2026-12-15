"""Tests for Supabase V5.4 sync/dedup, System 2 hydration, full-run zip archive, and 1-message Telegram summary."""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from archive.audit_archiver import archive_company_record, create_run_full_archive_zip
from archive.telegram_reviewer import TelegramReviewer
from pipeline.supabase_sync import (
    SupabaseREST,
    get_seen_keys_from_supabase,
    hydrate_sqlite_from_supabase,
    map_approved_to_supabase,
    push_system1_to_supabase,
)
from quality.quality_gate import evaluate_company_record
from quality.staging_store import V5StagingStore


def test_map_approved_to_supabase_exact_schema():
    raw = {
        "startup": {
            "domain": "acmeai.dev",
            "name": "Acme AI",
            "website_url": "https://acmeai.dev",
            "yc_slug": "acme-ai",
            "yc_batch": "W26",
            "one_liner": "AI dev platform",
            "industry": "Developer Tools",
            "operational_status": "Active",
            "pricing_model": "usage_based",
            "verified_ats": {"provider": "ashby", "slug": "acmeai"},
            "total_raised_usd": 3500000,
            "funding_confidence": "verified_press",
            "funding_tier": 2,
            "funding_url": "https://techcrunch.com/acme-ai",
            "home_http_code": 200,
            "home_final_url": "https://acmeai.dev",
            "home_provider": "direct_http",
            "home_chars": 2500,
            "pages_meta": [{"url": "https://acmeai.dev", "http_code": 200, "provider": "direct_http", "chars": 2500}],
        },
        "jobs": [
            {
                "global_id": "ashby:job-1",
                "title": "Senior Backend Engineer",
                "ats_type": "ashby",
                "ats_slug": "acmeai",
                "ats_id": "job-1",
                "job_url": "https://jobs.ashbyhq.com/acmeai/job-1",
                "location": "Remote",
                "salary_min": 180000,
                "salary_max": 220000,
                "salary_currency": "USD",
            }
        ],
        "founders": [
            {
                "full_name": "Jane Doe",
                "title": "Co-Founder & CEO",
                "is_current": True,
                "linkedin_url": "https://www.linkedin.com/in/janedoe",
                "linkedin_status": "verified",
            }
        ],
    }
    gate = evaluate_company_record(raw, dataset_name="unit", pipeline_version="v5.4")
    assert gate["decision"] == "APPROVED"

    sr, jr, fr, sn = map_approved_to_supabase(gate, raw)
    assert sr is not None
    assert sr["domain"] == "acmeai.dev"
    assert sr["ats_board_slug"] == "acmeai"
    assert sr["liveness_status"] == "alive"
    assert sr["funding_stage"] == "Seed"
    assert len(jr) == 1
    assert jr[0]["global_id"] == "ashby:job-1"
    assert jr[0]["startup_domain"] == "acmeai.dev"
    assert len(fr) == 1
    assert fr[0]["name_key"] == "jane doe"
    assert fr[0]["role_type"] == "founder_and_ceo"
    assert fr[0]["social_links"]["linkedin"] == "https://www.linkedin.com/in/janedoe"
    assert sn["entity_id"] == "acmeai.dev"


def test_map_approved_no_null_on_not_null_columns():
    """Guard against PostgreSQL 23502 NOT NULL errors when ATS/industry/role fields are missing."""
    raw = {
        "startup": {
            "domain": "fractional.app",
            "name": "Fractional",
            "website_url": "https://fractional.app",
            "yc_slug": "fractional",
            "yc_batch": "Winter 2021",
            "one_liner": "The place where motivated investors invest together",
            "industry": "",
            "operational_status": "Active",
            "home_http_code": 200,
            "home_final_url": "https://fractional.app",
            "home_provider": "direct_http",
            "home_chars": 2000,
            "pages_meta": [{"url": "https://fractional.app", "http_code": 200, "provider": "direct_http", "chars": 2000}],
        },
        "jobs": [
            {
                "title": "Software Engineer",
                "ats_type": "native_website",
                "job_url": "https://fractional.app/careers/swe",
            }
        ],
        "founders": [{"full_name": "Carlos Founder", "title": "Co-Founder"}],
    }
    gate = evaluate_company_record(raw, dataset_name="unit", pipeline_version="v5.4")
    sr, jr, fr, sn = map_approved_to_supabase(gate, raw)
    for k in ("domain", "name", "website_url", "primary_category", "ats_confidence", "careers_type", "liveness_status", "open_jobs_count", "data_sources", "content_hash", "last_verified_at", "next_due_at", "ats_next_due_at", "updated_at"):
        assert sr[k] is not None, f"startups.{k} must not be None"
    assert sr["primary_category"] == "EnterpriseSaaS"
    assert sr["ats_confidence"] == 0

    j = jr[0]
    for k in ("global_id", "startup_domain", "ats_type", "ats_slug", "ats_id", "url", "apply_url", "title", "role_family", "seniority", "workplace_type", "is_remote", "offers_equity", "data_sources", "content_hash", "status", "missed_runs_count"):
        assert j[k] is not None, f"jobs.{k} must not be None"
    assert j["ats_slug"] == "fractional.app"


def test_map_approved_rich_enrichment_fields():
    raw = {
        "startup": {
            "domain": "hitpayapp.com",
            "name": "HitPay",
            "website_url": "https://www.hitpayapp.com",
            "yc_slug": "hitpay",
            "yc_batch": "Summer 2021",
            "one_liner": "Full-stack AI payments infrastructure for APAC",
            "description": "HitPay is a full-stack payments infrastructure platform for growing businesses in APAC. Regulated across six markets.",
            "industry": "Fintech",
            "sub_categories": ["Payments"],
            "smart_tags": ["Fintech", "Payments", "B2B"],
            "team_size": 42,
            "year_founded": 2021,
            "hq_location": "Singapore, Singapore",
            "is_open_source": True,
            "github_url": "https://github.com/hitpay",
            "social_links": {"github": "https://github.com/hitpay", "x": "https://x.com/hitpay"},
            "contact_emails": ["hello@hitpayapp.com"],
            "operational_status": "Active",
            "home_http_code": 200,
            "home_final_url": "https://www.hitpayapp.com",
            "home_provider": "direct_http",
            "home_chars": 2400,
            "pages_meta": [{"url": "https://www.hitpayapp.com", "http_code": 200, "provider": "direct_http", "chars": 2400}],
        },
        "jobs": [
            {
                "global_id": "ashby:hp-1",
                "title": "Senior Python Engineer",
                "ats_type": "ashby",
                "ats_slug": "hitpay",
                "job_url": "https://jobs.ashbyhq.com/hitpay/hp-1",
                "location": "Singapore",
                "employment_type": "full_time",
                "required_skills": ["Python", "SQL"],
                "country_iso": "SG",
                "region": "APAC",
                "salary_min": 140000,
                "salary_max": 180000,
                "salary_quote": "$140K – $180K",
                "offers_equity": True,
            }
        ],
        "founders": [
            {
                "full_name": "Aditya Haripurkar",
                "title": "Co-Founder & CEO",
                "linkedin_url": "https://www.linkedin.com/in/aditya",
                "linkedin_status": "verified",
                "twitter_url": "https://x.com/aditya",
                "bio": "Previously built payments at Stripe.",
                "evidence_url": "https://www.workatastartup.com/companies/hitpay",
            }
        ],
    }
    gate = evaluate_company_record(raw, dataset_name="unit", pipeline_version="v5.4")
    sr, jr, fr, _ = map_approved_to_supabase(gate, raw)
    assert sr["description"].startswith("HitPay is a full-stack")
    assert sr["sub_categories"] == ["Payments"]
    assert "Fintech" in sr["smart_tags"]
    assert sr["team_size"] == 42
    assert sr["year_founded"] == 2021
    assert sr["country"] == "Singapore"
    assert sr["github_url"] == "https://github.com/hitpay"
    assert sr["contact_emails"] == ["hello@hitpayapp.com"]
    assert sr["business_model"] == "Fintech"
    assert jr[0]["required_skills"] == ["Python", "SQL"]
    assert jr[0]["country_iso"] == "SG"
    assert jr[0]["region"] == "APAC"
    assert jr[0]["offers_equity"] is True
    assert fr[0]["bio"] == "Previously built payments at Stripe."
    assert fr[0]["headline"] == "Co-Founder & CEO at HitPay"
    assert fr[0]["location"] == "Singapore, Singapore"
    assert fr[0]["social_links"]["x"] == "https://x.com/aditya"


def test_country_region_and_founder_bio_signals():
    from extractors.deterministic import extract_founder_bio_signals, infer_country_region

    assert infer_country_region("Denver, CO") == ("US", "North America")
    assert infer_country_region("London, UK") == ("GB", "Europe")
    past, edu = extract_founder_bio_signals("Previously at Stripe and ex-Google. Studied CS at Stanford and MIT.")
    assert "Stripe" in past and "Google" in past
    assert "Stanford" in edu and "MIT" in edu


def test_supabase_seen_keys_and_system1_push(tmp_path: Path):
    calls: list[tuple[str, str, dict | list | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/startups"):
            return httpx.Response(200, json=[{"domain": "already.io", "yc_slug": "already-co"}])
        if request.method == "GET" and path.endswith("/github_action_runs"):
            return httpx.Response(
                200,
                json=[{"run_report": {"processed_domains": ["quar.io"], "processed_slugs": ["quar-co"]}}],
            )
        body = json.loads(request.content.decode()) if request.content else None
        calls.append((request.method, path, body))
        if request.method == "POST" and path.endswith("/github_action_runs"):
            return httpx.Response(201, json=[{"id": "run-uuid-1"}])
        return httpx.Response(201, json=[])

    sb = SupabaseREST(url="https://mock.supabase.co", service_key="sb_secret_test")
    sb.client = httpx.Client(transport=httpx.MockTransport(handler))

    domains, slugs = get_seen_keys_from_supabase(sb)
    assert "already.io" in domains and "quar.io" in domains
    assert "already-co" in slugs and "quar-co" in slugs

    raw_ok = {
        "startup": {
            "domain": "freshco.ai",
            "name": "FreshCo",
            "website_url": "https://freshco.ai",
            "yc_slug": "freshco",
            "yc_batch": "S26",
            "operational_status": "Active",
            "home_http_code": 200,
            "home_final_url": "https://freshco.ai",
            "home_provider": "direct_http",
            "home_chars": 1500,
            "pages_meta": [{"url": "https://freshco.ai", "http_code": 200, "provider": "direct_http", "chars": 1500}],
        },
        "jobs": [],
        "founders": [{"full_name": "Alex Kim", "title": "Co-Founder"}],
    }
    raw_bad = {
        "startup": {
            "domain": "deadco.ai",
            "name": "DeadCo",
            "website_url": "https://deadco.ai",
            "yc_slug": "deadco",
            "operational_status": "Inactive",
            "home_http_code": 404,
            "home_final_url": "https://deadco.ai",
            "home_provider": "direct_http",
            "home_chars": 0,
            "pages_meta": [],
        },
        "jobs": [],
        "founders": [],
    }
    res = push_system1_to_supabase(
        sb,
        [
            {"raw": raw_ok, "gate": evaluate_company_record(raw_ok, dataset_name="t", pipeline_version="v5.4")},
            {"raw": raw_bad, "gate": evaluate_company_record(raw_bad, dataset_name="t", pipeline_version="v5.4")},
        ],
        run_id="daily_v5_test",
        started_ts=1.0,
        summary={"total_processed": 2, "approved": 1},
    )
    assert res["ok"] is True
    assert res["startups_synced"] == 1
    assert res["founders_synced"] == 1
    patch_calls = [c for c in calls if c[0] == "PATCH" and c[1].endswith("/github_action_runs")]
    assert len(patch_calls) == 1
    rr = patch_calls[0][2]["run_report"]
    assert set(rr["processed_domains"]) == {"freshco.ai", "deadco.ai"}
    assert set(rr["processed_slugs"]) == {"freshco", "deadco"}
    sb.close()


def test_hydrate_sqlite_from_supabase_roundtrip(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/startups"):
            return httpx.Response(200, json=[{
                "domain": "hydrate.dev",
                "name": "Hydrate",
                "website_url": "https://hydrate.dev",
                "yc_slug": "hydrate",
                "yc_batch": "W26",
                "one_liner": "Test",
                "pricing_model": "usage_based",
                "hq_location": "SF",
                "ats_provider": "ashby",
                "ats_board_slug": "hydrate",
                "careers_type": "ats",
                "careers_url": "https://jobs.ashbyhq.com/hydrate",
                "open_jobs_count": 1,
                "content_hash": "abc",
                "last_verified_at": "2026-12-15T00:00:00+00:00",
                "next_due_at": "2026-12-15T00:00:00+00:00",
                "ats_next_due_at": "2026-12-15T00:00:00+00:00",
            }])
        if request.url.path.endswith("/jobs"):
            return httpx.Response(200, json=[{
                "global_id": "ashby:1",
                "startup_domain": "hydrate.dev",
                "ats_type": "ashby",
                "ats_slug": "hydrate",
                "ats_id": "1",
                "url": "https://jobs.ashbyhq.com/hydrate/1",
                "apply_url": "https://jobs.ashbyhq.com/hydrate/1",
                "title": "Software Engineer",
                "location_raw": "SF",
                "status": "open",
                "missed_runs_count": 0,
                "content_hash": "jhash",
                "last_verified_at": "2026-12-15T00:00:00+00:00",
            }])
        return httpx.Response(200, json=[])

    sb = SupabaseREST(url="https://mock.supabase.co", service_key="sb_secret_test")
    sb.client = httpx.Client(transport=httpx.MockTransport(handler))
    store = V5StagingStore(tmp_path / "sys2.sqlite")
    h = hydrate_sqlite_from_supabase(sb, store)
    assert h == {"startups_hydrated": 1, "jobs_hydrated": 1}
    row = store.conn.execute("SELECT domain, refresh_tier, payload_json FROM companies WHERE domain='hydrate.dev'").fetchone()
    assert row["refresh_tier"] == "ats_daily"
    assert json.loads(row["payload_json"])["ats_slug"] == "hydrate"
    store.close()
    sb.close()


def test_concise_single_telegram_message_and_full_zip(tmp_path: Path):
    raw_bad = {
        "startup": {
            "domain": "badsite.io",
            "name": "BadSite",
            "website_url": "https://badsite.io",
            "yc_slug": "badsite",
            "operational_status": "Inactive",
            "home_http_code": 404,
            "home_final_url": "https://badsite.io",
            "home_provider": "direct_http",
            "home_chars": 0,
            "pages_meta": [],
        },
        "jobs": [],
        "founders": [],
    }
    gate_bad = evaluate_company_record(raw_bad, dataset_name="t", pipeline_version="v5.4")
    meta = archive_company_record(
        yc_record={"slug": "badsite", "name": "BadSite", "status": "Inactive"},
        raw_extracted=raw_bad,
        gate_result=gate_bad,
        run_id="run_test_1",
        archive_root=tmp_path / "archive",
        upload_to_r2=False,
    )
    approved_rec = {
        "approved_company": {"domain": "good.io", "yc_slug": "good-co", "name": "GoodCo"},
        "approved_jobs": [{"title": "ML Engineer", "job_url": "https://good.io/jobs/1"}],
        "approved_founders": [{"full_name": "Sam Founder", "title": "CEO"}],
    }
    zip_path = create_run_full_archive_zip(
        run_id="run_test_1",
        run_summary={"run_id": "run_test_1", "total_processed": 2},
        approved_records=[approved_rec],
        quarantined_paths=[meta["local_path"]],
        archive_root=tmp_path / "archive",
    )
    assert zip_path.exists()
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert "00_RUN_SUMMARY.json" in names
        assert "approved/good-co_run_test_1.json" in names
        assert any(n.startswith("quarantined_or_rejected/") for n in names)

    sent_endpoints: list[str] = []

    def tg_handler(request: httpx.Request) -> httpx.Response:
        sent_endpoints.append(request.url.path.split("/")[-1])
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent_endpoints)}})

    tg = TelegramReviewer(bot_token="123:abc", chat_id="-100123", retry_dir=tmp_path / "tg_retry")
    res = tg.send_concise_run_with_zip(
        {
            "workflow": "SYSTEM 1 DAILY",
            "run_id": "run_test_1",
            "timestamp_utc": "2026-12-15 12:32:00 UTC",
            "duration_s": 12.3,
            "total_processed": 2,
            "approved": 1,
            "quarantined": 1,
            "rejected": 0,
            "jobs_published": 1,
            "founders_count": 1,
            "duplicate_jobs_blocked": 0,
            "processing_failures": 0,
            "archive_successes": 1,
            "archive_attempts": 1,
            "r2_uploaded": 0,
            "median_latency_ms": 120.0,
            "p95_latency_ms": 250.0,
            "supabase": {"ok": True, "startups_synced": 1, "jobs_synced": 1, "founders_synced": 1},
            "top_reasons": {"inactive_company_dead_domain": 1},
        },
        zip_path,
        client=httpx.Client(transport=httpx.MockTransport(tg_handler)),
    )
    assert sent_endpoints == ["sendMessage", "sendDocument"]
    assert res["summary_message"]["ok"] is True
    assert res["zip_document"]["ok"] is True

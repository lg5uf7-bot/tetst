"""Regression & Data Quality Gate Test Suite (v5.2)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from extractors.deterministic import extract_deterministic_native_jobs, is_valid_careers_page
from quality.quality_gate import (
    APPROVED,
    INVALID,
    MISSING,
    NEEDS_REVIEW,
    QUARANTINED,
    REJECTED,
    STALE,
    VERIFIED,
    VERIFIED_WITH_LIMITATIONS,
    evaluate_company_record,
    safe_merge_production_record,
)
from quality.staging_store import V5StagingStore


def test_field_level_quarantine_and_missing_not_invalid():
    raw = {
        "startup": {
            "domain": "acme-ai.com",
            "name": "Acme AI",
            "website_url": "https://acme-ai.com",
            "yc_slug": "acme-ai",
            "home_http_code": 200,
            "home_final_url": "https://acme-ai.com",
            "home_provider": "static_html",
            "home_chars": 2400,
            "logo_url": "https://acme-ai.com/logo.png",
            "logo_verified": True,
            "total_raised_usd": None,
            "funding_confidence": "missing",
        },
        "jobs": [
            {"global_id": "ashby:1", "ats_type": "ashby", "ats_slug": "acme", "title": "Founding Engineer", "job_url": "https://jobs.ashbyhq.com/acme/1"},
            {"global_id": "ashby:2", "ats_type": "ashby", "ats_slug": "acme", "title": "Founding Engineer", "job_url": "https://jobs.ashbyhq.com/acme/1"},  # duplicate
            {"global_id": "nat:3", "ats_type": "native_website", "ats_slug": "acme-ai.com", "title": "Apply", "job_url": "https://acme-ai.com/careers"},  # suspicious CTA noise
        ],
        "founders": [
            {"full_name": "Jane Doe", "linkedin_url": "https://linkedin.com/in/janedoe", "linkedin_status": "verified"},
            {"full_name": "John Smith", "linkedin_url": "https://linkedin.com/in/johnsmith123", "linkedin_status": "unverified_waas"},
        ],
        "rejected_ats": [{"provider": "lever", "slug": "other", "reason": "marquee"}],
    }
    res = evaluate_company_record(raw)
    assert res["decision"] == APPROVED
    assert res["verification_status"] == VERIFIED_WITH_LIMITATIONS
    assert res["field_statuses"]["funding"] == MISSING  # missing != invalid
    assert len(res["approved_jobs"]) == 1 and res["approved_jobs"][0]["title"] == "Founding Engineer"
    assert res["duplicate_jobs_blocked"] == 1
    assert len(res["quarantined_jobs"]) == 3  # 1 dup + 1 CTA noise + 1 rejected ATS
    # Unverified LinkedIn withheld from production & routed to review_cases
    founders = {f["full_name"]: f for f in res["approved_founders"]}
    assert founders["Jane Doe"]["linkedin_url"] == "https://linkedin.com/in/janedoe"
    assert founders["John Smith"]["linkedin_url"] is None and founders["John Smith"]["linkedin_status"] == "unverified"


def test_403_bot_block_and_acquired_unreachable_quarantined():
    bot_blocked = {
        "startup": {"domain": "gusto.com", "name": "Gusto", "website_url": "https://gusto.com", "yc_slug": "gusto", "home_http_code": 403, "home_provider": "failed", "home_chars": 0},
        "jobs": [], "founders": [],
    }
    r1 = evaluate_company_record(bot_blocked)
    assert r1["decision"] == QUARANTINED and r1["verification_status"] == NEEDS_REVIEW

    acq_dead = {
        "startup": {"domain": "icracked.com", "name": "iCracked", "website_url": "http://icracked.com", "yc_slug": "icracked", "operational_status": "Acquired", "home_http_code": 500, "home_provider": "context_dev", "home_chars": 500},
        "jobs": [{"global_id": "waas:1", "ats_type": "waas", "ats_slug": "icracked", "title": "Engineer", "job_url": "https://www.workatastartup.com/jobs/1"}],
        "founders": [],
    }
    r2 = evaluate_company_record(acq_dead)
    assert r2["decision"] == QUARANTINED and r2["verification_status"] == STALE and r2["approved_jobs"] == []

    no_domain = {"startup": {"domain": "", "name": "Couple", "website_url": "", "yc_slug": "couple", "operational_status": "Inactive"}, "jobs": [], "founders": []}
    r3 = evaluate_company_record(no_domain)
    assert r3["decision"] == REJECTED and r3["verification_status"] == INVALID


def test_tryprism_uuid_apply_native_extraction():
    page = {
        "url": "https://tryprism.com/jobs",
        "final_url": "https://tryprism.com/jobs",
        "markdown": "# Open roles | Explore opportunities at Prism. | [Founding Product Engineer | Prism · London, United Kingdom · Hybrid](https://tryprism.com/jobs/f1e6899a-ded3-4e7c-93a2-a4b7dca6c95e/apply)",
        "signals": {
            "main_links": [
                {"url": "https://tryprism.com/jobs/f1e6899a-ded3-4e7c-93a2-a4b7dca6c95e/apply", "text": "Founding Product Engineer | Prism · London, United Kingdom · Hybrid"}
            ]
        },
    }
    ok, _ = is_valid_careers_page(page["url"], page["final_url"], "https://tryprism.com", page["markdown"])
    assert ok is True
    jobs = extract_deterministic_native_jobs(page, "Prism", "tryprism.com")
    assert len(jobs) == 1 and jobs[0]["title"] == "Founding Product Engineer"


def test_safe_upsert_blocks_downgrades_and_preserves_quarantine(tmp_path):
    existing = {
        "domain": "halluminate.ai",
        "name": "Halluminate",
        "total_raised_usd": 30_000_000,
        "funding_confidence": "verified_primary",
        "funding_tier": 1,
        "logo_url": "https://halluminate.ai/icon.png",
        "field_statuses": {"funding": VERIFIED},
        "revision": 1,
    }
    weaker_update = {
        "domain": "halluminate.ai",
        "name": "Halluminate",
        "total_raised_usd": 500_000,
        "funding_confidence": "aggregator_estimate",
        "funding_tier": 4,
        "logo_url": "",
        "field_statuses": {"funding": VERIFIED_WITH_LIMITATIONS},
    }
    merged, blocked = safe_merge_production_record(existing, weaker_update)
    assert merged["total_raised_usd"] == 30_000_000
    assert merged["logo_url"] == "https://halluminate.ai/icon.png"
    assert len(blocked) == 2

    db_file = tmp_path / "staging.sqlite"
    st = V5StagingStore(db_file)
    st.ingest_evaluated({
        "startup": {"domain": "halluminate.ai", "name": "Halluminate", "website_url": "https://halluminate.ai", "yc_slug": "halluminate", "home_http_code": 200, "home_provider": "static_html", "home_chars": 1500, "total_raised_usd": 30_000_000, "funding_confidence": "verified_primary", "funding_tier": 1, "funding_url": "https://halluminate.ai/blog/series-a"},
        "jobs": [], "founders": [],
    }, dataset_name="test", pipeline_version="v5.1")
    st.ingest_evaluated({
        "startup": {"domain": "halluminate.ai", "name": "Halluminate", "website_url": "https://halluminate.ai", "yc_slug": "halluminate", "home_http_code": 200, "home_provider": "static_html", "home_chars": 1500, "total_raised_usd": 500_000, "funding_confidence": "aggregator_estimate", "funding_tier": 4, "funding_url": "https://cbinsights.com/x"},
        "jobs": [], "founders": [],
    }, dataset_name="test", pipeline_version="v5.2")
    cnt = st.counts()
    assert cnt["companies"] == 1 and cnt["review_cases"] >= 1

    # Cross-provider job upgrade (waas:1 -> ashby:1 with same title) must retire old row (0 duplicate titles)
    st.ingest_evaluated({
        "startup": {"domain": "halluminate.ai", "name": "Halluminate", "website_url": "https://halluminate.ai", "yc_slug": "halluminate", "home_http_code": 200, "home_provider": "static_html", "home_chars": 1500},
        "jobs": [{"global_id": "waas:111", "ats_type": "waas", "ats_slug": "halluminate", "title": "Chief of Staff", "job_url": "https://www.workatastartup.com/jobs/111"}],
        "founders": [],
    }, dataset_name="test", pipeline_version="v5.1")
    st.ingest_evaluated({
        "startup": {"domain": "halluminate.ai", "name": "Halluminate", "website_url": "https://halluminate.ai", "yc_slug": "halluminate", "home_http_code": 200, "home_provider": "static_html", "home_chars": 1500},
        "jobs": [{"global_id": "ashby:uuid-1", "ats_type": "ashby", "ats_slug": "halluminate", "title": "Chief of Staff", "job_url": "https://jobs.ashbyhq.com/halluminate/uuid-1"}],
        "founders": [],
    }, dataset_name="test", pipeline_version="v5.2")
    dup_cnt = st.conn.execute("SELECT COUNT(*) FROM jobs WHERE company_domain='halluminate.ai'").fetchone()[0]
    assert dup_cnt == 1
    st.close()


def test_subdomain_redirect_allowed_and_outbound_ats_leak_blocked():
    # Subdomain redirect on same root domain (mystery.org -> about.mystery.org) is valid
    res_sub = evaluate_company_record({
        "startup": {
            "domain": "mystery.org",
            "name": "Mystery",
            "website_url": "https://mystery.org",
            "yc_slug": "mystery",
            "operational_status": "Acquired",
            "home_http_code": 200,
            "home_final_url": "https://about.mystery.org/",
            "home_provider": "static_html",
            "home_chars": 900,
        },
        "jobs": [],
        "founders": [],
    })
    assert res_sub["decision"] == APPROVED

    # Cross-domain redirect (mystery.org -> bigbuyer.com) is still quarantined
    res_ext = evaluate_company_record({
        "startup": {
            "domain": "mystery.org",
            "name": "Mystery",
            "website_url": "https://mystery.org",
            "yc_slug": "mystery",
            "operational_status": "Acquired",
            "home_http_code": 200,
            "home_final_url": "https://bigbuyer.com/acquired",
            "home_provider": "static_html",
            "home_chars": 900,
        },
        "jobs": [],
        "founders": [],
    })
    assert res_ext["decision"] == QUARANTINED

    # Outbound native ATS link to a third-party company (vector.co -> greenhouse/pindropsecurity) must be blocked
    res_ats = evaluate_company_record({
        "startup": {
            "domain": "vector.co",
            "name": "Vector",
            "website_url": "https://vector.co",
            "yc_slug": "vector",
            "home_http_code": 200,
            "home_final_url": "https://vector.co",
            "home_provider": "static_html",
            "home_chars": 1500,
        },
        "jobs": [
            {"global_id": "nat:1", "ats_type": "native_website", "ats_slug": "vector.co", "title": "Director of Demand Generation", "job_url": "https://job-boards.greenhouse.io/pindropsecurity/jobs/8351249"},
            {"global_id": "nat:2", "ats_type": "native_website", "ats_slug": "vector.co", "title": "Staff Backend Engineer", "job_url": "https://job-boards.greenhouse.io/vector/jobs/12345"},
        ],
        "founders": [],
    })
    assert len(res_ats["approved_jobs"]) == 1
    assert res_ats["approved_jobs"][0]["title"] == "Staff Backend Engineer"
    assert any(qj["reason_code"] == "unverified_outbound_ats_link" for qj in res_ats["quarantined_jobs"])


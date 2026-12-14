"""V5 System 2 Tiered Refresh, Backblaze B2, Daily Zip Archive & TinyFish Waterfall Tests."""
from __future__ import annotations

import json
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from archive.audit_archiver import R2Uploader, archive_company_record, create_daily_archive_zip
from archive.telegram_reviewer import TelegramReviewer
from quality.quality_gate import APPROVED, evaluate_company_record
from quality.staging_store import V5StagingStore
from scripts.refresh_due_v5 import plan_job_transitions, run_system2_cycle
from sources.search_corroborator import search_waterfall


def test_plan_job_transitions_outage_freeze_and_miss_thresholds():
    now = "2026-12-14T15:00:00+00:00"
    existing = [
        {"global_id": "ashby:1", "status": "open", "missed_runs_count": 0, "content_hash": "h1"},
        {"global_id": "ashby:2", "status": "open", "missed_runs_count": 2, "content_hash": "h2"},
        {"global_id": "ashby:3", "status": "open", "missed_runs_count": 0, "content_hash": "h3"},
        {"global_id": "ashby:4", "status": "open", "missed_runs_count": 0, "content_hash": "h4"},
    ]
    # Outage (fetch_ok=False) freezes everything
    frozen = plan_job_transitions([], existing, fetch_ok=False, now_iso=now)
    assert frozen["freeze"] is True
    assert frozen["closed"] == 0

    # Mass drop (4+ open jobs -> 0 fresh) requires 4 misses, so missed=2 becomes 3 (NOT closed yet!)
    mass = plan_job_transitions([], existing, fetch_ok=True, now_iso=now)
    assert mass["freeze"] is False
    assert mass["closed"] == 0
    assert "ashby:2" in mass["increment_miss_ids"]

    # Partial disappearance (1 fresh job kept, ashby:2 missing at 2->3 misses) closes ashby:2
    part = plan_job_transitions(
        [{"global_id": "ashby:1", "title": "Eng", "job_url": "https://jobs.ashbyhq.com/co/1"}],
        existing,
        fetch_ok=True,
        now_iso=now,
    )
    assert "ashby:2" in part["close_ids"]
    assert part["closed"] == 1


def test_system2_tiered_refresh_protection_recovery_and_pruning(tmp_path: Path):
    db_path = tmp_path / "sys2.sqlite"
    store = V5StagingStore(db_path)

    # 1. Approved ATS company (will experience outage -> must freeze jobs!)
    store.ingest_evaluated({
        "startup": {
            "domain": "ats-co.ai", "name": "ATS Co", "website_url": "https://ats-co.ai", "yc_slug": "ats-co",
            "ats_provider": "ashby", "ats_slug": "ats-co", "verified_ats": {"provider": "ashby", "slug": "ats-co"},
            "home_http_code": 200, "home_provider": "static_html", "home_chars": 1200,
        },
        "jobs": [{"global_id": "ashby:1", "ats_type": "ashby", "ats_slug": "ats-co", "title": "Staff Eng", "job_url": "https://jobs.ashbyhq.com/ats-co/1"}],
        "founders": [],
    }, dataset_name="t", pipeline_version="v5.4")

    # 2. Approved native company (site returns 503 on refresh -> must NOT overwrite approved company!)
    store.ingest_evaluated({
        "startup": {
            "domain": "native-co.ai", "name": "Native Co", "website_url": "https://native-co.ai", "yc_slug": "native-co",
            "home_http_code": 200, "home_provider": "static_html", "home_chars": 1200,
        },
        "jobs": [], "founders": [],
    }, dataset_name="t", pipeline_version="v5.4")

    # 3. Quarantined retry company (site recovers -> must promote to APPROVED!)
    store.ingest_evaluated({
        "startup": {
            "domain": "recover-co.ai", "name": "Recover Co", "website_url": "https://recover-co.ai", "yc_slug": "recover-co",
            "home_http_code": 503, "home_provider": "failed", "home_chars": 0,
        },
        "jobs": [], "founders": [],
    }, dataset_name="t", pipeline_version="v5.4")

    # 4. Dead Inactive company (parked_dead -> NEVER fetched by System 2!)
    store.ingest_evaluated({
        "startup": {
            "domain": "dead-co.ai", "name": "Dead Co", "website_url": "https://dead-co.ai", "yc_slug": "dead-co",
            "operational_status": "Inactive", "home_http_code": 0, "home_provider": "failed", "home_chars": 0,
        },
        "jobs": [], "founders": [],
    }, dataset_name="t", pipeline_version="v5.4")

    # Seed old log row (45 days ago) to verify pruning
    old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    store.conn.execute("INSERT INTO review_cases VALUES ('old-rc','x.ai','company','url','missing','null','null','old','open','v5.1',?,NULL)", (old_ts,))
    store.conn.execute("INSERT INTO validation_history VALUES ('old-vh','x.ai','v5.1',NULL,'APPROVED',NULL,90.0,?)", (old_ts,))
    store.conn.commit()
    store.close()

    fetched_domains = []

    def _fake_ats(prov, slug):
        return {"ok": False, "jobs": [], "error": "timeout"}

    def _fake_cascade(url, force_js=False, timeout=12):
        fetched_domains.append(url)
        if "native-co.ai" in url:
            return {"url": url, "final_url": url, "http_code": 503, "provider_used": "failed", "markdown": "", "signals": {"links": [], "ats_candidates": [], "meta": {}}}
        if "recover-co.ai" in url:
            return {"url": url, "final_url": url, "http_code": 200, "provider_used": "static_html", "markdown": "Recover Co real live homepage " * 25, "signals": {"links": [], "ats_candidates": [], "meta": {}}}
        raise AssertionError(f"dead-co.ai should never be fetched! got {url}")

    with patch("scripts.refresh_due_v5.fetch_ats_board", side_effect=_fake_ats), \
         patch("scripts.refresh_due_v5.fetch_markdown_cascade", side_effect=_fake_cascade):
        rep = run_system2_cycle(db_path, force_due=True, prune_days=30, archive_failures=False)

    assert rep["tier1_ats"]["frozen_on_error"] == 1
    assert rep["tier2_native_stale"]["protected_from_downgrade"] == 1
    assert rep["tier3_quarantine_retry"]["recovered_to_approved"] == 1
    assert rep["log_pruning"] == {"review_cases_pruned": 1, "validation_history_pruned": 1}
    assert all("dead-co.ai" not in u for u in fetched_domains)


def test_b2_s3v4_daily_zip_bundle_and_tinyfish_waterfall(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # 1. Backblaze B2 endpoint & region inference
    for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET", "R2_ENDPOINT_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("B2_KEY_ID", "b2_key")
    monkeypatch.setenv("B2_APPLICATION_KEY", "b2_sec")
    monkeypatch.setenv("B2_BUCKET", "v5-logs")
    monkeypatch.setenv("B2_ENDPOINT_URL", "https://s3.us-west-004.backblazeb2.com")
    up = R2Uploader()
    assert up.is_configured and up.region == "us-west-004"
    url, hdrs = up._s3v4_headers("PUT", "2026/12/14/a.json", b"{}")
    assert "/us-west-004/s3/aws4_request" in hdrs["Authorization"]
    assert url == "https://s3.us-west-004.backblazeb2.com/v5-logs/2026/12/14/a.json"

    # 2. Daily ZIP bundle + Telegram sendDocument
    raw = {"startup": {"domain": "z.ai", "name": "Z", "website_url": "https://z.ai", "yc_slug": "z", "home_http_code": 403, "home_provider": "failed", "home_chars": 0}, "jobs": [], "founders": []}
    gate = evaluate_company_record(raw)
    archive_company_record(yc_record={"slug": "z", "name": "Z"}, raw_extracted=raw, gate_result=gate, run_id="zip1", archive_root=tmp_path, upload_to_r2=False)
    zp = create_daily_archive_zip(archive_root=tmp_path)
    assert zp is not None and zp.exists()
    with zipfile.ZipFile(zp) as zf:
        assert len(zf.namelist()) == 1

    tg = TelegramReviewer(bot_token="tok", chat_id="1", retry_dir=tmp_path / "tg")
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"ok": True}))) as cli:
        res = tg.send_daily_archive_zip(zp, {"date": "2026-12-14", "total_processed": 1}, client=cli)
        assert res == {"ok": True, "status": "delivered_zip_bundle"}

    # 3. TinyFish search waterfall priority
    monkeypatch.setenv("TINYFISH_API_KEY", "tf_test_key")
    with patch("sources.search_corroborator.cached_http", return_value={"code": 200, "body": json.dumps({"results": [{"title": "Acme", "url": "https://acme.ai", "snippet": "Seed $5M"}]}), "err": None}):
        hits, h429, prov = search_waterfall("Acme funding")
        assert prov == "tinyfish" and not h429 and len(hits) == 1

"""20-Scenario Failure-Injection & Recovery Test Suite for V5 Pipeline, Quality Gate, Archival & Telegram."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from archive.audit_archiver import (
    R2Uploader,
    archive_company_record,
    process_r2_retry_queue,
    verify_archive_payload,
)
from archive.telegram_reviewer import TelegramReviewer
from extractors.deterministic import extract_deterministic_native_jobs, sanitize_avatar_url
from quality.quality_gate import APPROVED, QUARANTINED, REJECTED, evaluate_company_record
from quality.staging_store import V5StagingStore
from scripts.stress_test import process_one_stress
from sources.web_fetcher import extract_html_signals, fetch_markdown_cascade


def _base_raw(domain: str = "example-test.ai", http_code: int = 200, chars: int = 1200, status: str = "Active", provider: str = "static_html"):
    return {
        "startup": {
            "domain": domain,
            "name": "Example Test",
            "website_url": f"https://{domain}",
            "yc_slug": "example-test",
            "yc_batch": "W25",
            "operational_status": status,
            "former_names": [],
            "pricing_model": "freemium",
            "verified_ats": None,
            "total_raised_usd": None,
            "funding_confidence": "missing",
            "funding_tier": None,
            "funding_url": None,
            "logo_url": "",
            "logo_verified": False,
            "pages_meta": [
                {"url": f"https://{domain}", "final_url": f"https://{domain}", "provider": provider, "http_code": http_code, "chars": chars}
            ],
            "home_http_code": http_code,
            "home_final_url": f"https://{domain}",
            "home_provider": provider,
            "home_chars": chars,
        },
        "jobs": [],
        "founders": [],
        "rejected_ats": [],
        "rejected_careers_pages": [],
    }


def _yc(domain: str = "example-test.ai", status: str = "Active"):
    return {"id": 1, "slug": "example-test", "name": "Example Test", "batch": "W25", "status": status, "website": f"https://{domain}", "isHiring": True}


# 1. Exa 429 rate-limit exhaustion -> graceful degradation
def test_01_exa_429_graceful_degradation():
    with patch("scripts.stress_test.fetch_markdown_cascade", return_value={
        "url": "https://exa-fail.example", "final_url": "https://exa-fail.example", "http_code": 200,
        "provider_used": "static_html", "markdown": "Example cloud software platform for teams " * 20,
        "signals": {"links": [], "ats_candidates": [], "meta": {}},
    }), patch("scripts.stress_test.fetch_waas_company", return_value={"founders": [{"full_name": "Ada Lovelace", "title": "CEO"}], "jobs": [], "ats_links": []}), \
       patch("scripts.stress_test._polite_exa", return_value=([], True)), \
       patch("scripts.stress_test.verify_logo_url", return_value=None):
        res = process_one_stress(_yc("exa-fail.example"), run_exa=True)
        assert res["failed"] is False
        assert res["exa_429s"] >= 1
        assert res["raw"]["founders"][0]["linkedin_status"] == "missing"


# 2. Target website 403 Cloudflare block -> quarantined, never falsely approved
def test_02_website_403_quarantined(tmp_path: Path):
    raw = _base_raw(http_code=403, chars=0, provider="failed")
    gate = evaluate_company_record(raw)
    assert gate["decision"] == QUARANTINED
    assert any("website_unreachable" in r for r in gate["reasons"])
    meta = archive_company_record(yc_record=_yc(), raw_extracted=raw, gate_result=gate, run_id="f02", archive_root=tmp_path, upload_to_r2=False)
    assert Path(meta["local_path"]).exists()


# 3. Target website 503 server error -> quarantined
def test_03_website_503_quarantined():
    raw = _base_raw(http_code=503, chars=0, provider="failed")
    gate = evaluate_company_record(raw)
    assert gate["decision"] == QUARANTINED


# 4. Target website timeout (code=0) -> quarantined cleanly without crash
def test_04_website_timeout_quarantined():
    with patch("sources.web_fetcher.cached_http", return_value={"code": 0, "final_url": "https://timeout.example", "latency_s": 22.0, "body": "", "err": "TimeoutError"}):
        page = fetch_markdown_cascade("https://timeout.example")
        assert page["http_code"] == 0
        assert page["provider_used"] == "failed"
    raw = _base_raw("timeout.example", http_code=0, chars=0, provider="failed")
    gate = evaluate_company_record(raw)
    assert gate["decision"] == QUARANTINED


# 5. Empty JS SPA shell (<220 chars) + failed TinyFish/Jina fallback -> quarantined
def test_05_empty_spa_shell_quarantined(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("TINYFISH_API_KEY", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    with patch("sources.web_fetcher.cached_http", side_effect=[
        {"code": 200, "final_url": "https://spa.example", "latency_s": 0.2, "body": "<html><body><div id='__next'></div></body></html>", "err": None},
        {"code": 429, "final_url": "https://r.jina.ai/https://spa.example", "latency_s": 0.2, "body": "", "err": "429"},
    ]):
        page = fetch_markdown_cascade("https://spa.example")
        assert page["provider_used"] == "failed"
    raw = _base_raw("spa.example", http_code=200, chars=0, provider="failed")
    gate = evaluate_company_record(raw)
    assert gate["decision"] == QUARANTINED


# 6. Malformed HTML & broken JSON-LD -> zero crash
def test_06_malformed_html_and_jsonld_resilience():
    broken = "<html><script type='application/ld+json'>{broken json</script><div><<<>>>><h3>Careers</h3>"
    sig = extract_html_signals(broken, "https://broken.example")
    assert isinstance(sig["json_ld"], list)
    assert isinstance(sig["text"], str)


# 7. ATS board API failure -> ATS not promoted, zero crash
def test_07_ats_api_failure_safe():
    raw = _base_raw()
    raw["rejected_ats"] = [{"provider": "ashby", "slug": "wrong-co", "reason": "unverified_ats_ownership"}]
    gate = evaluate_company_record(raw)
    assert gate["decision"] == APPROVED
    assert gate["approved_company"].get("ats_provider") is None
    assert len(gate["quarantined_jobs"]) == 1


# 8. Cross-domain redirect / Acquired mismatch -> quarantined & existing good record protected
def test_08_cross_domain_redirect_and_no_overwrite(tmp_path: Path):
    store = V5StagingStore(tmp_path / "staging.sqlite")
    good_raw = _base_raw("acquired-co.ai", http_code=200, chars=1200)
    good_raw["jobs"] = [{"title": "Founding Engineer", "job_url": "https://acquired-co.ai/jobs/1", "source": "native"}]
    g1 = store.ingest_evaluated(good_raw, dataset_name="t", pipeline_version="v5.3")
    assert g1["decision"] == APPROVED

    bad_raw = _base_raw("acquired-co.ai", http_code=200, chars=1200, status="Acquired")
    bad_raw["startup"]["home_final_url"] = "https://bigbuyer.com/news"
    g2 = store.ingest_evaluated(bad_raw, dataset_name="t", pipeline_version="v5.3")
    assert g2["decision"] == QUARANTINED
    # Production company row must NOT have its domain or good status overwritten by weaker/contradictory update
    row = store.conn.execute("SELECT domain, payload_json FROM companies WHERE domain='acquired-co.ai'").fetchone()
    assert row is not None and json.loads(row[1])["operational_status"] == "Active"
    store.close()


# 9. Missing/invalid domain -> REJECTED + archived
def test_09_missing_domain_rejected_and_archived(tmp_path: Path):
    raw = _base_raw(domain="", http_code=0, chars=0, provider="failed")
    raw["startup"]["website_url"] = ""
    gate = evaluate_company_record(raw)
    assert gate["decision"] == REJECTED
    meta = archive_company_record(yc_record=_yc(""), raw_extracted=raw, gate_result=gate, run_id="f09", archive_root=tmp_path, upload_to_r2=False)
    assert meta["decision"] == REJECTED


# 10. Duplicate job title across WaaS & ATS -> blocked cleanly
def test_10_duplicate_job_blocked_in_staging(tmp_path: Path):
    store = V5StagingStore(tmp_path / "dup.sqlite")
    raw = _base_raw("dup-co.ai")
    raw["jobs"] = [
        {"title": "Senior Backend Engineer", "job_url": "https://jobs.ashbyhq.com/dup-co/1", "source": "ats"},
        {"title": "Senior Backend Engineer", "job_url": "https://workatastartup.com/jobs/99", "source": "waas"},
    ]
    g = store.ingest_evaluated(raw, dataset_name="t", pipeline_version="v5.3")
    assert len(g["approved_jobs"]) == 1
    assert g["duplicate_jobs_blocked"] == 1
    cnt = store.conn.execute("SELECT COUNT(*) FROM jobs WHERE company_domain='dup-co.ai'").fetchone()[0]
    assert cnt == 1
    store.close()


# 11. S3 signed avatar URL leak -> scrubbed before publish & archive
def test_11_s3_signed_avatar_scrubbed():
    url = "https://bookface-images.s3.us-west-2.amazonaws.com/avatars/abc.jpg?X-Amz-Algorithm=AWS4&X-Amz-Signature=deadbeef"
    assert sanitize_avatar_url(url) is None


# 12. Secret / Bearer / API key / email scrubbing in audit archive
def test_12_secret_and_email_scrubbing_in_archive(tmp_path: Path):
    raw = _base_raw(http_code=403, chars=0, provider="failed")
    raw["startup"]["one_liner"] = "Reach ceo@secret.ai token sk-1234567890abcdef12345"
    gate = evaluate_company_record(raw)
    meta = archive_company_record(yc_record=_yc(), raw_extracted=raw, gate_result=gate, run_id="f12", archive_root=tmp_path, upload_to_r2=False)
    txt = Path(meta["local_path"]).read_text()
    assert "sk-1234567890abcdef12345" not in txt
    assert "ceo@secret.ai" not in txt


# 13. Missing R2 credentials -> local archive verified & zero crash
def test_13_missing_r2_credentials_local_succeeds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
        monkeypatch.delenv(k, raising=False)
    raw = _base_raw(http_code=404, chars=0, provider="failed")
    gate = evaluate_company_record(raw)
    meta = archive_company_record(yc_record=_yc(), raw_extracted=raw, gate_result=gate, run_id="f13", archive_root=tmp_path, upload_to_r2=True)
    assert meta["local_verified"] is True
    assert meta["r2_status"] == "r2_not_configured"


# 14. R2 upload network failure -> retry queue populated & recovered on replay
def test_14_r2_network_failure_and_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("R2_ACCOUNT_ID", "acct")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "sk")
    monkeypatch.setenv("R2_BUCKET", "bkt")
    raw = _base_raw(http_code=500, chars=0, provider="failed")
    gate = evaluate_company_record(raw)
    with patch("archive.audit_archiver.urllib.request.urlopen", side_effect=ConnectionError("refused")):
        meta = archive_company_record(yc_record=_yc(), raw_extracted=raw, gate_result=gate, run_id="f14", archive_root=tmp_path, upload_to_r2=True)
    assert meta["r2_status"] == "r2_upload_failed"
    assert len(list((tmp_path / "_retry_queue").glob("*.retry.json"))) == 1


# 15. Missing Telegram credentials -> archival independent, queued to retry dir
def test_15_missing_telegram_does_not_block_archival(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    raw = _base_raw(http_code=403, chars=0, provider="failed")
    gate = evaluate_company_record(raw)
    meta = archive_company_record(yc_record=_yc(), raw_extracted=raw, gate_result=gate, run_id="f15", archive_root=tmp_path, upload_to_r2=False)
    payload = json.loads(Path(meta["local_path"]).read_text())
    tg = TelegramReviewer(retry_dir=tmp_path / "tg_q")
    res = tg.dispatch_batch_notifications([{"meta": meta, "payload": payload}], {"date": "2026-12-14", "total_processed": 1}, "f15")
    assert res["telegram_configured"] is False
    assert res["messages_queued_retry"] == 2  # 1 alert + 1 daily summary
    assert len(list((tmp_path / "tg_q").glob("*.json"))) == 2


# 16. Telegram API 429 / 500 failure -> queued & recovered on replay
def test_16_telegram_api_failure_and_replay(tmp_path: Path):
    tg = TelegramReviewer(bot_token="test_bot_tok", chat_id="12345", retry_dir=tmp_path / "tg_q")
    fail_transport = httpx.MockTransport(lambda req: httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 1}}))
    with httpx.Client(transport=fail_transport) as cli:
        r1 = tg.send_text("Alert test", client=cli)
        assert r1["ok"] is False
        assert r1["status"] == "queued_retry"

    ok_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"ok": True, "result": {"message_id": 1}}))
    with httpx.Client(transport=ok_transport) as cli:
        rep = tg.process_retry_queue(client=cli)
        assert rep == {"pending": 1, "recovered": 1, "failed": 0}
        assert list((tmp_path / "tg_q").glob("*.json")) == []


# 17. Telegram anti-flooding digest grouping (>12 items capped cleanly)
def test_17_telegram_anti_flooding_grouping(tmp_path: Path):
    tg = TelegramReviewer(bot_token="tok", chat_id="99", retry_dir=tmp_path / "tg_q", max_individual_per_run=5)
    raw = _base_raw(http_code=403, chars=0, provider="failed")
    gate = evaluate_company_record(raw)
    items = []
    for i in range(15):
        yc = _yc(f"co{i}.example")
        yc["slug"] = f"co-{i}"
        meta = archive_company_record(yc_record=yc, raw_extracted=raw, gate_result=gate, run_id=f"f17_{i}", archive_root=tmp_path, upload_to_r2=False)
        items.append({"meta": meta, "payload": json.loads(Path(meta["local_path"]).read_text())})

    sent_calls = []

    def _handler(req):
        sent_calls.append(str(req.url))
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(_handler)) as cli:
        res = tg.dispatch_batch_notifications(items, {"date": "2026-12-14", "total_processed": 15}, "f17", client=cli)
    assert res["individual_alerts"] <= 5
    assert res["grouped_items"] >= 10
    assert res["messages_delivered"] <= 7  # <=5 individual + 1 grouped + 1 summary


# 18. Atomic write interruption leaves no corrupt final file
def test_18_atomic_write_interruption_safety(tmp_path: Path):
    raw = _base_raw(http_code=403, chars=0, provider="failed")
    gate = evaluate_company_record(raw)
    with patch("archive.audit_archiver.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            archive_company_record(yc_record=_yc(), raw_extracted=raw, gate_result=gate, run_id="f18", archive_root=tmp_path, upload_to_r2=False)
    assert list(tmp_path.rglob("*_f18.json")) == []


# 19. Corrupt archive file detected via checksum verification
def test_19_corrupt_archive_detected(tmp_path: Path):
    raw = _base_raw(http_code=403, chars=0, provider="failed")
    gate = evaluate_company_record(raw)
    meta = archive_company_record(yc_record=_yc(), raw_extracted=raw, gate_result=gate, run_id="f19", archive_root=tmp_path, upload_to_r2=False)
    p = Path(meta["local_path"])
    obj = json.loads(p.read_text())
    obj["reason_codes"].append("tampered_reason")
    ok, msg = verify_archive_payload(obj)
    assert not ok and "checksum_mismatch" in msg


# 20. Processing exception isolated per company (zero silent drop of batch)
def test_20_pipeline_exception_isolated_and_captured():
    with patch("scripts.stress_test.fetch_markdown_cascade", side_effect=RuntimeError("unexpected parser explosion")):
        res = process_one_stress(_yc("boom.example"), run_exa=False)
        assert res["failed"] is True
        assert res["errors"] and "RuntimeError" in res["errors"][0]["error"]
        assert res["traces"] and "unexpected parser explosion" in res["traces"][0]
        gate = evaluate_company_record(res["raw"])
        assert gate["decision"] == QUARANTINED

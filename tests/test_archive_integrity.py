"""Archive Schema, Checksum, Atomic Write, Scrubbing, R2 S3v4 & Live Audit Integrity Tests."""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from archive.audit_archiver import (
    ARCHIVE_ROOT,
    AUDIT_ARCHIVE_SCHEMA,
    R2Uploader,
    archive_company_record,
    build_audit_archive_record,
    compute_payload_checksum,
    process_r2_retry_queue,
    verify_archive_payload,
)
from quality.quality_gate import QUARANTINED, REJECTED, evaluate_company_record


def _sample_yc_and_raw(domain: str = "acme-dead.example", http_code: int = 403):
    yc = {
        "id": 999001,
        "slug": "acme-dead",
        "name": "Acme Dead Inc",
        "batch": "W24",
        "status": "Active",
        "website": f"https://{domain}",
        "isHiring": True,
        "former_names": ["Acme Legacy"],
        "industry": "B2B",
    }
    raw = {
        "startup": {
            "domain": domain,
            "name": "Acme Dead Inc",
            "website_url": f"https://{domain}",
            "yc_slug": "acme-dead",
            "yc_batch": "W24",
            "one_liner": "Contact founder@acme-dead.example with sk-secret1234567890abcdef",
            "operational_status": "Active",
            "former_names": ["Acme Legacy"],
            "pricing_model": "unknown",
            "verified_ats": None,
            "total_raised_usd": None,
            "funding_confidence": "missing",
            "funding_tier": None,
            "funding_url": None,
            "logo_url": "",
            "logo_verified": False,
            "pages_meta": [
                {
                    "url": f"https://{domain}",
                    "final_url": f"https://{domain}/blocked",
                    "provider": "failed",
                    "http_code": http_code,
                    "chars": 0,
                }
            ],
            "home_http_code": http_code,
            "home_final_url": f"https://{domain}/blocked",
            "home_provider": "failed",
            "home_chars": 0,
        },
        "jobs": [],
        "founders": [
            {
                "full_name": "Jane Doe",
                "title": "CEO",
                "is_current": True,
                "linkedin_url": None,
                "linkedin_status": "missing",
                "avatar_url": None,
            }
        ],
        "rejected_ats": [],
        "rejected_careers_pages": [],
    }
    gate = evaluate_company_record(raw)
    return yc, raw, gate


def test_all_27_required_fields_schema_and_scrubbing(tmp_path: Path):
    yc, raw, gate = _sample_yc_and_raw()
    assert gate["decision"] == QUARANTINED
    meta = archive_company_record(
        yc_record=yc,
        raw_extracted=raw,
        gate_result=gate,
        run_id="test_run_01",
        duration_ms=123.4,
        api_errors=[{"api_key": "super_secret_token_abc", "msg": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjMifQ.abc"}],
        stack_traces=["Traceback ... X-Amz-Signature=deadbeef123456"],
        archive_root=tmp_path,
        upload_to_r2=False,
    )
    disk_file = Path(meta["local_path"])
    assert disk_file.exists()
    payload = json.loads(disk_file.read_text(encoding="utf-8"))

    # All 27+ required keys present and valid
    for k in AUDIT_ARCHIVE_SCHEMA["required"]:
        assert k in payload, f"Missing required archive field: {k}"
    ok, msg = verify_archive_payload(payload)
    assert ok, msg

    # Sensitive secrets, JWTs, S3 signatures, and personal emails must be scrubbed
    serialized = json.dumps(payload)
    assert "sk-secret1234567890abcdef" not in serialized
    assert "super_secret_token_abc" not in serialized
    assert "founder@acme-dead.example" not in serialized
    assert "X-Amz-Signature=deadbeef" not in serialized
    assert "[REDACTED_SECRET]" in serialized
    assert "[REDACTED_EMAIL]" in serialized
    assert "[REDACTED_CREDENTIAL]" in serialized


def test_checksum_tamper_detection_and_atomic_write(tmp_path: Path):
    yc, raw, gate = _sample_yc_and_raw()
    meta = archive_company_record(
        yc_record=yc,
        raw_extracted=raw,
        gate_result=gate,
        run_id="tamper_test",
        archive_root=tmp_path,
        upload_to_r2=False,
    )
    p = Path(meta["local_path"])
    assert not p.with_suffix(".json.tmp").exists()
    obj = json.loads(p.read_text())
    obj["quality_score_and_dimensions"]["total_score"] = 99.9
    ok, msg = verify_archive_payload(obj)
    assert not ok
    assert "checksum_mismatch" in msg


def test_r2_s3v4_signing_upload_verify_and_retry_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("R2_ACCOUNT_ID", "acct_test_123")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "test_ak")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "test_sk")
    monkeypatch.setenv("R2_BUCKET", "v5-audit-test")
    monkeypatch.setenv("R2_PUBLIC_BASE_URL", "https://audit.example.test")

    uploader = R2Uploader()
    assert uploader.is_configured
    url, headers = uploader._s3v4_headers("PUT", "2026/12/14/acme.json", b"{}")
    assert url == "https://acct_test_123.r2.cloudflarestorage.com/v5-audit-test/2026/12/14/acme.json"
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=test_ak/")
    assert "x-amz-content-sha256" in headers

    yc, raw, gate = _sample_yc_and_raw()
    # Simulate R2 outage on initial archive -> must succeed locally AND enqueue retry
    with patch("archive.audit_archiver.urllib.request.urlopen", side_effect=OSError("R2 503 outage")):
        meta = archive_company_record(
            yc_record=yc,
            raw_extracted=raw,
            gate_result=gate,
            run_id="r2_outage_run",
            archive_root=tmp_path,
            r2_uploader=uploader,
            upload_to_r2=True,
        )
    assert Path(meta["local_path"]).exists()
    assert meta["local_verified"] is True
    assert meta["r2_status"] == "r2_upload_failed"
    rq_files = list((tmp_path / "_retry_queue").glob("*.retry.json"))
    assert len(rq_files) == 1

    # Recover R2 and replay queue -> must verify checksum on GET readback and clear queue
    stored_bytes = Path(meta["local_path"]).read_bytes()

    class _FakeResp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=15):
        if req.get_method() == "PUT":
            return _FakeResp(200, b"")
        return _FakeResp(200, stored_bytes)

    with patch("archive.audit_archiver.urllib.request.urlopen", side_effect=_fake_urlopen):
        res = process_r2_retry_queue(archive_root=tmp_path, r2_uploader=uploader)
    assert res == {"pending": 1, "recovered": 1, "failed": 0}
    assert list((tmp_path / "_retry_queue").glob("*.retry.json")) == []


@pytest.mark.skipif(
    not ARCHIVE_ROOT.exists() or not any(ARCHIVE_ROOT.glob("20*/*/*/*.json")),
    reason="Local stress-test audit-archive snapshot not present in clean git checkout",
)
def test_real_stress_test_audit_archive_integrity():
    """Verify every archived JSON file created during the 50->2,000 stress campaign passes schema & SHA-256."""
    json_files = [
        p for p in ARCHIVE_ROOT.rglob("*.json")
        if "_retry_queue" not in p.parts and "_telegram_retry_queue" not in p.parts
    ]
    assert len(json_files) >= 1800
    for p in json_files:
        payload = json.loads(p.read_text(encoding="utf-8"))
        ok, msg = verify_archive_payload(payload)
        assert ok, f"{p}: {msg}"

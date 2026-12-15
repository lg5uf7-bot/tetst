"""Complete External Audit Archiver for QUARANTINED & REJECTED Companies (Local + Cloudflare R2 S3v4 + Durable Retry Queue)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jsonschema

ROOT_DIR = Path(__file__).resolve().parent.parent
ARCHIVE_ROOT = ROOT_DIR / "audit-archive"
RETRY_QUEUE_DIR = ARCHIVE_ROOT / "_retry_queue"
MANIFEST_PATH = ARCHIVE_ROOT / "_archive_manifest.jsonl"

SECRET_PATTERN = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}|"
    r"X-Amz-Signature=[A-Za-z0-9%_-]+|X-Amz-Credential=[^&\s\"']+)",
    re.I,
)
EMAIL_PHONE_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# Explicit JSON Schema validating all 27 mandatory fields
AUDIT_ARCHIVE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "archive_id", "checksum_sha256", "original_yc_record", "company_identity",
        "company_status_and_batch", "discovered_company_info", "raw_source_urls",
        "source_names_and_reliability", "http_requests", "redirect_chains_and_domain_changes",
        "careers_page_evidence", "ats_candidates_and_ownership", "all_discovered_jobs",
        "job_candidates_accepted_and_rejected", "founder_info_and_linkedin_evidence",
        "funding_info_and_provenance", "quality_score_and_dimensions", "quality_gate_decisions",
        "reason_codes", "human_explanations", "api_errors_and_retries",
        "diagnostic_stack_traces", "processing_timestamps_and_duration",
        "system_version_and_git_commit", "extractor_and_validator_versions",
        "raw_extracted_evidence", "previous_attempts", "reprocessing_history",
        "eventually_approved",
    ],
    "properties": {
        "archive_id": {"type": "string", "minLength": 8},
        "checksum_sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "eventually_approved": {"type": "boolean"},
        "reason_codes": {"type": "array"},
        "human_explanations": {"type": "array"},
        "quality_score_and_dimensions": {
            "type": "object",
            "required": ["total_score", "dimensions"],
        },
    },
}

REASON_EXPLANATIONS: dict[str, str] = {
    "missing_or_invalid_domain": "Startup lacks a valid root domain or reachable HTTPS website URL.",
    "inactive_company_dead_domain": "YC status is Inactive and the company website is unreachable or returning HTTP error.",
    "acquired_company_unreachable_domain": "Startup is marked Acquired and its legacy domain is unreachable (HTTP >=400 or timeout).",
    "website_unreachable_or_blocked_or_empty_spa_shell": "Homepage returned HTTP error (403/404/429/500), timeout, or an empty JS shell.",
    "no_traceable_live_source": "No live HTTP 200 or verified external registry source could corroborate company state.",
    "stale_evidence": "Extracted evidence exceeded the 30-day freshness threshold.",
    "unverified_ats_ownership": "Discovered ATS board failed domain/brand/payload ownership verification.",
    "redirected_to_homepage": "Requested /careers or /jobs URL silently redirected back to the marketing homepage.",
    "no_careers_intent": "Page at /careers lacked genuine hiring/role intent (likely catch-all homepage or login redirect).",
    "open_application_only": "Careers page lists only a generic Open Application with no specific open positions.",
}


def _scrub_sensitive(obj: Any) -> Any:
    """Strip secrets, expiring S3 signed query tokens, and unnecessary personal emails."""
    if isinstance(obj, str):
        s = SECRET_PATTERN.sub("[REDACTED_SECRET]", obj)
        s = EMAIL_PHONE_PATTERN.sub("[REDACTED_EMAIL]", s)
        return s[:6000]
    if isinstance(obj, list):
        return [_scrub_sensitive(x) for x in obj[:150]]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(sec in kl for sec in ("api_key", "secret", "password", "token", "service_role", "authorization")):
                out[k] = "[REDACTED_CREDENTIAL]"
            else:
                out[k] = _scrub_sensitive(v)
        return out
    return obj


def _get_git_commit() -> str:
    try:
        r = subprocess.run(
            ["git", "-C", str(ROOT_DIR), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=3,
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except Exception:
        pass
    return "untracked-sandbox"


def _canonical_json_bytes(payload_without_checksum: dict[str, Any]) -> bytes:
    return json.dumps(payload_without_checksum, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def compute_payload_checksum(payload: dict[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "checksum_sha256"}
    return hashlib.sha256(_canonical_json_bytes(body)).hexdigest()


def verify_archive_payload(payload: dict[str, Any]) -> tuple[bool, str]:
    try:
        jsonschema.validate(instance=payload, schema=AUDIT_ARCHIVE_SCHEMA)
    except jsonschema.ValidationError as e:
        return False, f"schema_error: {e.message[:140]}"
    expected = compute_payload_checksum(payload)
    if payload.get("checksum_sha256") != expected:
        return False, f"checksum_mismatch: expected {expected} got {payload.get('checksum_sha256')}"
    return True, "ok"


def build_audit_archive_record(
    *,
    yc_record: dict[str, Any],
    raw_extracted: dict[str, Any],
    gate_result: dict[str, Any],
    run_id: str,
    duration_ms: float = 0.0,
    api_errors: list[dict[str, Any]] | None = None,
    stack_traces: list[str] | None = None,
    previous_attempts: list[dict[str, Any]] | None = None,
    reprocessing_history: list[dict[str, Any]] | None = None,
    pipeline_version: str = "v5.3-stress",
) -> dict[str, Any]:
    s = raw_extracted.get("startup") or {}
    slug = s.get("yc_slug") or yc_record.get("slug") or "unknown"
    dom = s.get("domain") or ""
    pages_meta = s.get("pages_meta") or []

    reason_codes = list(gate_result.get("reasons") or [])
    for rj in gate_result.get("quarantined_jobs") or []:
        if rj.get("reason_code") and rj["reason_code"] not in reason_codes:
            reason_codes.append(rj["reason_code"])
    for rpg in raw_extracted.get("rejected_careers_pages") or []:
        rc = rpg.get("reason")
        if rc and rc not in reason_codes:
            reason_codes.append(rc)

    human_explanations = [
        REASON_EXPLANATIONS.get(rc.split(":")[0], f"Quality gate flagged issue: {rc}.")
        for rc in reason_codes
    ] or [f"Company routed to {gate_result.get('decision')} under status {gate_result.get('verification_status')}."]

    redirects = []
    for pm in pages_meta:
        u, fu = pm.get("url") or "", pm.get("final_url") or ""
        if fu and fu.rstrip("/") != u.rstrip("/"):
            redirects.append({"requested_url": u, "final_url": fu, "http_code": pm.get("http_code")})

    payload: dict[str, Any] = {
        "archive_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{slug}:{run_id}:{pipeline_version}")),
        "original_yc_record": _scrub_sensitive({
            "id": yc_record.get("id"),
            "slug": slug,
            "name": yc_record.get("name"),
            "batch": yc_record.get("batch"),
            "status": yc_record.get("status"),
            "website": yc_record.get("website"),
            "isHiring": yc_record.get("isHiring"),
            "former_names": yc_record.get("former_names") or [],
            "industry": yc_record.get("industry"),
        }),
        "company_identity": {
            "name": s.get("name") or yc_record.get("name"),
            "original_domain": dom,
            "yc_slug": slug,
            "website_url": s.get("website_url") or yc_record.get("website") or "",
            "identity_status": (gate_result.get("field_statuses") or {}).get("identity"),
        },
        "company_status_and_batch": {
            "operational_status": s.get("operational_status") or yc_record.get("status") or "Unknown",
            "yc_batch": s.get("yc_batch") or yc_record.get("batch") or "",
        },
        "discovered_company_info": _scrub_sensitive({
            "one_liner": s.get("one_liner"),
            "hq_location": s.get("hq_location"),
            "pricing_model": s.get("pricing_model"),
            "logo_verified": s.get("logo_verified"),
        }),
        "raw_source_urls": [pm.get("url") for pm in pages_meta if pm.get("url")] + ([s["funding_url"]] if s.get("funding_url") else []),
        "source_names_and_reliability": {
            "page_providers": list({pm.get("provider") for pm in pages_meta if pm.get("provider")}),
            "funding_confidence": s.get("funding_confidence", "missing"),
            "funding_tier": s.get("funding_tier"),
        },
        "http_requests": [
            {"url": pm.get("url"), "http_code": pm.get("http_code"), "final_url": pm.get("final_url"), "provider": pm.get("provider"), "chars": pm.get("chars")}
            for pm in pages_meta
        ],
        "redirect_chains_and_domain_changes": redirects,
        "careers_page_evidence": _scrub_sensitive({
            "rejected_careers_pages": raw_extracted.get("rejected_careers_pages") or [],
            "needs_hosted_llm_pages": s.get("needs_hosted_llm_pages") or [],
        }),
        "ats_candidates_and_ownership": _scrub_sensitive({
            "verified_ats": s.get("verified_ats"),
            "rejected_ats": raw_extracted.get("rejected_ats") or [],
        }),
        "all_discovered_jobs": _scrub_sensitive(raw_extracted.get("jobs") or []),
        "job_candidates_accepted_and_rejected": _scrub_sensitive({
            "accepted": gate_result.get("approved_jobs") or [],
            "rejected_or_quarantined": gate_result.get("quarantined_jobs") or [],
        }),
        "founder_info_and_linkedin_evidence": _scrub_sensitive(raw_extracted.get("founders") or []),
        "funding_info_and_provenance": _scrub_sensitive({
            "total_raised_usd": s.get("total_raised_usd"),
            "confidence": s.get("funding_confidence", "missing"),
            "tier": s.get("funding_tier"),
            "source_url": s.get("funding_url"),
        }),
        "quality_score_and_dimensions": {
            "total_score": gate_result.get("quality_score", 0.0),
            "dimensions": gate_result.get("dimension_scores") or {},
        },
        "quality_gate_decisions": {
            "decision": gate_result.get("decision"),
            "verification_status": gate_result.get("verification_status"),
            "field_statuses": gate_result.get("field_statuses") or {},
        },
        "reason_codes": reason_codes,
        "human_explanations": human_explanations,
        "api_errors_and_retries": _scrub_sensitive(api_errors or []),
        "diagnostic_stack_traces": _scrub_sensitive(stack_traces or []),
        "processing_timestamps_and_duration": {
            "run_id": run_id,
            "archived_at": datetime.now(timezone.utc).isoformat(),
            "duration_ms": round(duration_ms, 2),
        },
        "system_version_and_git_commit": {
            "system_version": pipeline_version,
            "git_commit": _get_git_commit(),
        },
        "extractor_and_validator_versions": {
            "extractor_version": "deterministic-v5.3",
            "validator_version": "quality-gate-v5.3",
        },
        "raw_extracted_evidence": _scrub_sensitive({
            "home_http_code": s.get("home_http_code"),
            "home_final_url": s.get("home_final_url"),
            "home_chars": s.get("home_chars"),
            "review_cases": gate_result.get("review_cases") or [],
        }),
        "previous_attempts": _scrub_sensitive(previous_attempts or []),
        "reprocessing_history": _scrub_sensitive(reprocessing_history or []),
        "eventually_approved": False,
    }
    payload["checksum_sha256"] = compute_payload_checksum(payload)
    return payload


class R2Uploader:
    """Zero-dependency S3v4 uploader supporting Cloudflare R2, Backblaze B2, and generic S3 (never invents creds)."""

    def __init__(self) -> None:
        self.account_id = os.getenv("R2_ACCOUNT_ID", "").strip()
        self.access_key = (
            os.getenv("R2_ACCESS_KEY_ID", "") or os.getenv("B2_KEY_ID", "") or os.getenv("S3_ACCESS_KEY_ID", "")
        ).strip()
        self.secret_key = (
            os.getenv("R2_SECRET_ACCESS_KEY", "") or os.getenv("B2_APPLICATION_KEY", "") or os.getenv("S3_SECRET_ACCESS_KEY", "")
        ).strip()
        self.bucket = (
            os.getenv("R2_BUCKET", "") or os.getenv("B2_BUCKET", "") or os.getenv("S3_BUCKET", "")
        ).strip()
        self.public_base = (
            os.getenv("R2_PUBLIC_BASE_URL", "") or os.getenv("B2_PUBLIC_BASE_URL", "")
        ).strip().rstrip("/")
        self.endpoint = (
            os.getenv("R2_ENDPOINT_URL", "")
            or os.getenv("B2_ENDPOINT_URL", "")
            or os.getenv("S3_ENDPOINT_URL", "")
            or (f"https://{self.account_id}.r2.cloudflarestorage.com" if self.account_id else "")
        ).strip()
        # Infer S3 signing region (e.g. us-west-004 for Backblaze B2, 'auto' for R2)
        m_b2 = re.search(r"s3\.([a-z0-9-]+)\.backblazeb2\.com", self.endpoint, re.I)
        self.region = os.getenv("S3_REGION", "").strip() or (m_b2.group(1) if m_b2 else "auto")

    @property
    def is_configured(self) -> bool:
        return bool(self.access_key and self.secret_key and self.bucket and self.endpoint)

    def _s3v4_headers(self, method: str, object_key: str, data: bytes) -> tuple[str, dict[str, str]]:
        parsed = urllib.parse.urlparse(self.endpoint)
        host = parsed.netloc
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        datestamp = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(data).hexdigest()
        canonical_uri = "/" + urllib.parse.quote(f"{self.bucket}/{object_key.lstrip('/')}", safe="/~")
        canonical_headers = f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{amz_date}\n"
        signed_headers = "host;x-amz-content-sha256;x-amz-date"
        canonical_req = "\n".join([method, canonical_uri, "", canonical_headers, signed_headers, payload_hash])
        scope = f"{datestamp}/{self.region}/s3/aws4_request"
        str_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_req.encode()).hexdigest()])

        def _sign(key: bytes, msg: str) -> bytes:
            return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

        k_date = _sign(("AWS4" + self.secret_key).encode("utf-8"), datestamp)
        k_region = _sign(k_date, self.region)
        k_service = _sign(k_region, "s3")
        k_signing = _sign(k_service, "aws4_request")
        sig = hmac.new(k_signing, str_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        auth = f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, SignedHeaders={signed_headers}, Signature={sig}"
        url = f"{self.endpoint.rstrip('/')}{canonical_uri}"
        return url, {
            "Authorization": auth,
            "Content-Type": "application/json",
            "x-amz-date": amz_date,
            "x-amz-content-sha256": payload_hash,
        }

    def put_raw_bytes(
        self,
        object_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        max_retries: int = 2,
    ) -> dict[str, Any]:
        if not self.is_configured:
            return {"ok": False, "status": "r2_not_configured", "url": None}
        last_err = ""
        for attempt in range(1, max_retries + 1):
            try:
                url, headers = self._s3v4_headers("PUT", object_key, data)
                headers["Content-Type"] = content_type
                req = urllib.request.Request(url, data=data, headers=headers, method="PUT")
                with urllib.request.urlopen(req, timeout=25) as r:
                    if r.status in (200, 201, 204):
                        pub = f"{self.public_base}/{object_key}" if self.public_base else url
                        return {"ok": True, "status": "r2_uploaded", "url": pub}
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {str(exc)[:140]}"
            if attempt < max_retries:
                time.sleep(0.3 * attempt)
        return {"ok": False, "status": "r2_upload_failed", "error": last_err, "url": None}

    def put_and_verify(self, object_key: str, data: bytes, expected_sha256: str, max_retries: int = 3) -> dict[str, Any]:
        if not self.is_configured:
            return {"ok": False, "status": "r2_not_configured", "attempts": 0, "error": "Missing R2_ACCOUNT_ID/R2_ACCESS_KEY_ID/R2_SECRET_ACCESS_KEY/R2_BUCKET"}
        last_err = ""
        for attempt in range(1, max_retries + 1):
            try:
                url, headers = self._s3v4_headers("PUT", object_key, data)
                req = urllib.request.Request(url, data=data, headers=headers, method="PUT")
                with urllib.request.urlopen(req, timeout=15) as r:
                    if r.status in (200, 201, 204):
                        # Verify object via GET readback: exact byte SHA-256 match + valid archive schema/checksum
                        v_url, v_headers = self._s3v4_headers("GET", object_key, b"")
                        with urllib.request.urlopen(urllib.request.Request(v_url, headers=v_headers, method="GET"), timeout=15) as vr:
                            got_bytes = vr.read()
                            expected_wire_sha = hashlib.sha256(data).hexdigest()
                            if hashlib.sha256(got_bytes).hexdigest() == expected_wire_sha:
                                ok_p, _ = verify_archive_payload(json.loads(got_bytes.decode("utf-8")))
                                if ok_p:
                                    pub = f"{self.public_base}/{object_key}" if self.public_base else url
                                    return {"ok": True, "status": "r2_verified", "attempts": attempt, "url": pub}
                            last_err = "r2_readback_checksum_mismatch"
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {str(exc)[:140]}"
            if attempt < max_retries:
                time.sleep(min(2.0, 0.2 * (2 ** (attempt - 1))))
        return {"ok": False, "status": "r2_upload_failed", "attempts": max_retries, "error": last_err}


def archive_company_record(
    *,
    yc_record: dict[str, Any],
    raw_extracted: dict[str, Any],
    gate_result: dict[str, Any],
    run_id: str,
    duration_ms: float = 0.0,
    api_errors: list[dict[str, Any]] | None = None,
    stack_traces: list[str] | None = None,
    previous_attempts: list[dict[str, Any]] | None = None,
    reprocessing_history: list[dict[str, Any]] | None = None,
    pipeline_version: str = "v5.3-stress",
    archive_root: Path = ARCHIVE_ROOT,
    r2_uploader: R2Uploader | None = None,
    upload_to_r2: bool = True,
) -> dict[str, Any]:
    """Build, schema-validate, atomically write, checksum-verify, and optionally upload to R2."""
    payload = build_audit_archive_record(
        yc_record=yc_record,
        raw_extracted=raw_extracted,
        gate_result=gate_result,
        run_id=run_id,
        duration_ms=duration_ms,
        api_errors=api_errors,
        stack_traces=stack_traces,
        previous_attempts=previous_attempts,
        reprocessing_history=reprocessing_history,
        pipeline_version=pipeline_version,
    )
    ok_schema, err_msg = verify_archive_payload(payload)
    if not ok_schema:
        raise ValueError(f"Refusing to write invalid archive JSON: {err_msg}")

    slug = re.sub(r"[^a-z0-9_-]", "-", (payload["company_identity"]["yc_slug"] or "unknown").lower())
    now = datetime.now(timezone.utc)
    rel_path = Path(now.strftime("%Y/%m/%d")) / f"{slug}_{run_id}.json"
    dest = archive_root / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".json.tmp")
    raw_bytes = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")

    # Idempotent atomic write
    with open(tmp, "wb") as fh:
        fh.write(raw_bytes)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, dest)

    # Read back from disk to verify checksum + schema BEFORE marking verified
    disk_obj = json.loads(dest.read_text(encoding="utf-8"))
    ok_disk, disk_err = verify_archive_payload(disk_obj)
    if not ok_disk:
        raise IOError(f"Disk readback verification failed for {dest}: {disk_err}")

    r2_res = {"ok": False, "status": "local_only", "attempts": 0, "url": None}
    if upload_to_r2:
        uploader = r2_uploader or R2Uploader()
        r2_res = uploader.put_and_verify(rel_path.as_posix(), raw_bytes, payload["checksum_sha256"])
        if not r2_res["ok"]:
            rq_dir = archive_root / "_retry_queue"
            rq_dir.mkdir(parents=True, exist_ok=True)
            rq_file = rq_dir / f"{slug}_{run_id}.retry.json"
            rq_tmp = rq_file.with_suffix(".tmp")
            rq_tmp.write_text(json.dumps({
                "archive_id": payload["archive_id"],
                "slug": slug,
                "run_id": run_id,
                "local_path": str(dest),
                "r2_object_key": rel_path.as_posix(),
                "checksum_sha256": payload["checksum_sha256"],
                "last_error": r2_res.get("error") or r2_res.get("status"),
                "queued_at": now.isoformat(),
                "retry_count": 0,
            }, indent=2))
            os.replace(rq_tmp, rq_file)

    manifest_entry = {
        "archive_id": payload["archive_id"],
        "slug": slug,
        "run_id": run_id,
        "decision": gate_result.get("decision"),
        "local_path": str(dest),
        "rel_path": rel_path.as_posix(),
        "bytes": len(raw_bytes),
        "checksum_sha256": payload["checksum_sha256"],
        "local_verified": True,
        "r2_status": r2_res["status"],
        "r2_url": r2_res.get("url"),
        "archived_at": now.isoformat(),
    }
    manifest_file = archive_root / "_archive_manifest.jsonl"
    with open(manifest_file, "a", encoding="utf-8") as mf:
        mf.write(json.dumps(manifest_entry) + "\n")

    return manifest_entry


def process_r2_retry_queue(archive_root: Path = ARCHIVE_ROOT, r2_uploader: R2Uploader | None = None) -> dict[str, int]:
    rq_dir = archive_root / "_retry_queue"
    if not rq_dir.exists():
        return {"pending": 0, "recovered": 0, "failed": 0}
    uploader = r2_uploader or R2Uploader()
    items = sorted(rq_dir.glob("*.retry.json"))
    recovered = failed = 0
    for item in items:
        meta = json.loads(item.read_text())
        local_p = Path(meta["local_path"])
        if not local_p.exists():
            failed += 1
            continue
        raw_bytes = local_p.read_bytes()
        res = uploader.put_and_verify(meta["r2_object_key"], raw_bytes, meta["checksum_sha256"], max_retries=2)
        if res["ok"]:
            item.unlink()
            recovered += 1
        else:
            meta["retry_count"] = int(meta.get("retry_count", 0)) + 1
            meta["last_error"] = res.get("error") or res.get("status")
            item.write_text(json.dumps(meta, indent=2))
            failed += 1
    return {"pending": len(items), "recovered": recovered, "failed": failed}


def create_daily_archive_zip(date_str: str | None = None, archive_root: Path = ARCHIVE_ROOT) -> Path | None:
    """Bundle all daily quarantine/rejection audit JSONs into one compact .zip (e.g. for Telegram or cold backup)."""
    import zipfile

    dt_str = date_str or datetime.now(timezone.utc).strftime("%Y/%m/%d")
    day_dir = archive_root / dt_str.replace("-", "/")
    if not day_dir.exists():
        return None
    json_files = sorted(day_dir.glob("*.json"))
    if not json_files:
        return None
    bundle_dir = archive_root / "_bundles"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    slug_date = dt_str.replace("/", "-")
    zip_path = bundle_dir / f"v5_audit_{slug_date}.zip"
    tmp_zip = zip_path.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for jf in json_files:
            zf.write(jf, arcname=jf.name)
    os.replace(tmp_zip, zip_path)
    return zip_path


def create_run_full_archive_zip(
    *,
    run_id: str,
    run_summary: dict[str, Any],
    approved_records: list[dict[str, Any]],
    quarantined_paths: list[str | Path],
    archive_root: Path = ARCHIVE_ROOT,
) -> Path:
    """Create one clean .zip containing 00_RUN_SUMMARY.json + every approved & quarantined/rejected full JSON."""
    import zipfile

    bundle_dir = archive_root / "_bundles"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    safe_run = re.sub(r"[^A-Za-z0-9_.-]", "_", run_id)
    zip_path = bundle_dir / f"v5_full_{safe_run}.zip"
    tmp_zip = zip_path.with_suffix(".zip.tmp")

    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr(
            "00_RUN_SUMMARY.json",
            json.dumps(_scrub_sensitive(run_summary), indent=2, ensure_ascii=False),
        )
        for rec in approved_records:
            comp = rec.get("approved_company") or {}
            slug = re.sub(r"[^a-z0-9_-]", "-", str(comp.get("yc_slug") or comp.get("domain") or "company").lower())
            zf.writestr(
                f"approved/{slug}_{safe_run}.json",
                json.dumps(_scrub_sensitive(rec), indent=2, ensure_ascii=False),
            )
        for qp in quarantined_paths:
            p = Path(qp)
            if p.exists():
                zf.write(p, arcname=f"quarantined_or_rejected/{p.name}")

    os.replace(tmp_zip, zip_path)
    return zip_path


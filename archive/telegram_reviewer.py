"""Telegram Quarantine/Rejection Review Notifier with Grouping, Rate Limiting & Retry Queue."""
from __future__ import annotations

import json
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

TG_RETRY_DIR = Path(__file__).resolve().parent.parent / "audit-archive" / "_telegram_retry_queue"


def format_quarantine_message(archive_payload: dict[str, Any], archive_meta: dict[str, Any]) -> str:
    ident = archive_payload.get("company_identity") or {}
    gate = archive_payload.get("quality_gate_decisions") or {}
    qs = archive_payload.get("quality_score_and_dimensions") or {}
    proc = archive_payload.get("processing_timestamps_and_duration") or {}
    sys_v = archive_payload.get("system_version_and_git_commit") or {}
    explanations = archive_payload.get("human_explanations") or []
    reasons_block = "\n".join(f"- {e}" for e in explanations[:5]) or "- See attached JSON archive."

    r2_line = f"R2 Archive: {archive_meta['r2_url']}" if archive_meta.get("r2_url") else f"JSON archive: {archive_meta.get('rel_path')}"
    dec = gate.get("decision") or "QUARANTINED"
    eligible = "Eligible for scheduled reprocessing." if dec == "QUARANTINED" else "Requires root-cause review before any retry."

    return (
        f"COMPANY: {ident.get('name') or ident.get('yc_slug')}\n"
        f"STATUS: {dec} ({gate.get('verification_status')})\n"
        f"QUALITY SCORE: {qs.get('total_score')}\n\n"
        f"REASONS:\n{reasons_block}\n\n"
        f"PROCESSING:\n"
        f"- Run ID: {proc.get('run_id')}\n"
        f"- System version: {sys_v.get('system_version')} ({sys_v.get('git_commit')})\n"
        f"- Processing timestamp: {proc.get('archived_at')}\n\n"
        f"ARCHIVE:\n"
        f"- {r2_line}\n"
        f"- Archive checksum: {archive_payload.get('checksum_sha256')}\n\n"
        f"REVIEW:\n"
        f"- Needs manual investigation.\n"
        f"- {eligible}"
    )


def format_grouped_digest(grouped_items: list[dict[str, Any]], run_id: str) -> str:
    cnt = Counter()
    examples: dict[str, list[str]] = {}
    for it in grouped_items:
        rc = (it["payload"].get("reason_codes") or ["unspecified"])[0]
        cnt[rc] += 1
        examples.setdefault(rc, []).append(it["payload"]["company_identity"].get("yc_slug", "?"))
    lines = [f"GROUPED QUARANTINE/REJECTION DIGEST (Run {run_id}) — {len(grouped_items)} records:"]
    for rc, n in cnt.most_common(8):
        ex = ", ".join(examples[rc][:5])
        lines.append(f"- {rc}: {n} companies (e.g. {ex})")
    return "\n".join(lines)


def format_daily_summary(summary: dict[str, Any]) -> str:
    return (
        f"V5 DAILY QUALITY SUMMARY — {summary.get('date')}\n"
        f"Processed: {summary.get('total_processed')} | Approved: {summary.get('approved')} | "
        f"Quarantined: {summary.get('quarantined')} | Rejected: {summary.get('rejected')}\n"
        f"Failures: {summary.get('processing_failures')} | "
        f"Archived: {summary.get('archive_successes')}/{summary.get('archive_attempts')} | "
        f"Duplicates Blocked: {summary.get('duplicate_jobs_blocked')}\n"
        f"Median Latency: {summary.get('median_latency_ms')} ms | P95: {summary.get('p95_latency_ms')} ms"
    )


def format_concise_run_summary(summary: dict[str, Any]) -> str:
    """Single clean message with UTC time, key numbers, Supabase sync, R2/zip info, and top reasons."""
    ts = summary.get("timestamp_utc") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    sb = summary.get("supabase") or {}
    if sb.get("ok"):
        sb_line = (
            f"Supabase Synced: +{sb.get('startups_synced', 0)} startups | "
            f"+{sb.get('jobs_synced', 0)} jobs | +{sb.get('founders_synced', 0)} founders"
        )
    else:
        sb_line = f"Supabase Sync: {sb.get('status', 'not_configured')}"

    top_reasons = summary.get("top_reasons") or {}
    reasons_lines = "\n".join(f"• {k}: {v}" for k, v in list(top_reasons.items())[:6])
    reasons_block = f"\n\nTop Quarantine/Reject Reasons:\n{reasons_lines}" if reasons_lines else ""

    r2_info = summary.get("r2_uploaded", 0)
    zip_name = summary.get("zip_name") or "none"
    zip_kb = summary.get("zip_kb") or 0

    return (
        f"V5.4 {summary.get('workflow', 'SYSTEM 1')} REPORT\n"
        f"Time: {ts}\n"
        f"Run ID: {summary.get('run_id')}\n"
        f"Duration: {summary.get('duration_s')}s | Median: {summary.get('median_latency_ms')} ms | P95: {summary.get('p95_latency_ms')} ms\n\n"
        f"Companies: {summary.get('total_processed')} new | "
        f"Approved: {summary.get('approved')} | Quarantined: {summary.get('quarantined')} | Rejected: {summary.get('rejected')}\n"
        f"Jobs Found: {summary.get('jobs_published', 0)} | Founders: {summary.get('founders_count', 0)} | "
        f"Dupes Blocked: {summary.get('duplicate_jobs_blocked', 0)} | Failures: {summary.get('processing_failures', 0)}\n"
        f"{sb_line}\n"
        f"Archive: {summary.get('archive_successes', 0)}/{summary.get('archive_attempts', 0)} JSONs (R2: {r2_info}) | Zip: {zip_name} ({zip_kb} KB)"
        f"{reasons_block}"
    )


class TelegramReviewer:
    def __init__(
        self,
        bot_token: str | None = None,
        chat_id: str | None = None,
        retry_dir: Path = TG_RETRY_DIR,
        max_msgs_per_min: int = 18,
        max_individual_per_run: int = 8,
    ) -> None:
        self.bot_token = (bot_token if bot_token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
        self.chat_id = (chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")).strip()
        self.retry_dir = retry_dir
        self.max_msgs_per_min = max_msgs_per_min
        self.max_individual_per_run = max_individual_per_run
        self._sent_timestamps: list[float] = []

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def _throttle(self) -> None:
        now = time.time()
        self._sent_timestamps = [t for t in self._sent_timestamps if now - t < 60.0]
        if len(self._sent_timestamps) >= self.max_msgs_per_min:
            wait_s = max(0.05, 60.0 - (now - self._sent_timestamps[0]))
            time.sleep(min(wait_s, 1.0))  # bounded sleep in tests/batch
        self._sent_timestamps.append(time.time())

    def _queue_retry(self, kind: str, payload: dict[str, Any], error: str) -> str:
        self.retry_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{kind}_{len(list(self.retry_dir.glob('*.json')))}.json"
        dest = self.retry_dir / fname
        dest.write_text(json.dumps({"kind": kind, "payload": payload, "error": error, "queued_at": datetime.now(timezone.utc).isoformat()}, indent=2))
        return str(dest)

    def send_text(self, text: str, *, client: httpx.Client | None = None) -> dict[str, Any]:
        if not self.is_configured:
            q_path = self._queue_retry("message", {"text": text}, "telegram_not_configured")
            return {"ok": False, "status": "not_configured_queued", "retry_path": q_path}
        self._throttle()
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        try:
            c = client or httpx.Client(timeout=15.0)
            r = c.post(url, json={"chat_id": self.chat_id, "text": text[:3950], "disable_web_page_preview": True})
            if client is None:
                c.close()
            if r.status_code == 200 and r.json().get("ok"):
                return {"ok": True, "status": "delivered"}
            err = f"HTTP {r.status_code}: {r.text[:160]}"
        except Exception as exc:
            err = f"{type(exc).__name__}: {str(exc)[:140]}"
        q_path = self._queue_retry("message", {"text": text}, err)
        return {"ok": False, "status": "queued_retry", "error": err, "retry_path": q_path}

    def send_document(self, caption: str, file_path: Path, *, client: httpx.Client | None = None) -> dict[str, Any]:
        if not self.is_configured:
            q_path = self._queue_retry("document", {"caption": caption, "file_path": str(file_path)}, "telegram_not_configured")
            return {"ok": False, "status": "not_configured_queued", "retry_path": q_path}
        self._throttle()
        url = f"https://api.telegram.org/bot{self.bot_token}/sendDocument"
        try:
            c = client or httpx.Client(timeout=20.0)
            with open(file_path, "rb") as fh:
                r = c.post(url, data={"chat_id": self.chat_id, "caption": caption[:1000]}, files={"document": (file_path.name, fh, "application/json")})
            if client is None:
                c.close()
            if r.status_code == 200 and r.json().get("ok"):
                return {"ok": True, "status": "delivered_with_attachment"}
            err = f"HTTP {r.status_code}: {r.text[:160]}"
        except Exception as exc:
            err = f"{type(exc).__name__}: {str(exc)[:140]}"
        q_path = self._queue_retry("document", {"caption": caption, "file_path": str(file_path)}, err)
        return {"ok": False, "status": "queued_retry", "error": err, "retry_path": q_path}

    def send_daily_archive_zip(self, zip_path: Path, summary: dict[str, Any], *, client: httpx.Client | None = None) -> dict[str, Any]:
        """Send one compact daily .zip archive of all quarantined/rejected JSON logs via Telegram sendDocument."""
        caption = format_daily_summary(summary) + f"\nArchive Bundle: {zip_path.name} ({round(zip_path.stat().st_size / 1024, 1)} KB)"
        if not self.is_configured:
            q_path = self._queue_retry("document", {"caption": caption, "file_path": str(zip_path)}, "telegram_not_configured")
            return {"ok": False, "status": "not_configured_queued", "retry_path": q_path}
        self._throttle()
        url = f"https://api.telegram.org/bot{self.bot_token}/sendDocument"
        try:
            c = client or httpx.Client(timeout=25.0)
            with open(zip_path, "rb") as fh:
                r = c.post(url, data={"chat_id": self.chat_id, "caption": caption[:1000]}, files={"document": (zip_path.name, fh, "application/zip")})
            if client is None:
                c.close()
            if r.status_code == 200 and r.json().get("ok"):
                return {"ok": True, "status": "delivered_zip_bundle"}
            err = f"HTTP {r.status_code}: {r.text[:160]}"
        except Exception as exc:
            err = f"{type(exc).__name__}: {str(exc)[:140]}"
        q_path = self._queue_retry("document", {"caption": caption, "file_path": str(zip_path)}, err)
        return {"ok": False, "status": "queued_retry", "error": err, "retry_path": q_path}

    def send_concise_run_with_zip(
        self,
        summary: dict[str, Any],
        zip_path: Path | None,
        *,
        client: httpx.Client | None = None,
    ) -> dict[str, Any]:
        """Send ONLY 1 concise summary message + 1 full JSON .zip bundle (zero individual company spam)."""
        if zip_path and zip_path.exists():
            summary = {
                **summary,
                "zip_name": zip_path.name,
                "zip_kb": round(zip_path.stat().st_size / 1024.0, 1),
            }
        text = format_concise_run_summary(summary)
        msg_res = self.send_text(text, client=client)

        zip_res: dict[str, Any] = {"ok": False, "status": "no_zip"}
        if zip_path and zip_path.exists():
            caption = (
                f"Full V5.4 JSON Archive ({summary.get('run_id')})\n"
                f"Time: {summary.get('timestamp_utc')}\n"
                f"Records: {summary.get('total_processed')} | File: {zip_path.name} ({summary.get('zip_kb')} KB)"
            )
            if not self.is_configured:
                q_path = self._queue_retry("document", {"caption": caption, "file_path": str(zip_path)}, "telegram_not_configured")
                zip_res = {"ok": False, "status": "not_configured_queued", "retry_path": q_path}
            else:
                self._throttle()
                url = f"https://api.telegram.org/bot{self.bot_token}/sendDocument"
                try:
                    c = client or httpx.Client(timeout=30.0)
                    with open(zip_path, "rb") as fh:
                        r = c.post(
                            url,
                            data={"chat_id": self.chat_id, "caption": caption[:1000]},
                            files={"document": (zip_path.name, fh, "application/zip")},
                        )
                    if client is None:
                        c.close()
                    if r.status_code == 200 and r.json().get("ok"):
                        zip_res = {"ok": True, "status": "delivered_zip_bundle"}
                    else:
                        err = f"HTTP {r.status_code}: {r.text[:160]}"
                        q_path = self._queue_retry("document", {"caption": caption, "file_path": str(zip_path)}, err)
                        zip_res = {"ok": False, "status": "queued_retry", "error": err, "retry_path": q_path}
                except Exception as exc:
                    err = f"{type(exc).__name__}: {str(exc)[:140]}"
                    q_path = self._queue_retry("document", {"caption": caption, "file_path": str(zip_path)}, err)
                    zip_res = {"ok": False, "status": "queued_retry", "error": err, "retry_path": q_path}

        return {
            "mode": "concise_single_message_plus_zip",
            "telegram_configured": self.is_configured,
            "summary_message": msg_res,
            "zip_document": zip_res,
        }

    def dispatch_batch_notifications(
        self,
        archived_items: list[dict[str, Any]],
        daily_summary: dict[str, Any],
        run_id: str,
        *,
        client: httpx.Client | None = None,
    ) -> dict[str, Any]:
        """Anti-flooding batch dispatcher: send up to N priority alerts + grouped digest + daily summary."""
        # Prioritize novel/ATS/redirect cases for individual messages; group repetitive ones
        priority, repetitive = [], []
        seen_rc = Counter()
        for it in archived_items:
            rc = (it["payload"].get("reason_codes") or ["unspecified"])[0]
            seen_rc[rc] += 1
            if len(priority) < self.max_individual_per_run and (
                "ats" in rc or "redirect" in rc or seen_rc[rc] <= 2
            ):
                priority.append(it)
            else:
                repetitive.append(it)

        sent_ok = queued = 0
        for it in priority:
            msg = format_quarantine_message(it["payload"], it["meta"])
            lp = Path(it["meta"]["local_path"])
            if lp.exists() and lp.stat().st_size <= 45_000 and not it["meta"].get("r2_url"):
                res = self.send_document(msg, lp, client=client)
            else:
                res = self.send_text(msg, client=client)
            if res["ok"]:
                sent_ok += 1
            else:
                queued += 1

        if repetitive:
            res = self.send_text(format_grouped_digest(repetitive, run_id), client=client)
            sent_ok += 1 if res["ok"] else 0
            queued += 0 if res["ok"] else 1

        sum_res = self.send_text(format_daily_summary(daily_summary), client=client)
        sent_ok += 1 if sum_res["ok"] else 0
        queued += 0 if sum_res["ok"] else 1

        return {
            "total_archived_items": len(archived_items),
            "individual_alerts": len(priority),
            "grouped_items": len(repetitive),
            "messages_delivered": sent_ok,
            "messages_queued_retry": queued,
            "telegram_configured": self.is_configured,
        }

    def process_retry_queue(self, *, client: httpx.Client | None = None) -> dict[str, int]:
        if not self.retry_dir.exists():
            return {"pending": 0, "recovered": 0, "failed": 0}
        items = sorted(self.retry_dir.glob("*.json"))
        if not self.is_configured:
            return {"pending": len(items), "recovered": 0, "failed": len(items)}
        recovered = failed = 0
        for item in items:
            try:
                rec = json.loads(item.read_text(encoding="utf-8"))
                kind = rec.get("kind")
                pl = rec.get("payload") or {}
                if kind == "document" and pl.get("file_path") and Path(pl["file_path"]).exists():
                    url = f"https://api.telegram.org/bot{self.bot_token}/sendDocument"
                    c = client or httpx.Client(timeout=20.0)
                    with open(pl["file_path"], "rb") as fh:
                        r = c.post(url, data={"chat_id": self.chat_id, "caption": (pl.get("caption") or "")[:1000]}, files={"document": (Path(pl["file_path"]).name, fh, "application/json")})
                    if client is None:
                        c.close()
                    ok = r.status_code == 200 and r.json().get("ok")
                else:
                    url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
                    c = client or httpx.Client(timeout=15.0)
                    r = c.post(url, json={"chat_id": self.chat_id, "text": (pl.get("text") or "")[:3950], "disable_web_page_preview": True})
                    if client is None:
                        c.close()
                    ok = r.status_code == 200 and r.json().get("ok")
                if ok:
                    item.unlink()
                    recovered += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
        return {"pending": len(items), "recovered": recovered, "failed": failed}


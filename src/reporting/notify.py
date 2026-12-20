"""Full observability reporting: Gains, API & LLM Health Diagnostics, Accuracy vs. Coverage, Cost Monitoring, .zip Bundle."""
from __future__ import annotations

import json
import os
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from src.schemas import FounderRecord, JobRecord, RunReport, StartupRecord


def format_run_summary_markdown(r: RunReport) -> str:
    lines = [
        f"## Pipeline Run `{r.workflow_name}` (`{r.status}`)",
        f"- **Startups:** `{r.startups_total}` processed | **Gained (New):** `+{r.startups_gained}` | Skipped Fresh: `{r.startups_skipped_fresh}`",
        f"- **Jobs:** `{r.jobs_total}` polled | **Gained (New):** `+{r.jobs_gained}` | Updated: `{r.jobs_updated}` | Unchanged Skipped: `{r.jobs_skipped_unchanged}` | Closed: `{r.jobs_closed_detected}`",
        f"- **Founders:** `{r.founders_total}` processed | **Gained (New):** `+{r.founders_gained}`",
        f"- **News / Deals / Events:** News `+{r.news_gained}` | Deals `+{r.deals_gained}` | Events `+{r.events_gained}` (ETag 304 skips: `{r.feed_etag_skips}`)",
        f"- **Model & API Usage:** `jevos={r.cost.jevos_calls}` | `gliner={r.cost.gliner_batches}` | `aistudio={r.cost.aistudio_calls}` | `openrouter={r.cost.openrouter_calls}` | `jina={r.cost.jina_calls}` | `tavily={r.cost.tavily_calls}` | `tinyfish={r.cost.tinyfish_calls}` | **Est. Cost=`${r.cost.estimated_cost_usd:.4f}`** | Review Queue=`{r.review_queue_count}`",
        f"- **ATS Providers:** `{r.ats_providers}`",
        f"- **Field Coverage %:** `{r.coverage_pct}`",
    ]
    if r.zip_bundle_path:
        lines.append(f"- **Archive Bundle:** `{r.zip_bundle_path}`")
    if r.api_diagnostics:
        lines.append("\n### APIs, Scrapers & LLMs Status")
        lines.append("| Service | Category | Status | Calls | Hits | Failures | Detail / Why |")
        lines.append("|---|---|---|---:|---:|---:|---|")
        for k in sorted(r.api_diagnostics):
            d = r.api_diagnostics[k]
            why = d.last_error or d.note or ""
            lines.append(f"| `{d.name}` | {d.category} | `{d.status}` | {d.calls} | {d.hits} | {d.failures} | {why[:100]} |")
    if r.accuracy_metrics:
        lines.append("\n### Field Accuracy vs. Field Coverage (Automated Benchmark & Self-Consistency)")
        lines.append("| Field | Coverage % | Precision | Recall | F1-Score | Exact Acc | Support | Review % |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for fn, m in r.accuracy_metrics.items():
            lines.append(
                f"| `{fn}` | {m.coverage_pct:.1f}% | {m.precision:.3f} | {m.recall:.3f} | **{m.f1:.3f}** | {m.accuracy:.3f} | {m.support} | {m.route_review_pct:.1f}% |"
            )
    if r.errors:
        lines.append(f"\n- **Errors ({len(r.errors)}):** " + "; ".join(r.errors[:8]))
    return "\n".join(lines)


def export_run_zip_bundle(
    report: RunReport,
    startups: list[StartupRecord],
    jobs: list[JobRecord],
    founders: list[FounderRecord],
    out_dir: str | Path = "artifacts",
) -> str:
    """Save compressed .zip archive with full run diagnostics, API/LLM status, gains/misses, and entity payloads."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    zpath = out_path / f"run_{report.workflow_name}_{ts}.zip"
    report.zip_bundle_path = str(zpath)

    api_status = {k: v.model_dump(mode="json") for k, v in sorted(report.api_diagnostics.items())}
    gains_and_misses = {
        "totals": {
            "startups_processed": report.startups_total,
            "startups_gained": report.startups_gained,
            "startups_skipped_fresh": report.startups_skipped_fresh,
            "jobs_polled": report.jobs_total,
            "jobs_gained": report.jobs_gained,
            "jobs_updated": report.jobs_updated,
            "jobs_skipped_unchanged": report.jobs_skipped_unchanged,
            "jobs_closed_detected": report.jobs_closed_detected,
            "founders_processed": report.founders_total,
            "founders_gained": report.founders_gained,
            "news_gained": report.news_gained,
            "deals_gained": report.deals_gained,
            "events_gained": report.events_gained,
            "feed_etag_skips": report.feed_etag_skips,
        },
        "zero_job_startups": [
            {"domain": o.domain, "name": o.name, "why": o.why_no_jobs}
            for o in report.startup_outcomes if o.jobs_found == 0
        ],
        "zero_founder_startups": [
            {"domain": o.domain, "name": o.name, "why": o.why_no_founders}
            for o in report.startup_outcomes if o.founders_found == 0
        ],
        "per_startup_outcomes": [o.model_dump(mode="json") for o in report.startup_outcomes],
    }

    with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("SUMMARY.md", format_run_summary_markdown(report))
        zf.writestr("api_and_llm_status.json", json.dumps(api_status, indent=2))
        zf.writestr("gains_and_misses.json", json.dumps(gains_and_misses, indent=2))
        zf.writestr("report.json", json.dumps(report.model_dump(mode="json"), indent=2))
    return str(zpath)


async def send_telegram_report(client: httpx.AsyncClient, r: RunReport) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        r.record_api("telegram", "notify", skipped_no_key=True, note="TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set")
        return False
    f1_summary = ", ".join(f"{k}:F1={v.f1:.2f}" for k, v in r.accuracy_metrics.items()) or "n/a"
    text = (
        f"🚀 *Startup Jobs v6 `{r.workflow_name}`*\n"
        f"Status: `{r.status}` | Cost: `${r.cost.estimated_cost_usd:.4f}`\n"
        f"Startups: `{r.startups_total}` (`+{r.startups_gained}` new) | Jobs: `{r.jobs_total}` (`+{r.jobs_gained}` new, `{r.jobs_closed_detected}` closed) | Founders: `{r.founders_total}` (`+{r.founders_gained}` new)\n"
        f"News: `+{r.news_gained}` | Deals: `+{r.deals_gained}` | Events: `+{r.events_gained}`\n"
        f"Models: `jevos={r.cost.jevos_calls}` `gliner={r.cost.gliner_batches}` `ai={r.cost.aistudio_calls + r.cost.openrouter_calls}` | Review: `{r.review_queue_count}`\n"
        f"Accuracy: `{f1_summary}`"
    )
    ok = False
    try:
        resp = await client.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
            timeout=15,
        )
        ok = resp.status_code == 200
        if ok and r.zip_bundle_path and Path(r.zip_bundle_path).exists():
            with open(r.zip_bundle_path, "rb") as fh:
                await client.post(
                    f"https://api.telegram.org/bot{token}/sendDocument",
                    data={"chat_id": chat_id, "caption": f"Full diagnostics & data bundle: {r.workflow_name}"},
                    files={"document": (Path(r.zip_bundle_path).name, fh, "application/zip")},
                    timeout=30,
                )
        r.record_api("telegram", "notify", ok=ok, error=None if ok else f"HTTP {resp.status_code}")
    except Exception as exc:
        r.record_api("telegram", "notify", ok=False, error=str(exc))
    return ok


async def log_to_notion(client: httpx.AsyncClient, r: RunReport) -> bool:
    token = os.getenv("NOTION_API_KEY")
    db_id = os.getenv("NOTION_RUNS_DB_ID")
    if not token or not db_id:
        r.record_api("notion", "notify", skipped_no_key=True, note="NOTION_API_KEY or NOTION_RUNS_DB_ID not set")
        return False
    payload: dict[str, Any] = {
        "parent": {"database_id": db_id},
        "properties": {
            "Name": {"title": [{"text": {"content": f"Run {r.workflow_name} (+{r.jobs_gained} jobs, +{r.founders_gained} founders)"}}]},
            "Startups": {"number": r.startups_total},
            "Jobs": {"number": r.jobs_total},
            "Founders": {"number": r.founders_total},
            "Review Queue": {"number": r.review_queue_count},
        },
        "children": [
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"type": "text", "text": {"content": format_run_summary_markdown(r)[:1900]}}]},
            }
        ],
    }
    try:
        resp = await client.post(
            "https://api.notion.com/v1/pages",
            headers={
                "Authorization": f"Bearer {token}",
                "Notion-Version": "2022-06-28",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15,
        )
        ok = resp.status_code in (200, 201)
        r.record_api("notion", "notify", ok=ok, error=None if ok else f"HTTP {resp.status_code}")
        return ok
    except Exception as exc:
        r.record_api("notion", "notify", ok=False, error=str(exc))
        return False

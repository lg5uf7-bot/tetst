"""Post-run observability notifications: Notion Run Reports + Telegram Alerts (+ optional Linear)."""

from __future__ import annotations

import html
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .config import RunTelemetry, Settings

NOTION_API_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2025-09-03"
NOTION_LEGACY_VERSION = "2022-06-28"

_TEMPLATE_NOTES_RE = re.compile(
    r"\n*(?:---\s*\n+)?\+\+\+\s*Template rendering notes[\s\S]*?\+\+\+\s*$",
    re.I,
)

_DEFAULT_TEMPLATE = """> [!{{status_callout}}]
> **{{status_emoji}} {{status_upper}} · {{started_date}}**
>
> {{system_label}} · `{{workflow_name}}` · Trigger: `{{trigger_type}}` · **{{duration_seconds}}s**
>
> {{github_run_link}}

**Run window (UTC)** · {{started_at}} → {{finished_at}}

## What needs attention

{{errors_section}}

## What the pipeline did

{{data_summary_table}}

## Model usage & limits

| Successful calls | Failed calls | Rate limits (429) | Timeouts |
| -- | -- | -- | -- |
| {{llm_ok}} | {{llm_failed}} | {{rate_limit_hits}} | {{timeout_hits}} |

| Prompt tokens | Completion tokens | Total tokens |
| -- | -- | -- |
| {{prompt_tokens}} | {{completion_tokens}} | {{total_tokens}} |

**Router models:** {{router_models}}

+++ Per-model breakdown

{{models_table}}

+++

## External service health

{{tools_table}}

## Startup execution trace

+++ All startups · per-startup results

{{startups_table}}

+++
"""


def _github_run_context() -> tuple[str, str]:
    run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").strip()
    event = os.environ.get("GITHUB_EVENT_NAME", "manual").strip() or "manual"
    url = f"{server}/{repo}/actions/runs/{run_id}" if (repo and run_id) else ""
    return url, event


def build_run_context(
    *,
    workflow_name: str,
    status: str,
    started_ts: float,
    started_at_iso: str,
    telemetry: RunTelemetry,
    metrics: dict[str, Any],
    fatal_error: str = "",
) -> dict[str, Any]:
    finished_dt = datetime.now(timezone.utc)
    finished_at_iso = finished_dt.isoformat()
    duration_s = round(max(0.0, finished_dt.timestamp() - started_ts), 2)
    run_url, trigger_type = _github_run_context()

    status_emoji = {"success": "✅", "partial_failure": "⚠️", "failed": "❌"}.get(status, "ℹ️")
    status_callout = {"success": "TIP", "partial_failure": "WARNING", "failed": "CAUTION"}.get(status, "NOTE")
    system_label = (
        "System 1: Daily Startup Discovery"
        if workflow_name == "discover_daily"
        else "System 2: Jobs & Hash-Gated Stale Refresh"
    )

    return {
        "workflow_name": workflow_name,
        "system_label": system_label,
        "status": status,
        "status_upper": status.upper(),
        "status_emoji": status_emoji,
        "status_callout": status_callout,
        "started_at": started_at_iso,
        "started_date": started_at_iso[:10],
        "finished_at": finished_at_iso,
        "duration_seconds": duration_s,
        "github_run_url": run_url,
        "trigger_type": trigger_type,
        "metrics": dict(metrics or {}),
        "telemetry": telemetry,
        "fatal_error": (fatal_error or "").strip(),
    }


# ---------------------------------------------------------------------------
# Notion Run Report Builder & API Publisher (Approved Design)
# ---------------------------------------------------------------------------


def _n_text(
    content: str,
    *,
    bold: bool = False,
    italic: bool = False,
    code: bool = False,
    color: str = "default",
    link: str | None = None,
) -> dict[str, Any]:
    txt = str(content if content is not None else "")[:1950]
    item: dict[str, Any] = {
        "type": "text",
        "text": {"content": txt, "link": {"url": link} if link else None},
    }
    ann: dict[str, Any] = {}
    if bold:
        ann["bold"] = True
    if italic:
        ann["italic"] = True
    if code:
        ann["code"] = True
    if color and color != "default":
        ann["color"] = color
    if ann:
        item["annotations"] = ann
    return item


def _n_table(
    headers: list[str],
    rows: list[list[dict[str, Any]]],
    *,
    has_column_header: bool = True,
) -> dict[str, Any]:
    header_row = {
        "type": "table_row",
        "table_row": {"cells": [[_n_text(h)] for h in headers]},
    }
    body_rows = [
        {"type": "table_row", "table_row": {"cells": row}}
        for row in rows
    ]
    return {
        "object": "block",
        "type": "table",
        "table": {
            "table_width": len(headers),
            "has_column_header": has_column_header,
            "has_row_header": False,
            "children": [header_row, *body_rows],
        },
    }


def _n_heading2(text: str) -> dict[str, Any]:
    return {"object": "block", "type": "heading_2", "heading_2": {"rich_text": [_n_text(text)]}}


def _n_divider() -> dict[str, Any]:
    return {"object": "block", "type": "divider", "divider": {}}


def build_notion_run_title(ctx: dict[str, Any]) -> str:
    short_sys = "System 1 · Daily Startup Discovery" if ctx["workflow_name"] == "discover_daily" else "System 2 · Daily Refresh"
    return f"{ctx['status_emoji']} {short_sys} — {ctx['started_date']} ({ctx['started_at'][11:16]} UTC)"[:180]


def build_notion_page_properties(ctx: dict[str, Any]) -> dict[str, Any]:
    """Typed properties matching the Notion Pipeline Runs database schema."""
    t: RunTelemetry = ctx["telemetry"]
    m = ctx.get("metrics") or {}
    err_count = (1 if ctx.get("fatal_error") else 0) + len(t.llm_errors) + len(t.tool_errors)
    wf_option = "System 1 (discover_daily)" if ctx["workflow_name"] == "discover_daily" else "System 2 (refresh_due)"
    trig = str(ctx.get("trigger_type") or "manual")
    if trig not in ("schedule", "workflow_dispatch", "manual"):
        trig = "manual"
    run_url = (ctx.get("github_run_url") or "").strip()

    props: dict[str, Any] = {
        "Run Title": {"title": [_n_text(build_notion_run_title(ctx))]},
        "Workflow": {"select": {"name": wf_option}},
        "Status": {"select": {"name": ctx["status_upper"]}},
        "Trigger": {"select": {"name": trig}},
        "Started At": {"date": {"start": ctx["started_at"], "end": None}},
        "Duration": {"number": float(ctx["duration_seconds"])},
        "Startups": {"number": int(m.get("startups_synced") or 0)},
        "Founders": {"number": int(m.get("founders_synced") or 0)},
        "Jobs Opened": {"number": int(m.get("jobs_opened") or 0)},
        "Jobs Closed": {"number": int(m.get("jobs_closed") or 0)},
        "Total Tokens": {"number": int(t.total_tokens or 0)},
        "Errors": {"number": int(err_count)},
    }
    if run_url.startswith("http"):
        props["GitHub Run"] = {"url": run_url}
    return props


def build_notion_report_blocks(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Build structured Notion blocks covering all A-F sections matching the approved preview."""
    t: RunTelemetry = ctx["telemetry"]
    m = ctx.get("metrics") or {}
    blocks: list[dict[str, Any]] = []

    # --- A. Status Hero Callout ---
    hero_bg = {"success": "green_background", "partial_failure": "yellow_background", "failed": "red_background"}.get(
        ctx["status"], "blue_background"
    )
    run_url = (ctx.get("github_run_url") or "").strip()
    meta_rich: list[dict[str, Any]] = [
        _n_text("Workflow: ", bold=True),
        _n_text(ctx["workflow_name"], code=True),
        _n_text("   |   Trigger: "),
        _n_text(str(ctx.get("trigger_type") or "manual"), code=True),
        _n_text("   |   Duration: "),
        _n_text(f"{ctx['duration_seconds']}s", bold=True),
        _n_text("   |   "),
        _n_text("GitHub Run ↗", bold=True, link=run_url) if run_url.startswith("http") else _n_text("local run", italic=True),
    ]
    blocks.append(
        {
            "object": "block",
            "type": "callout",
            "callout": {
                "color": hero_bg,
                "icon": {"type": "emoji", "emoji": ctx["status_emoji"]},
                "rich_text": [_n_text(f"{ctx['system_label']} · {ctx['status_upper']} · {ctx['started_date']}", bold=True)],
                "children": [
                    {"object": "block", "type": "paragraph", "paragraph": {"rich_text": meta_rich}},
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {
                            "rich_text": [
                                _n_text("UTC Window: ", bold=True),
                                _n_text(f"{ctx['started_at']} → {ctx['finished_at']}", code=True),
                            ]
                        },
                    },
                ],
            },
        }
    )
    blocks.append(_n_divider())

    # --- E. 01 · Errors & Warnings ---
    blocks.append(_n_heading2("01 · Errors & Warnings"))
    err_children: list[dict[str, Any]] = []
    if ctx.get("fatal_error"):
        err_children.append(
            {
                "object": "block",
                "type": "bulleted_list_item",
                "bulleted_list_item": {"rich_text": [_n_text("Fatal Error: ", bold=True), _n_text(ctx["fatal_error"], code=True)]},
            }
        )
    if t.llm_errors:
        llm_rich: list[dict[str, Any]] = [_n_text(f"LLM Errors ({len(t.llm_errors)}): ", bold=True)]
        for idx, err in enumerate(t.llm_errors[:8]):
            if idx:
                llm_rich.append(_n_text("  ·  "))
            llm_rich.append(_n_text(err, code=True))
        err_children.append({"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": llm_rich}})
    if t.tool_errors:
        tool_rich: list[dict[str, Any]] = [_n_text(f"Tool / API Errors ({len(t.tool_errors)}): ", bold=True)]
        for idx, err in enumerate(t.tool_errors[:10]):
            if idx:
                tool_rich.append(_n_text("  ·  "))
            tool_rich.append(_n_text(err, code=True))
        err_children.append({"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": tool_rich}})

    if err_children:
        total_issues = (1 if ctx.get("fatal_error") else 0) + len(t.llm_errors) + len(t.tool_errors)
        blocks.append(
            {
                "object": "block",
                "type": "callout",
                "callout": {
                    "color": "red_background",
                    "icon": {"type": "emoji", "emoji": "🚨"},
                    "rich_text": [_n_text(f"{total_issues} Issue(s) Detected — Fatal crashes + unique LLM & Tool/API errors", bold=True)],
                    "children": err_children,
                },
            }
        )
    else:
        blocks.append(
            {
                "object": "block",
                "type": "callout",
                "callout": {
                    "color": "green_background",
                    "icon": {"type": "emoji", "emoji": "✅"},
                    "rich_text": [_n_text("No errors reported.", bold=True)],
                },
            }
        )
    blocks.append(_n_divider())

    # --- B. 02 · Pipeline Data Counts ---
    blocks.append(_n_heading2("02 · Pipeline Data Counts"))
    label_map = [
        ("startups_target", "Startups Targeted", "default"),
        ("startups_synced", "Startups Synced / Updated", "default"),
        ("startups_failed", "Startups Failed / Skipped", "red"),
        ("founders_synced", "Founders Upserted / Updated", "default"),
        ("boards_polled", "ATS Boards Polled", "default"),
        ("jobs_opened", "Jobs Opened", "green"),
        ("jobs_updated", "Jobs Updated", "default"),
        ("jobs_closed", "Jobs Closed", "default"),
        ("review_queue", "ATS Review Queue Added", "default"),
    ]
    data_rows: list[list[dict[str, Any]]] = []
    for key, label, col in label_map:
        if key in m:
            val = int(m[key] or 0)
            use_col = col if (val > 0 and col != "default") else "default"
            data_rows.append([[_n_text(label)], [_n_text(f"{val:,}", bold=True, color=use_col)]])
    if data_rows:
        blocks.append(_n_table(["Metric", "Count"], data_rows))
    else:
        blocks.append({"object": "block", "type": "paragraph", "paragraph": {"rich_text": [_n_text("No data metrics recorded.", italic=True)]}})
    blocks.append(_n_divider())

    # --- C. 03 · LLM Models, Tokens & Limits ---
    blocks.append(_n_heading2("03 · LLM Models, Tokens & Limits"))
    blocks.append(
        _n_table(
            ["Calls OK", "Calls Failed", "Rate Limits (429)", "Timeouts", "Prompt Tokens", "Completion Tokens", "Total Tokens"],
            [
                [
                    [_n_text(f"{t.llm_ok:,}", bold=True, color="green" if t.llm_ok else "default")],
                    [_n_text(f"{t.llm_failed:,}", bold=True, color="red" if t.llm_failed else "default")],
                    [_n_text(f"{t.rate_limit_hits:,}", bold=True, color="orange" if t.rate_limit_hits else "default")],
                    [_n_text(f"{t.timeout_hits:,}", bold=True, color="orange" if t.timeout_hits else "default")],
                    [_n_text(f"{t.prompt_tokens_total:,}")],
                    [_n_text(f"{t.completion_tokens_total:,}")],
                    [_n_text(f"{t.total_tokens:,}", bold=True)],
                ]
            ],
        )
    )
    chain_str = " -> ".join(t.router_models_configured) if t.router_models_configured else "none (deterministic)"
    blocks.append(
        {
            "object": "block",
            "type": "paragraph",
            "paragraph": {"rich_text": [_n_text("Router Chain: ", bold=True), _n_text(chain_str, code=True)]},
        }
    )

    all_models = sorted(set(t.tokens_by_model.keys()) | set(t.models_used.keys()))
    if all_models:
        model_rows: list[list[dict[str, Any]]] = []
        for mdl in all_models[:90]:
            b = t.tokens_by_model.get(mdl, {})
            calls = max(int(b.get("calls") or 0), int(t.models_used.get(mdl) or 0))
            errs = int(b.get("errors") or 0)
            rls = int(b.get("rate_limits") or 0)
            tos = int(b.get("timeouts") or 0)
            model_rows.append(
                [
                    [_n_text(mdl, code=True)],
                    [_n_text(str(calls))],
                    [_n_text(f"{int(b.get('prompt_tokens') or 0):,}")],
                    [_n_text(f"{int(b.get('completion_tokens') or 0):,}")],
                    [_n_text(f"{int(b.get('total_tokens') or 0):,}")],
                    [_n_text(str(errs), bold=bool(errs), color="red" if errs else "default")],
                    [_n_text(str(rls), bold=bool(rls), color="orange" if rls else "default")],
                    [_n_text(str(tos), bold=bool(tos), color="orange" if tos else "default")],
                ]
            )
        blocks.append(
            _n_table(
                ["Model", "Calls", "Prompt Tok", "Completion Tok", "Total Tok", "Errors", "429s", "Timeouts"],
                model_rows,
            )
        )
    blocks.append(_n_divider())

    # --- D. 04 · Tools & External APIs Health ---
    blocks.append(_n_heading2("04 · Tools & External APIs Health"))
    if t.tool_stats:
        ordered_tools = sorted(t.tool_stats.items(), key=lambda kv: (-int(kv[1].get("errors") or 0), kv[0]))
        err_tools = sum(1 for _, st in ordered_tools if int(st.get("errors") or 0) > 0)
        ok_tools = len(ordered_tools) - err_tools
        tool_rows: list[list[dict[str, Any]]] = []
        for tool, st in ordered_tools[:95]:
            calls = int(st.get("calls") or 0)
            ok = int(st.get("ok") or 0)
            err = int(st.get("errors") or 0)
            rate = f"{(ok / calls) * 100:.1f}%" if calls else "—"
            tool_rows.append(
                [
                    [_n_text(tool, code=True)],
                    [_n_text(str(calls))],
                    [_n_text(str(ok))],
                    [_n_text(str(err), bold=bool(err), color="red" if err else "default")],
                    [_n_text(rate)],
                ]
            )
        summary_lbl = (
            f"{len(ordered_tools)} Tools Tracked · {err_tools} Warnings · {ok_tools} Healthy"
            if err_tools
            else f"{len(ordered_tools)} Tools Tracked · All Healthy (100%)"
        )
        blocks.append(
            {
                "object": "block",
                "type": "toggle",
                "toggle": {
                    "rich_text": [_n_text(summary_lbl, bold=True)],
                    "children": [_n_table(["Tool / API", "Calls", "OK", "Errors", "Success Rate"], tool_rows)],
                },
            }
        )
    else:
        blocks.append({"object": "block", "type": "paragraph", "paragraph": {"rich_text": [_n_text("No external tool calls recorded.", italic=True)]}})
    blocks.append(_n_divider())

    # --- F. 05 · Per-Startup Execution Trace ---
    blocks.append(_n_heading2("05 · Per-Startup Execution Trace"))
    if t.startup_traces:
        ordered_tr = sorted(t.startup_traces, key=lambda tr: (0 if tr.get("status") != "ok" else 1))
        trace_rows: list[list[dict[str, Any]]] = []
        for tr in ordered_tr[:500]:
            ats = tr.get("ats_provider") or tr.get("careers_type") or "—"
            models = ", ".join(md.replace("llm:", "") for md in (tr.get("llm_sources") or [])) or "—"
            st_val = str(tr.get("status") or "ok")
            if tr.get("error"):
                st_cell = [_n_text(f"FAILED: {str(tr['error'])[:60]}", bold=True, color="red")]
            elif st_val != "ok":
                st_cell = [_n_text(st_val.upper(), bold=True, color="red")]
            else:
                st_cell = [_n_text("OK", color="green")]

            trace_rows.append(
                [
                    [_n_text(str(tr.get("domain") or ""), bold=True)],
                    [_n_text(str(tr.get("yc_batch") or "—"))],
                    st_cell,
                    [_n_text(f"{tr.get('duration_s', 0)}s")],
                    [_n_text(str(tr.get("category") or "—"))],
                    [_n_text(str(ats))],
                    [_n_text(str(tr.get("jobs", 0)))],
                    [_n_text(str(tr.get("founders", 0)))],
                    [_n_text(str(tr.get("emails", 0)))],
                    [_n_text(models[:120])],
                ]
            )
        # Notion caps table.children at 100 rows (1 header + <=95 data rows per table)
        headers = ["Domain", "Batch", "Status / Error", "Duration", "Category", "Careers / ATS", "Jobs", "Founders", "Emails", "Models"]
        for offset in range(0, len(trace_rows), 95):
            chunk = trace_rows[offset : offset + 95]
            blocks.append(_n_table(headers, chunk))
        if len(ordered_tr) > 500:
            blocks.append(
                {
                    "object": "block",
                    "type": "paragraph",
                    "paragraph": {"rich_text": [_n_text(f"...and {len(ordered_tr) - 500} more startups.", italic=True)]},
                }
            )
    else:
        blocks.append(
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [_n_text("No per-startup traces recorded in this run.", italic=True)]},
            }
        )

    return blocks


async def push_notion_report(
    cfg: Settings,
    ctx: dict[str, Any],
) -> tuple[bool, str, str]:
    """Create a Notion run report page inside NOTION_DATABASE_ID (or NOTION_PARENT_PAGE_ID)."""
    if not cfg.notion_api_key:
        return False, "", "not_configured"
    if not cfg.notion_database_id and not cfg.notion_parent_page_id:
        return False, "", "missing_notion_target"

    headers = {
        "Authorization": f"Bearer {cfg.notion_api_key}",
        "Content-Type": "application/json",
        "Notion-Version": NOTION_VERSION,
    }
    blocks = build_notion_report_blocks(ctx)
    first_batch = blocks[:90]
    rest_blocks = blocks[90:]
    icon_obj = {"type": "emoji", "emoji": ctx["status_emoji"]}

    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            parent_obj: dict[str, Any]
            props_obj: dict[str, Any]

            if cfg.notion_database_id:
                db_id = cfg.notion_database_id.strip()
                ds_id = ""
                db_resp = await client.get(f"{NOTION_API_BASE}/databases/{db_id}", headers=headers)
                if db_resp.status_code == 200:
                    data_sources = (db_resp.json() or {}).get("data_sources") or []
                    if data_sources and data_sources[0].get("id"):
                        ds_id = str(data_sources[0]["id"])
                if ds_id:
                    parent_obj = {"type": "data_source_id", "data_source_id": ds_id}
                else:
                    # Fallback for Notion workspaces / versions expecting database_id
                    headers["Notion-Version"] = NOTION_LEGACY_VERSION
                    parent_obj = {"database_id": db_id}
                props_obj = build_notion_page_properties(ctx)
            else:
                parent_obj = {"page_id": cfg.notion_parent_page_id.strip()}
                props_obj = {"title": [_n_text(build_notion_run_title(ctx))]}

            create_payload = {
                "parent": parent_obj,
                "icon": icon_obj,
                "properties": props_obj,
                "children": first_batch,
            }
            r = await client.post(f"{NOTION_API_BASE}/pages", headers=headers, json=create_payload)
            if r.status_code not in (200, 201):
                return False, "", f"HTTP {r.status_code}: {r.text[:260]}"

            page = r.json()
            page_id = str(page.get("id") or "")
            page_url = str(page.get("url") or "")

            for offset in range(0, len(rest_blocks), 90):
                chunk = rest_blocks[offset : offset + 90]
                if page_id and chunk:
                    ar = await client.patch(
                        f"{NOTION_API_BASE}/blocks/{page_id}/children",
                        headers=headers,
                        json={"children": chunk},
                    )
                    if ar.status_code not in (200, 201):
                        print(f"[warn] Notion append chunk failed: HTTP {ar.status_code}: {ar.text[:180]}")

            return True, page_url, ""
    except Exception as exc:
        return False, "", str(exc)[:240]


# ---------------------------------------------------------------------------
# Optional Linear Run Report Renderer & Publisher
# ---------------------------------------------------------------------------


def _format_data_summary_table(ctx: dict[str, Any]) -> str:
    m = ctx.get("metrics") or {}
    rows = ["| Metric | Count |", "|---|---|"]
    label_map = [
        ("startups_target", "Startups Targeted"),
        ("startups_synced", "Startups Synced / Updated"),
        ("startups_failed", "Startups Failed / Skipped"),
        ("founders_synced", "Founders Upserted / Updated"),
        ("boards_polled", "ATS Boards Polled"),
        ("jobs_opened", "Jobs Opened"),
        ("jobs_updated", "Jobs Updated"),
        ("jobs_closed", "Jobs Closed"),
        ("review_queue", "ATS Review Queue Added"),
    ]
    for key, label in label_map:
        if key in m:
            val = m[key]
            rows.append(f"| {label} | `{val if val is not None else '—'}` |")
    return "\n".join(rows) if len(rows) > 2 else "_No data metrics recorded._"


def _format_models_table(t: RunTelemetry) -> str:
    if not t.tokens_by_model and not t.models_used:
        return "_No LLM calls executed in this run (0-LLM mode)._"
    rows = [
        "| Model | Calls | Prompt Tok | Completion Tok | Total Tok | Errors | 429s | Timeouts |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    all_models = sorted(set(t.tokens_by_model.keys()) | set(t.models_used.keys()))
    for m in all_models:
        b = t.tokens_by_model.get(m, {})
        calls = max(int(b.get("calls") or 0), int(t.models_used.get(m) or 0))
        rows.append(
            f"| `{m}` | {calls} | {b.get('prompt_tokens', 0)} | {b.get('completion_tokens', 0)} | "
            f"{b.get('total_tokens', 0)} | {b.get('errors', 0)} | {b.get('rate_limits', 0)} | {b.get('timeouts', 0)} |"
        )
    return "\n".join(rows)


def _format_tools_table(t: RunTelemetry) -> str:
    if not t.tool_stats:
        return "_No external tool calls recorded._"
    rows = [
        "| Tool / API | Calls | OK | Errors | Success Rate |",
        "|---|---:|---:|---:|---:|",
    ]
    ordered = sorted(
        t.tool_stats.items(),
        key=lambda kv: (-int(kv[1].get("errors") or 0), kv[0]),
    )
    for tool, s in ordered:
        calls = int(s.get("calls") or 0)
        ok = int(s.get("ok") or 0)
        err = int(s.get("errors") or 0)
        rate = f"{round((ok / calls) * 100)}%" if calls else "—"
        rows.append(f"| `{tool}` | {calls} | {ok} | {err} | {rate} |")
    return "\n".join(rows)


def _format_errors_section(ctx: dict[str, Any]) -> str:
    t: RunTelemetry = ctx["telemetry"]
    parts: list[str] = []
    if ctx.get("fatal_error"):
        parts.append(f"**Fatal Error**\n- `{ctx['fatal_error']}`")
    if t.llm_errors:
        parts.append("**LLM Errors**\n" + "\n".join(f"- `{e}`" for e in t.llm_errors))
    if t.tool_errors:
        parts.append("**Tool / API Errors**\n" + "\n".join(f"- `{e}`" for e in t.tool_errors))
    return "\n\n".join(parts) if parts else "No errors reported."


def _format_startups_table(t: RunTelemetry) -> str:
    if not t.startup_traces:
        return "_No per-startup traces recorded for this run._"
    rows = [
        "| Domain | Batch | Status | Duration | Category | Careers / ATS | Jobs | Founders | Emails | Models |",
        "|---|---|---|---:|---|---|---:|---:|---:|---|",
    ]
    ordered = sorted(t.startup_traces, key=lambda tr: (0 if tr.get("status") != "ok" else 1))
    for tr in ordered[:500]:
        ats = tr.get("ats_provider") or tr.get("careers_type") or "—"
        models = ", ".join(m.replace("llm:", "") for m in (tr.get("llm_sources") or [])) or "—"
        err = f" ({tr['error'][:50]})" if tr.get("error") else ""
        rows.append(
            f"| `{tr.get('domain', '')}` | {tr.get('yc_batch', '—')} | {tr.get('status', 'ok')}{err} | "
            f"{tr.get('duration_s', 0)}s | {tr.get('category', '—')} | {ats} | "
            f"{tr.get('jobs', 0)} | {tr.get('founders', 0)} | {tr.get('emails', 0)} | `{models}` |"
        )
    if len(ordered) > 500:
        rows.append(f"\n_...and {len(ordered) - 500} more startups._")
    return "\n".join(rows)


def render_linear_report(
    ctx: dict[str, Any],
    template_path: str = "",
    template_override: str = "",
) -> tuple[str, str]:
    """Render Linear document title + Markdown body from live Linear doc or local template."""
    t: RunTelemetry = ctx["telemetry"]
    tpl_text = _DEFAULT_TEMPLATE
    if template_override.strip():
        tpl_text = template_override
    elif template_path:
        p = Path(template_path)
        if not p.is_absolute():
            p = Path(__file__).resolve().parent.parent / p
        if p.is_file():
            tpl_text = p.read_text(encoding="utf-8")

    tpl_text = _TEMPLATE_NOTES_RE.sub("", tpl_text).strip()
    tpl_text = tpl_text.replace("[!NOTE]", "[!{{status_callout}}]")
    tpl_text = tpl_text.replace("<%7B%7Bgithub_run_url%7D%7D>", "{{github_run_url}}")

    run_url = ctx.get("github_run_url") or ""
    run_link = f"[GitHub Run]({run_url})" if run_url else "`local`"
    replacements = {
        "workflow_name": str(ctx["workflow_name"]),
        "system_label": str(ctx["system_label"]),
        "status": str(ctx["status"]),
        "status_upper": str(ctx["status_upper"]),
        "status_emoji": str(ctx["status_emoji"]),
        "status_callout": str(ctx["status_callout"]),
        "started_at": str(ctx["started_at"]),
        "started_date": str(ctx["started_date"]),
        "finished_at": str(ctx["finished_at"]),
        "duration_seconds": str(ctx["duration_seconds"]),
        "github_run_url": run_url or "local",
        "github_run_link": run_link,
        "trigger_type": str(ctx.get("trigger_type") or "manual"),
        "llm_ok": str(t.llm_ok),
        "llm_failed": str(t.llm_failed),
        "rate_limit_hits": str(t.rate_limit_hits),
        "timeout_hits": str(t.timeout_hits),
        "prompt_tokens": str(t.prompt_tokens_total),
        "completion_tokens": str(t.completion_tokens_total),
        "total_tokens": str(t.total_tokens),
        "router_models": " -> ".join(t.router_models_configured) if t.router_models_configured else "none",
        "data_summary_table": _format_data_summary_table(ctx),
        "models_table": _format_models_table(t),
        "tools_table": _format_tools_table(t),
        "errors_section": _format_errors_section(ctx),
        "startups_table": _format_startups_table(t),
    }

    rendered = tpl_text
    for k, v in replacements.items():
        rendered = rendered.replace(f"{{{{{k}}}}}", v)

    title = (
        f"{ctx['status_emoji']} {ctx['workflow_name']} | {ctx['started_at'][:16].replace('T', ' ')} UTC "
        f"({ctx['status_upper']})"
    )
    return title[:180], rendered


async def fetch_linear_template_document(cfg: Settings) -> str:
    """Optionally pull live Markdown template from a Linear document (LINEAR_TEMPLATE_DOCUMENT_ID)."""
    if not cfg.linear_api_key or not cfg.linear_template_document_id:
        return ""
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            r = await client.post(
                "https://api.linear.app/graphql",
                headers={"Authorization": cfg.linear_api_key, "Content-Type": "application/json"},
                json={
                    "query": "query GetTpl($id: String!) { document(id: $id) { content } }",
                    "variables": {"id": cfg.linear_template_document_id},
                },
            )
            if r.status_code == 200:
                doc = ((r.json().get("data") or {}).get("document")) or {}
                return str(doc.get("content") or "")
    except Exception:
        pass
    return ""


async def push_linear_document(
    cfg: Settings,
    title: str,
    markdown_content: str,
) -> tuple[bool, str, str]:
    """Push a run report document to Linear via GraphQL documentCreate."""
    if not cfg.linear_api_key:
        return False, "", "not_configured"

    headers = {
        "Authorization": cfg.linear_api_key,
        "Content-Type": "application/json",
    }
    doc_input: dict[str, Any] = {
        "title": title,
        "content": markdown_content[:95_000],
    }
    if cfg.linear_project_id:
        doc_input["projectId"] = cfg.linear_project_id
    if cfg.linear_team_id:
        doc_input["teamId"] = cfg.linear_team_id
    if cfg.linear_issue_id:
        doc_input["issueId"] = cfg.linear_issue_id
    if cfg.linear_parent_document_id:
        doc_input["parentDocumentId"] = cfg.linear_parent_document_id

    mutation = """
    mutation CreateRunReport($input: DocumentCreateInput!) {
      documentCreate(input: $input) {
        success
        document {
          id
          url
          title
        }
      }
    }
    """

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                "https://api.linear.app/graphql",
                headers=headers,
                json={"query": mutation, "variables": {"input": doc_input}},
            )
            data = r.json() if r.content else {}
            if r.status_code == 200 and not data.get("errors"):
                res = (data.get("data") or {}).get("documentCreate") or {}
                if res.get("success") and res.get("document"):
                    return True, str(res["document"].get("url") or ""), ""

            err_blob = str(data.get("errors") or r.text[:300])
            if not any(k in doc_input for k in ("projectId", "teamId", "issueId", "parentDocumentId")):
                tr = await client.post(
                    "https://api.linear.app/graphql",
                    headers=headers,
                    json={"query": "query { teams(first: 1) { nodes { id } } }"},
                )
                tdata = tr.json() if tr.status_code == 200 else {}
                nodes = ((tdata.get("data") or {}).get("teams") or {}).get("nodes") or []
                if nodes and nodes[0].get("id"):
                    doc_input["teamId"] = nodes[0]["id"]
                    r2 = await client.post(
                        "https://api.linear.app/graphql",
                        headers=headers,
                        json={"query": mutation, "variables": {"input": doc_input}},
                    )
                    data2 = r2.json() if r2.content else {}
                    res2 = (data2.get("data") or {}).get("documentCreate") or {}
                    if r2.status_code == 200 and res2.get("success") and res2.get("document"):
                        return True, str(res2["document"].get("url") or ""), ""
                    err_blob = str(data2.get("errors") or r2.text[:300])

            return False, "", err_blob[:240]
    except Exception as exc:
        return False, "", str(exc)[:240]


# ---------------------------------------------------------------------------
# Telegram Executive Alert (Links directly to Notion Run Report)
# ---------------------------------------------------------------------------


def format_telegram_alert(
    ctx: dict[str, Any],
    *,
    notion_url: str = "",
    linear_doc_url: str = "",
) -> str:
    """Format a clean, lightweight, executive Telegram HTML alert linking to the Notion report."""
    t: RunTelemetry = ctx["telemetry"]
    m = ctx.get("metrics") or {}
    esc = html.escape

    lines = [
        f"{ctx['status_emoji']} <b>{esc(ctx['system_label'])}</b> · <code>{esc(ctx['status_upper'])}</code>",
        f"🕒 <code>{esc(ctx['started_at'][11:19])} → {esc(ctx['finished_at'][11:19])} UTC</code> (<b>{ctx['duration_seconds']}s</b>) · <code>{esc(str(ctx.get('trigger_type', 'manual')))}</code>",
        "",
        "<b>📊 Data</b>",
    ]
    if ctx["workflow_name"] == "discover_daily":
        lines.append(
            f"• Startups: <b>{m.get('startups_synced', 0)}/{m.get('startups_target', 0)}</b>"
            + (f" (skipped: {m.get('startups_failed', 0)})" if m.get("startups_failed") else "")
            + f" · Founders: <b>{m.get('founders_synced', 0)}</b>"
        )
        lines.append(
            f"• ATS Boards: <b>{m.get('boards_polled', 0)}</b> · Jobs: <b>{m.get('jobs_opened', 0)}</b> · Review: <b>{m.get('review_queue', 0)}</b>"
        )
    else:
        lines.append(
            f"• Boards: <b>{m.get('boards_polled', 0)}</b> · Jobs: <b>+{m.get('jobs_opened', 0)}</b> / <b>~{m.get('jobs_updated', 0)}</b> / <b>-{m.get('jobs_closed', 0)}</b>"
        )
        lines.append(
            f"• Stale Refreshed: <b>{m.get('startups_synced', 0)}</b> startups · <b>{m.get('founders_synced', 0)}</b> founders"
        )

    lines.append("")
    if t.llm_ok or t.llm_failed:
        top_models = sorted(
            set(t.tokens_by_model.keys()) | set(t.models_used.keys()),
            key=lambda x: t.models_used.get(x, 0),
            reverse=True,
        )[:3]
        mdl_summary = ", ".join(
            f"<code>{esc(mdl)}</code> ({max(int(t.tokens_by_model.get(mdl, {}).get('calls') or 0), int(t.models_used.get(mdl) or 0))})"
            for mdl in top_models
        )
        lines.append(
            f"🤖 <b>LLM:</b> <b>{t.llm_ok}</b> ok / <b>{t.llm_failed}</b> fail · <b>{t.total_tokens:,}</b> tok · 429: <b>{t.rate_limit_hits}</b>"
        )
        if mdl_summary:
            lines.append(f"• Models: {mdl_summary}")
    else:
        lines.append("🤖 <b>LLM:</b> 0 calls (deterministic)")

    if t.tool_stats:
        total_calls = sum(int(st.get("calls") or 0) for st in t.tool_stats.values())
        errored = [
            (tool, int(st.get("ok") or 0), int(st.get("calls") or 0))
            for tool, st in sorted(t.tool_stats.items())
            if int(st.get("errors") or 0) > 0
        ]
        if not errored:
            lines.append(f"🛠 <b>APIs:</b> ✅ All {len(t.tool_stats)} tools healthy ({total_calls} calls)")
        else:
            err_pills = ", ".join(f"<code>{esc(tool)}</code> {ok}/{calls}" for tool, ok, calls in errored[:4])
            lines.append(f"🛠 <b>APIs:</b> {len(t.tool_stats) - len(errored)}/{len(t.tool_stats)} ok · ⚠️ {err_pills}")

    all_errs: list[str] = []
    if ctx.get("fatal_error"):
        all_errs.append(f"FATAL: {ctx['fatal_error']}")
    all_errs.extend(t.llm_errors[:2])
    all_errs.extend(t.tool_errors[:2])
    if all_errs:
        lines.append("")
        lines.append("🚨 <b>Alerts</b>")
        for e in all_errs[:4]:
            lines.append(f"• <code>{esc(e[:140])}</code>")

    links: list[str] = []
    if notion_url:
        links.append(f'📄 <a href="{esc(notion_url)}">Notion Report</a>')
    if ctx.get("github_run_url"):
        links.append(f'<a href="{esc(ctx["github_run_url"])}">GitHub Run</a>')
    if linear_doc_url:
        links.append(f'<a href="{esc(linear_doc_url)}">Linear Report</a>')
    if links:
        lines.append("")
        lines.append("🔗 " + " · ".join(links))

    msg = "\n".join(lines)
    if len(msg) > 3950:
        msg = msg[:3920] + "\n... (truncated)"
    return msg


async def send_telegram_alert(cfg: Settings, html_text: str) -> tuple[bool, str]:
    if not cfg.telegram_bot_token or not cfg.telegram_chat_id:
        return False, "not_configured"
    url = f"https://api.telegram.org/bot{cfg.telegram_bot_token}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(
                url,
                json={
                    "chat_id": cfg.telegram_chat_id,
                    "text": html_text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )
            if r.status_code == 200 and r.json().get("ok"):
                return True, ""
            return False, f"HTTP {r.status_code}: {r.text[:200]}"
    except Exception as exc:
        return False, str(exc)[:200]


async def dispatch_run_notifications(
    *,
    cfg: Settings,
    workflow_name: str,
    status: str,
    started_ts: float,
    started_at_iso: str,
    telemetry: RunTelemetry,
    metrics: dict[str, Any],
    fatal_error: str = "",
) -> dict[str, Any]:
    """Push Notion report first (so its URL is included in Telegram), then Linear (optional), then Telegram."""
    result: dict[str, Any] = {
        "notion_ok": False,
        "notion_url": "",
        "linear_ok": False,
        "linear_url": "",
        "telegram_ok": False,
    }
    try:
        ctx = build_run_context(
            workflow_name=workflow_name,
            status=status,
            started_ts=started_ts,
            started_at_iso=started_at_iso,
            telemetry=telemetry,
            metrics=metrics,
            fatal_error=fatal_error,
        )

        notion_url = ""
        if cfg.notion_api_key and (cfg.notion_database_id or cfg.notion_parent_page_id):
            n_ok, notion_url, n_err = await push_notion_report(cfg, ctx)
            result["notion_ok"] = n_ok
            result["notion_url"] = notion_url
            if n_ok:
                print(f"[notify] Notion report published: {notion_url}")
            else:
                print(f"[warn] Notion report failed: {n_err}")

        linear_url = ""
        if cfg.linear_api_key:
            tpl_override = await fetch_linear_template_document(cfg)
            title, md = render_linear_report(
                ctx,
                template_path=cfg.linear_template_path,
                template_override=tpl_override,
            )
            l_ok, linear_url, l_err = await push_linear_document(cfg, title, md)
            result["linear_ok"] = l_ok
            result["linear_url"] = linear_url
            if l_ok:
                print(f"[notify] Linear report published: {linear_url}")
            else:
                print(f"[warn] Linear report failed: {l_err}")

        if cfg.telegram_bot_token and cfg.telegram_chat_id:
            tg_text = format_telegram_alert(ctx, notion_url=notion_url, linear_doc_url=linear_url)
            tg_ok, tg_err = await send_telegram_alert(cfg, tg_text)
            result["telegram_ok"] = tg_ok
            if tg_ok:
                print("[notify] Telegram alert sent.")
            else:
                print(f"[warn] Telegram alert failed: {tg_err}")
    except Exception as exc:
        print(f"[warn] Notification dispatch error: {exc}")
    return result

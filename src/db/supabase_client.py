"""Async Supabase PostgREST client with collision-safe upserts, partial ATS-only patches, unchanged-job touches, and closed-job tracking."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from src.schemas import DealRecord, EventRecord, FounderRecord, JobRecord, NewsRecord, RunReport, StartupRecord


def compute_closed_job_updates(
    existing_open_jobs: list[dict[str, Any]],
    active_global_ids: set[str],
    missed_threshold: int = 2,
    now_iso: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Given currently `open` DB rows for a successfully polled board, return PATCH payloads
    for jobs that disappeared (`missed_runs_count + 1` -> `status='closed'` once >= threshold).
    Never deletes historical rows; only runs when board poll returned HTTP 200.
    """
    ts = now_iso or datetime.now(timezone.utc).isoformat()
    updates: list[dict[str, Any]] = []
    closed_count = 0
    for row in existing_open_jobs:
        gid = row.get("global_id")
        if not gid or gid in active_global_ids:
            continue
        new_missed = int(row.get("missed_runs_count") or 0) + 1
        patch: dict[str, Any] = {
            "global_id": gid,
            "missed_runs_count": new_missed,
            "updated_at": ts,
        }
        if new_missed >= missed_threshold:
            patch["status"] = "closed"
            patch["closed_at"] = ts
            closed_count += 1
        updates.append(patch)
    return updates, closed_count


def next_ats_poll_hours(liveness_status: str, ats_provider: str | None, open_jobs_count: int) -> int:
    """Smart adaptive cadence:
    - Parked / dead / inactive -> 720h (30 days)
    - Active hiring ATS board -> 12h
    - Active startup with 0 open roles / no ATS yet -> 72h (3 days)
    """
    if liveness_status in ("parked", "dead", "inactive"):
        return 720
    if ats_provider and open_jobs_count > 0:
        return 12
    return 72


class SupabaseRepo:
    def __init__(self, url: str | None = None, service_key: str | None = None, dry_run: bool = False) -> None:
        self.url = (url or os.getenv("SUPABASE_URL") or "").rstrip("/")
        self.key = service_key or os.getenv("SUPABASE_SERVICE_ROLE_KEY") or ""
        self.dry_run = dry_run or not (self.url and self.key)

    def _headers(self, prefer: str = "resolution=merge-duplicates,return=minimal") -> dict[str, str]:
        return {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
            "Prefer": prefer,
        }

    async def upsert_rows(self, client: httpx.AsyncClient, table: str, rows: list[dict[str, Any]], on_conflict: str) -> int:
        if not rows or self.dry_run:
            return len(rows)
        endpoint = f"{self.url}/rest/v1/{table}?on_conflict={on_conflict}"
        total = 0
        for i in range(0, len(rows), 200):
            chunk = rows[i:i + 200]
            r = await client.post(endpoint, headers=self._headers(), json=chunk, timeout=30)
            r.raise_for_status()
            total += len(chunk)
        return total

    async def fetch_existing_state(self, client: httpx.AsyncClient) -> tuple[dict[str, dict[str, Any]], dict[str, str], set[tuple[str, str]]]:
        """Load existing startup due-dates, open job content_hashes, and founder keys for smart scheduling & gain tracking."""
        if self.dry_run:
            return {}, {}, set()
        startup_map: dict[str, dict[str, Any]] = {}
        job_hashes: dict[str, str] = {}
        founder_keys: set[tuple[str, str]] = set()
        try:
            sr = await client.get(
                f"{self.url}/rest/v1/startups?select=domain,ats_provider,ats_board_slug,careers_type,liveness_status,open_jobs_count,next_due_at,ats_next_due_at,content_hash&limit=5000",
                headers=self._headers("return=representation"),
                timeout=20,
            )
            if sr.status_code == 200:
                for row in sr.json():
                    startup_map[row["domain"]] = row
            jr = await client.get(
                f"{self.url}/rest/v1/jobs?status=eq.open&select=global_id,content_hash&limit=15000",
                headers=self._headers("return=representation"),
                timeout=20,
            )
            if jr.status_code == 200:
                for row in jr.json():
                    job_hashes[row["global_id"]] = row.get("content_hash") or ""
            fr = await client.get(
                f"{self.url}/rest/v1/founders?select=startup_domain,name_key&limit=15000",
                headers=self._headers("return=representation"),
                timeout=20,
            )
            if fr.status_code == 200:
                for row in fr.json():
                    founder_keys.add((row["startup_domain"], row["name_key"]))
        except Exception:
            pass
        return startup_map, job_hashes, founder_keys

    async def fetch_existing_feed_urls(self, client: httpx.AsyncClient) -> tuple[set[str], set[str], set[str]]:
        """Load already-discovered canonical_urls for news, deals, and events."""
        if self.dry_run:
            return set(), set(), set()
        news_u: set[str] = set()
        deal_u: set[str] = set()
        ev_u: set[str] = set()
        for tbl, bag in (("news", news_u), ("deals", deal_u), ("events", ev_u)):
            try:
                r = await client.get(
                    f"{self.url}/rest/v1/{tbl}?select=canonical_url&limit=15000",
                    headers=self._headers("return=representation"),
                    timeout=20,
                )
                if r.status_code == 200:
                    for row in r.json():
                        if row.get("canonical_url"):
                            bag.add(row["canonical_url"])
            except Exception:
                pass
        return news_u, deal_u, ev_u

    async def reconcile_closed_jobs(
        self,
        client: httpx.AsyncClient,
        startup_domain: str,
        ats_type: str,
        active_global_ids: set[str],
        missed_threshold: int = 2,
    ) -> int:
        if self.dry_run:
            return 0
        q_url = (
            f"{self.url}/rest/v1/jobs?startup_domain=eq.{startup_domain}"
            f"&ats_type=eq.{ats_type}&status=eq.open&select=global_id,missed_runs_count"
        )
        r = await client.get(q_url, headers=self._headers("return=representation"), timeout=20)
        if r.status_code != 200:
            return 0
        updates, closed_cnt = compute_closed_job_updates(r.json(), active_global_ids, missed_threshold=missed_threshold)
        for upd in updates:
            gid = upd.pop("global_id")
            await client.patch(
                f"{self.url}/rest/v1/jobs?global_id=eq.{gid}",
                headers=self._headers("return=minimal"),
                json=upd,
                timeout=15,
            )
        return closed_cnt

    async def persist_batch(
        self,
        client: httpx.AsyncClient,
        full_startups: list[StartupRecord],
        ats_only_patches: list[dict[str, Any]],
        changed_jobs: list[JobRecord],
        unchanged_job_ids: list[str],
        founders: list[FounderRecord],
        report: RunReport,
        news: list[NewsRecord] | None = None,
        deals: list[DealRecord] | None = None,
        events: list[EventRecord] | None = None,
    ) -> dict[str, int]:
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        next_enrich = (now + timedelta(days=7)).isoformat()

        s_rows = []
        for s in full_startups:
            d = s.model_dump(mode="json")
            d["last_verified_at"] = now_iso
            d["last_enriched_at"] = now_iso
            d["next_due_at"] = (now + timedelta(days=30 if s.liveness_status in ("parked", "dead") else 7)).isoformat()
            ats_hrs = next_ats_poll_hours(s.liveness_status, s.ats_provider, s.open_jobs_count)
            d["ats_next_due_at"] = (now + timedelta(hours=ats_hrs)).isoformat()
            s_rows.append(d)

        # ATS-only 12h refreshes PATCH only ATS columns — NEVER overwrite website/GitHub/SEC/description or next_due_at!
        if not self.dry_run:
            for p in ats_only_patches:
                dom = p["domain"]
                ats_hrs = next_ats_poll_hours(p.get("liveness_status", "active"), p.get("ats_provider"), p.get("open_jobs_count", 0))
                patch_body = {
                    "ats_provider": p.get("ats_provider"),
                    "ats_board_slug": p.get("ats_board_slug"),
                    "careers_type": p.get("careers_type"),
                    "open_jobs_count": p.get("open_jobs_count", 0),
                    "last_verified_at": now_iso,
                    "ats_next_due_at": (now + timedelta(hours=ats_hrs)).isoformat(),
                    "updated_at": now_iso,
                }
                await client.patch(f"{self.url}/rest/v1/startups?domain=eq.{dom}", headers=self._headers("return=minimal"), json=patch_body, timeout=15)

        j_rows = []
        for j in changed_jobs:
            d = j.model_dump(mode="json")
            d["last_seen_at"] = now_iso
            d["last_verified_at"] = now_iso
            d["missed_runs_count"] = 0
            j_rows.append(d)

        # Unchanged jobs only touch liveness timestamps — NEVER overwrite existing jevos/GLiNER classifications!
        if not self.dry_run and unchanged_job_ids:
            for i in range(0, len(unchanged_job_ids), 100):
                chunk_ids = ",".join(unchanged_job_ids[i:i + 100])
                await client.patch(
                    f"{self.url}/rest/v1/jobs?global_id=in.({chunk_ids})",
                    headers=self._headers("return=minimal"),
                    json={"last_seen_at": now_iso, "last_verified_at": now_iso, "missed_runs_count": 0, "status": "open"},
                    timeout=20,
                )

        f_rows = [f.model_dump(mode="json") for f in founders]
        run_row = {
            "workflow_name": report.workflow_name,
            "status": report.status,
            "startups_synced": report.startups_total,
            "founders_synced": report.founders_total,
            "jobs_opened": report.jobs_gained,
            "jobs_closed": report.jobs_closed_detected,
            "jobs_updated": report.jobs_updated,
            "run_report": report.model_dump(mode="json"),
            "started_at": report.started_at.isoformat(),
            "finished_at": report.finished_at.isoformat() if report.finished_at else None,
            "duration_seconds": report.duration_seconds,
        }
        runs_inserted = 1
        if not self.dry_run:
            r = await client.post(f"{self.url}/rest/v1/github_action_runs", headers=self._headers("return=minimal"), json=[run_row], timeout=30)
            r.raise_for_status()

        return {
            "startups": await self.upsert_rows(client, "startups", s_rows, "domain") + len(ats_only_patches),
            "jobs": await self.upsert_rows(client, "jobs", j_rows, "global_id") + len(unchanged_job_ids),
            "founders": await self.upsert_rows(client, "founders", f_rows, "startup_domain,name_key"),
            "news": await self.upsert_rows(client, "news", [n.model_dump(mode="json") for n in (news or [])], "canonical_url"),
            "deals": await self.upsert_rows(client, "deals", [d.model_dump(mode="json") for d in (deals or [])], "canonical_url"),
            "events": await self.upsert_rows(client, "events", [e.model_dump(mode="json") for e in (events or [])], "canonical_url"),
            "runs": runs_inserted,
        }

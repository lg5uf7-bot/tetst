"""Isolated Local V5 Staging & Quarantine Store (SQLite simulator mirroring v5_quality_quarantine_schema.sql)."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quality.quality_gate import APPROVED, evaluate_company_record, safe_merge_production_record


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _plus_days_iso(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _content_hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:24]


class V5StagingStore:
    def __init__(self, db_path: str | Path | None = None):
        if db_path is None:
            db_path = Path(__file__).resolve().parent.parent / "data" / "v5_staging_quarantine.sqlite"
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS companies (
                domain TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                quality_decision TEXT NOT NULL,
                verification_status TEXT NOT NULL,
                quality_score REAL NOT NULL,
                pipeline_version TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1,
                last_verified_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jobs (
                global_id TEXT PRIMARY KEY,
                company_domain TEXT NOT NULL,
                title TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                verification_status TEXT NOT NULL,
                pipeline_version TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1,
                last_verified_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS founders (
                id TEXT PRIMARY KEY,
                company_domain TEXT NOT NULL,
                full_name TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                verification_status TEXT NOT NULL,
                pipeline_version TEXT NOT NULL,
                last_verified_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS funding_events (
                id TEXT PRIMARY KEY,
                company_domain TEXT NOT NULL,
                amount_usd INTEGER NOT NULL,
                source_tier INTEGER NOT NULL,
                source_url TEXT NOT NULL,
                pipeline_version TEXT NOT NULL,
                extracted_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS quarantined_companies (
                id TEXT PRIMARY KEY,
                company_domain TEXT NOT NULL,
                company_name TEXT NOT NULL,
                dataset_name TEXT NOT NULL,
                decision TEXT NOT NULL,
                reason_codes_json TEXT NOT NULL,
                proposed_payload_json TEXT NOT NULL,
                raw_evidence_json TEXT NOT NULL,
                resolution_status TEXT NOT NULL DEFAULT 'open',
                pipeline_version TEXT NOT NULL,
                quarantined_at TEXT NOT NULL,
                reprocessed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS quarantined_jobs (
                id TEXT PRIMARY KEY,
                company_domain TEXT NOT NULL,
                proposed_title TEXT NOT NULL,
                ats_type TEXT NOT NULL,
                reason_code TEXT NOT NULL,
                decision TEXT NOT NULL,
                proposed_payload_json TEXT NOT NULL,
                raw_evidence_json TEXT NOT NULL,
                resolution_status TEXT NOT NULL DEFAULT 'open',
                pipeline_version TEXT NOT NULL,
                quarantined_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS review_cases (
                id TEXT PRIMARY KEY,
                company_domain TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                field_name TEXT NOT NULL,
                issue_type TEXT NOT NULL,
                existing_value_json TEXT,
                proposed_value_json TEXT,
                root_cause_group TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                pipeline_version TEXT NOT NULL,
                created_at TEXT NOT NULL,
                resolved_at TEXT
            );
            CREATE TABLE IF NOT EXISTS validation_history (
                id TEXT PRIMARY KEY,
                company_domain TEXT NOT NULL,
                pipeline_version TEXT NOT NULL,
                previous_decision TEXT,
                new_decision TEXT NOT NULL,
                previous_score REAL,
                new_score REAL NOT NULL,
                recorded_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pipeline_runs (
                run_id TEXT PRIMARY KEY,
                dataset_name TEXT NOT NULL,
                pipeline_version TEXT NOT NULL,
                companies_processed INTEGER NOT NULL,
                approved_count INTEGER NOT NULL,
                quarantined_count INTEGER NOT NULL,
                rejected_count INTEGER NOT NULL,
                runtime_seconds REAL NOT NULL,
                started_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS data_quality_metrics (
                id TEXT PRIMARY KEY,
                dataset_name TEXT NOT NULL,
                pipeline_version TEXT NOT NULL,
                metrics_json TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );
            """
        )
        # Non-destructive System 2 refresh scheduling & job-transition columns + indexes
        alters = [
            ("companies", "refresh_tier", "TEXT NOT NULL DEFAULT 'native_stale'"),
            ("companies", "next_refresh_at", "TEXT"),
            ("companies", "content_hash", "TEXT"),
            ("companies", "consecutive_failures", "INTEGER NOT NULL DEFAULT 0"),
            ("jobs", "status", "TEXT NOT NULL DEFAULT 'open'"),
            ("jobs", "missed_runs_count", "INTEGER NOT NULL DEFAULT 0"),
            ("jobs", "content_hash", "TEXT"),
            ("jobs", "closed_at", "TEXT"),
            ("quarantined_companies", "refresh_tier", "TEXT NOT NULL DEFAULT 'quarantine_retry'"),
            ("quarantined_companies", "next_refresh_at", "TEXT"),
            ("quarantined_companies", "retry_count", "INTEGER NOT NULL DEFAULT 0"),
        ]
        for tbl, col, coldef in alters:
            cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if col not in cols:
                self.conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {coldef}")
        self.conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_companies_refresh ON companies(refresh_tier, next_refresh_at);
            CREATE INDEX IF NOT EXISTS idx_jobs_domain_status ON jobs(company_domain, status);
            CREATE INDEX IF NOT EXISTS idx_qc_refresh ON quarantined_companies(resolution_status, refresh_tier, next_refresh_at);
            CREATE INDEX IF NOT EXISTS idx_rc_created ON review_cases(created_at);
            CREATE INDEX IF NOT EXISTS idx_vh_recorded ON validation_history(recorded_at);
            """
        )
        self.conn.commit()

    def ingest_evaluated(self, raw_record: dict[str, Any], *, dataset_name: str, pipeline_version: str) -> dict[str, Any]:
        gate = evaluate_company_record(raw_record, dataset_name=dataset_name, pipeline_version=pipeline_version)
        now = _now_iso()
        comp = raw_record.get("startup") or raw_record
        dom = (gate["approved_company"] or gate["quarantined_company"])["company_domain"] if not gate["approved_company"] else gate["approved_company"]["domain"]

        # Track validation history
        prev = self.conn.execute(
            "SELECT quality_decision, quality_score FROM companies WHERE domain = ?", (dom,)
        ).fetchone()
        prev_dec = prev["quality_decision"] if prev else None
        prev_score = prev["quality_score"] if prev else None
        self.conn.execute(
            "INSERT INTO validation_history VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), dom, pipeline_version, prev_dec, gate["decision"], prev_score, gate["quality_score"], now),
        )

        # Preserve quarantined/rejected jobs & review cases regardless of company approval
        for qj in gate["quarantined_jobs"]:
            self.conn.execute(
                "INSERT INTO quarantined_jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
                (
                    str(uuid.uuid4()), qj["company_domain"], qj["proposed_title"], qj["ats_type"],
                    qj["reason_code"], qj["decision"], json.dumps(qj["proposed_payload"]),
                    json.dumps(qj["raw_evidence"]), pipeline_version, now,
                ),
            )
        for rc in gate["review_cases"]:
            self.conn.execute(
                "INSERT INTO review_cases VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, NULL)",
                (
                    str(uuid.uuid4()), rc["company_domain"], rc["entity_type"], rc["field_name"],
                    rc["issue_type"], json.dumps(rc.get("existing_verified_value")),
                    json.dumps(rc.get("proposed_value")), rc.get("root_cause_group", "unclassified"),
                    pipeline_version, now,
                ),
            )

        if gate["decision"] == APPROVED and gate["approved_company"]:
            prop = gate["approved_company"]
            existing_row = None
            if prev:
                r_old = self.conn.execute("SELECT payload_json FROM companies WHERE domain = ?", (dom,)).fetchone()
                if r_old:
                    existing_row = json.loads(r_old["payload_json"])
            merged, blocked_reviews = safe_merge_production_record(existing_row, prop)
            for brc in blocked_reviews:
                self.conn.execute(
                    "INSERT INTO review_cases VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, NULL)",
                    (
                        str(uuid.uuid4()), brc["company_domain"], brc["entity_type"], brc["field_name"],
                        brc["issue_type"], json.dumps(brc.get("existing_verified_value")),
                        json.dumps(brc.get("proposed_value")), brc["root_cause_group"],
                        pipeline_version, now,
                    ),
                )
            r_tier = "ats_daily" if merged.get("ats_provider") else "native_stale"
            n_ref = _plus_days_iso(1 if r_tier == "ats_daily" else 14)
            c_hash = _content_hash({"name": merged["name"], "pm": merged.get("pricing_model"), "ats": merged.get("ats_provider"), "funding": merged.get("total_raised_usd")})
            self.conn.execute(
                """INSERT INTO companies (domain, name, payload_json, quality_decision, verification_status, quality_score, pipeline_version, revision, last_verified_at, refresh_tier, next_refresh_at, content_hash, consecutive_failures)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                   ON CONFLICT(domain) DO UPDATE SET
                     name=excluded.name, payload_json=excluded.payload_json,
                     quality_decision=excluded.quality_decision, verification_status=excluded.verification_status,
                     quality_score=excluded.quality_score, pipeline_version=excluded.pipeline_version,
                     revision=excluded.revision, last_verified_at=excluded.last_verified_at,
                     refresh_tier=excluded.refresh_tier, next_refresh_at=excluded.next_refresh_at,
                     content_hash=excluded.content_hash, consecutive_failures=0""",
                (dom, merged["name"], json.dumps(merged), APPROVED, merged["verification_status"],
                 merged["quality_score"], pipeline_version, int(merged.get("revision") or 1), now, r_tier, n_ref, c_hash),
            )
            existing_jobs = self.conn.execute(
                "SELECT global_id, title, payload_json FROM jobs WHERE company_domain = ?", (dom,)
            ).fetchall()
            existing_by_norm = {
                re.sub(r"[^a-z0-9]+", " ", ej["title"].lower()).strip(): ej for ej in existing_jobs
            }
            for j in gate["approved_jobs"]:
                gid = j.get("global_id") or f"{j.get('ats_type','nat')}:{dom}:{j['title'].lower()}"
                norm_t = re.sub(r"[^a-z0-9]+", " ", j["title"].lower()).strip()
                if norm_t in existing_by_norm and existing_by_norm[norm_t]["global_id"] != gid:
                    old_ej = existing_by_norm[norm_t]
                    self.conn.execute("DELETE FROM jobs WHERE global_id = ?", (old_ej["global_id"],))
                    self.conn.execute(
                        "INSERT INTO quarantined_jobs VALUES (?, ?, ?, 'legacy_dup', 'superseded_by_higher_priority_ats', 'REJECTED', ?, ?, 'reprocessed_superseded', ?, ?)",
                        (str(uuid.uuid4()), dom, old_ej["title"], old_ej["payload_json"], json.dumps({"superseded_by": gid}), pipeline_version, now),
                    )
                j_hash = _content_hash({"title": j["title"], "url": j.get("job_url"), "smin": j.get("salary_min"), "smax": j.get("salary_max")})
                self.conn.execute(
                    """INSERT INTO jobs (global_id, company_domain, title, payload_json, verification_status, pipeline_version, revision, last_verified_at, status, missed_runs_count, content_hash, closed_at)
                       VALUES (?, ?, ?, ?, ?, ?, 1, ?, 'open', 0, ?, NULL)
                       ON CONFLICT(global_id) DO UPDATE SET
                         title=excluded.title, payload_json=excluded.payload_json,
                         verification_status=excluded.verification_status, pipeline_version=excluded.pipeline_version,
                         revision=jobs.revision + 1, last_verified_at=excluded.last_verified_at,
                         status='open', missed_runs_count=0, content_hash=excluded.content_hash, closed_at=NULL""",
                    (gid, dom, j["title"], json.dumps(j), j["verification_status"], pipeline_version, now, j_hash),
                )
            for f in gate["approved_founders"]:
                fid = f"{dom}::{f['full_name'].lower()}"
                self.conn.execute(
                    """INSERT INTO founders (id, company_domain, full_name, payload_json, verification_status, pipeline_version, last_verified_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(id) DO UPDATE SET
                         payload_json=excluded.payload_json, verification_status=excluded.verification_status,
                         pipeline_version=excluded.pipeline_version, last_verified_at=excluded.last_verified_at""",
                    (fid, dom, f["full_name"], json.dumps(f), f["verification_status"], pipeline_version, now),
                )
            if merged.get("total_raised_usd"):
                fe_id = f"{dom}::{merged['total_raised_usd']}"
                self.conn.execute(
                    """INSERT OR IGNORE INTO funding_events VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (fe_id, dom, int(merged["total_raised_usd"]), int(merged.get("funding_tier") or 4),
                     merged.get("funding_url") or "", pipeline_version, now),
                )
        else:
            qc = gate["quarantined_company"]
            rc_list = qc["reason_codes"]
            is_dead = qc["decision"] == "REJECTED" or any(
                r.startswith(("inactive_company", "acquired_company", "missing_or_invalid")) for r in rc_list
            )
            q_tier = "parked_dead" if is_dead else "quarantine_retry"
            q_next = "9999-12-31T00:00:00+00:00" if is_dead else _plus_days_iso(7)
            self.conn.execute(
                "INSERT INTO quarantined_companies (id, company_domain, company_name, dataset_name, decision, reason_codes_json, proposed_payload_json, raw_evidence_json, resolution_status, pipeline_version, quarantined_at, reprocessed_at, refresh_tier, next_refresh_at, retry_count) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, NULL, ?, ?, 0)",
                (
                    str(uuid.uuid4()), qc["company_domain"], qc["company_name"], dataset_name,
                    qc["decision"], json.dumps(rc_list), json.dumps(qc["proposed_payload"]),
                    json.dumps(qc["raw_evidence"]), pipeline_version, now, q_tier, q_next,
                ),
            )
        self.conn.commit()
        return gate

    def prune_old_logs(self, retention_days: int = 30) -> dict[str, int]:
        """Prune review_cases & validation_history older than N days (already backed up to R2/B2/Telegram Zip)."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
        rc_del = self.conn.execute("DELETE FROM review_cases WHERE created_at < ?", (cutoff,)).rowcount
        vh_del = self.conn.execute("DELETE FROM validation_history WHERE recorded_at < ?", (cutoff,)).rowcount
        self.conn.commit()
        return {"review_cases_pruned": rc_del, "validation_history_pruned": vh_del}

    def counts(self) -> dict[str, int]:
        tables = ("companies", "jobs", "founders", "funding_events", "quarantined_companies", "quarantined_jobs", "review_cases", "validation_history")
        return {t: int(self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in tables}

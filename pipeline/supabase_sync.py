"""Live Supabase Sync & Deduplication Client for V5.4 System 1 and System 2."""
from __future__ import annotations

import hashlib
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def plus_days_iso(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _norm_domain(raw: str | None) -> str:
    d = (raw or "").strip().lower()
    if d.startswith("www."):
        d = d[4:]
    return d


def _norm_name_key(name: str | None) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _infer_funding_stage(yc_batch: str, total_raised_usd: Any) -> str | None:
    try:
        amt = int(total_raised_usd) if total_raised_usd else 0
    except Exception:
        amt = 0
    if amt >= 100_000_000:
        return "Series C+"
    if amt >= 25_000_000:
        return "Series B"
    if amt >= 8_000_000:
        return "Series A"
    if amt >= 1_000_000:
        return "Seed"
    if amt > 0:
        return "Pre-Seed"
    if yc_batch:
        return "Seed"
    return None


class SupabaseREST:
    def __init__(self, url: str | None = None, service_key: str | None = None, timeout: float = 45.0):
        self.base_url = (url if url is not None else os.environ.get("SUPABASE_URL", "")).strip().rstrip("/")
        self.key = (service_key if service_key is not None else os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")).strip()
        if not self.base_url or not self.key:
            raise ValueError("Missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY")
        self.rest_url = f"{self.base_url}/rest/v1"
        self.headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        }
        self.client = httpx.Client(headers=self.headers, timeout=timeout)

    @classmethod
    def from_env(cls) -> "SupabaseREST | None":
        url = os.environ.get("SUPABASE_URL", "").strip()
        key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
        if not url or not key:
            return None
        return cls(url=url, service_key=key)

    def close(self) -> None:
        self.client.close()

    def select_all(
        self,
        table: str,
        select: str = "*",
        filters: dict[str, str] | None = None,
        page_size: int = 1000,
        order: str | None = None,
        max_rows: int | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            step = min(page_size, max_rows - len(rows)) if max_rows is not None else page_size
            if step <= 0:
                break
            params: dict[str, str] = {"select": select, "limit": str(step), "offset": str(offset)}
            if order:
                params["order"] = order
            if filters:
                params.update(filters)
            r = self.client.get(f"{self.rest_url}/{table}", params=params)
            r.raise_for_status()
            batch = r.json()
            rows.extend(batch)
            if len(batch) < step or (max_rows is not None and len(rows) >= max_rows):
                break
            offset += step
        return rows

    def upsert_batch(
        self,
        table: str,
        rows: list[dict[str, Any]],
        on_conflict: str,
        batch_size: int = 200,
    ) -> int:
        if not rows:
            return 0
        grouped: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for row in rows:
            grouped.setdefault(tuple(sorted(row.keys())), []).append(row)

        total = 0
        headers = {**self.headers, "Prefer": "resolution=merge-duplicates,return=minimal"}
        for group_rows in grouped.values():
            for i in range(0, len(group_rows), batch_size):
                chunk = group_rows[i : i + batch_size]
                for attempt in range(3):
                    r = self.client.post(
                        f"{self.rest_url}/{table}",
                        params={"on_conflict": on_conflict},
                        headers=headers,
                        json=chunk,
                    )
                    if r.status_code < 400:
                        break
                    if r.status_code >= 500 and attempt < 2:
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    raise RuntimeError(f"Upsert {table} failed ({r.status_code}): {r.text[:600]}")
                total += len(chunk)
        return total

    def patch(self, table: str, filters: dict[str, str], payload: dict[str, Any]) -> None:
        headers = {**self.headers, "Prefer": "return=minimal"}
        r = self.client.patch(f"{self.rest_url}/{table}", params=filters, headers=headers, json=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"Patch {table} failed ({r.status_code}): {r.text[:600]}")

    def patch_in(
        self,
        table: str,
        col: str,
        values: list[str],
        payload: dict[str, Any],
        extra_filters: dict[str, str] | None = None,
        chunk_size: int = 150,
    ) -> None:
        if not values:
            return
        for i in range(0, len(values), chunk_size):
            chunk = values[i : i + chunk_size]
            escaped = ",".join(f'"{v.replace(chr(34), "")}"' for v in chunk)
            filters = {col: f"in.({escaped})"}
            if extra_filters:
                filters.update(extra_filters)
            self.patch(table, filters, payload)

    def start_run(self, workflow_name: str, notes: str = "") -> str | None:
        run_id = os.environ.get("GITHUB_RUN_ID")
        repo = os.environ.get("GITHUB_REPOSITORY")
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        event = os.environ.get("GITHUB_EVENT_NAME", "manual")
        run_url = f"{server}/{repo}/actions/runs/{run_id}" if (repo and run_id) else None
        payload = {
            "workflow_name": workflow_name,
            "github_run_id": run_id,
            "github_run_url": run_url,
            "trigger_type": event,
            "status": "running",
            "notes": notes or None,
            "started_at": utc_now_iso(),
        }
        headers = {**self.headers, "Prefer": "return=representation"}
        try:
            r = self.client.post(f"{self.rest_url}/github_action_runs", headers=headers, json=payload)
            if r.status_code < 400:
                data = r.json()
                return data[0]["id"] if data else None
        except Exception as exc:
            print(f"[warn] start_run skipped: {exc}")
        return None

    def finish_run(self, db_run_id: str | None, started_ts: float, status: str, **metrics: Any) -> None:
        if not db_run_id:
            return
        payload = {
            "status": status,
            "finished_at": utc_now_iso(),
            "duration_seconds": round(time.time() - started_ts, 2),
            **metrics,
        }
        try:
            self.patch("github_action_runs", {"id": f"eq.{db_run_id}"}, payload)
        except Exception as exc:
            if "run_report" in payload and "run_report" in str(exc):
                payload.pop("run_report", None)
                try:
                    self.patch("github_action_runs", {"id": f"eq.{db_run_id}"}, payload)
                    return
                except Exception as exc2:
                    print(f"[warn] finish_run failed: {exc2}")
            else:
                print(f"[warn] finish_run failed: {exc}")


def get_seen_keys_from_supabase(sb: SupabaseREST) -> tuple[set[str], set[str]]:
    """Return (seen_domains, seen_slugs) across live startups AND prior V5 github_action_runs."""
    seen_domains: set[str] = set()
    seen_slugs: set[str] = set()

    for row in sb.select_all("startups", select="domain,yc_slug"):
        d = _norm_domain(row.get("domain"))
        s = (row.get("yc_slug") or "").strip().lower()
        if d:
            seen_domains.add(d)
        if s:
            seen_slugs.add(s)

    try:
        runs = sb.select_all("github_action_runs", select="run_report", order="started_at.desc", max_rows=200)
        for r in runs:
            rr = r.get("run_report") or {}
            if not isinstance(rr, dict):
                continue
            for d in rr.get("processed_domains") or []:
                nd = _norm_domain(d)
                if nd:
                    seen_domains.add(nd)
            for s in rr.get("processed_slugs") or []:
                ns = str(s or "").strip().lower()
                if ns:
                    seen_slugs.add(ns)
    except Exception as exc:
        print(f"[warn] reading prior github_action_runs skipped: {exc}")

    return seen_domains, seen_slugs


def _infer_country_from_hq(hq: str) -> str | None:
    s = (hq or "").strip()
    if not s:
        return None
    last = s.split(";")[0].split(",")[-1].strip()
    if last in ("USA", "US", "United States"):
        return "USA"
    if len(last) == 2 and last.isupper():
        return "USA"
    return last[:80] or None


def _infer_ai_tier(text: str, tags: list[str]) -> str:
    blob = f"{text} {' '.join(tags)}".lower()
    if re.search(r"\b(?:generative ai|llm|ai agent|foundation model|ai-native|artificial intelligence)\b", blob):
        return "ai_native"
    if re.search(r"\b(?:ai|ml|machine learning|nlp|computer vision|copilot)\b", blob):
        return "ai_enabled"
    return "non_ai"


def _infer_business_and_customer(tags: list[str], industry: str, text: str) -> tuple[str, str]:
    blob = f"{industry} {' '.join(tags)} {text}".lower()
    if "marketplace" in blob:
        bm = "Marketplace"
    elif "fintech" in blob or "payments" in blob:
        bm = "Fintech"
    elif "developer" in blob or "api" in blob or "infrastructure" in blob:
        bm = "Developer_Tools"
    elif "consumer" in blob or "b2c" in blob:
        bm = "B2C"
    else:
        bm = "B2B_SaaS"
    if "consumer" in blob or "b2c" in blob:
        tc = "Consumers"
    elif "developer" in blob or "engineer" in blob:
        tc = "Developers"
    elif "enterprise" in blob:
        tc = "Enterprise"
    else:
        tc = "B2B"
    return bm, tc


def map_approved_to_supabase(
    gate_result: dict[str, Any],
    raw_extracted: dict[str, Any],
    *,
    now_iso: str | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """Map an APPROVED V5 quality-gate result into exact live Supabase table rows."""
    comp = gate_result.get("approved_company")
    if not comp:
        return None, [], [], None

    now = now_iso or utc_now_iso()
    dom = _norm_domain(comp.get("domain"))
    if not dom:
        return None, [], [], None

    s_raw = raw_extracted.get("startup") or {}
    ats_prov = comp.get("ats_provider") or None
    ats_slug = comp.get("ats_slug") or None
    pages_meta = s_raw.get("pages_meta") or []
    sources = sorted({
        "yc_oss",
        "v5_deterministic",
        *[str(pm.get("provider")) for pm in pages_meta if pm.get("provider")],
        *(["ats:" + str(ats_prov)] if ats_prov else []),
    })
    startup_hash = _sha256_text(
        f"{dom}|{comp.get('name')}|{comp.get('one_liner')}|{comp.get('pricing_model')}|{ats_prov}|{ats_slug}|{comp.get('open_jobs_count')}"
    )

    desc = (comp.get("description") or s_raw.get("description") or "").strip()
    one_liner = (comp.get("one_liner") or "").strip()
    smart_tags = [str(x) for x in (comp.get("smart_tags") or s_raw.get("smart_tags") or []) if x]
    sub_cats = [str(x) for x in (comp.get("sub_categories") or s_raw.get("sub_categories") or []) if x]
    industry = (comp.get("industry") or s_raw.get("industry") or "").strip()
    hq = (comp.get("hq_location") or "").strip()
    text_blob = f"{one_liner} {desc}"
    bm, tc = _infer_business_and_customer(smart_tags, industry, text_blob)
    what_apart = ""
    if desc and desc.lower() != one_liner.lower():
        first_sent = re.split(r"(?<=[.!?])\s+", desc)[0].strip()
        what_apart = first_sent[:400]
    use_cases = (smart_tags[:4] or sub_cats[:4] or ([industry] if industry else []))

    startup_row = {
        "domain": dom,
        "name": comp.get("name") or dom,
        "website_url": comp.get("website_url") or f"https://{dom}",
        "yc_slug": comp.get("yc_slug") or None,
        "yc_batch": comp.get("yc_batch") or None,
        "one_liner": one_liner[:1000] or None,
        "description": desc[:4000] or one_liner[:1000] or None,
        "primary_category": (industry[:120] or "EnterpriseSaaS"),
        "sub_categories": sub_cats[:10],
        "smart_tags": smart_tags[:12],
        "use_cases": use_cases[:6],
        "ai_tier": _infer_ai_tier(text_blob, smart_tags),
        "business_model": bm,
        "pricing_model": comp.get("pricing_model") or "unknown",
        "target_customer": tc,
        "what_sets_it_apart": what_apart or None,
        "hq_location": hq or None,
        "country": _infer_country_from_hq(hq),
        "funding_stage": _infer_funding_stage(comp.get("yc_batch") or "", comp.get("total_raised_usd")),
        "total_raised_usd": int(comp["total_raised_usd"]) if comp.get("total_raised_usd") else None,
        "year_founded": int(comp["year_founded"]) if (comp.get("year_founded") or s_raw.get("year_founded")) else (int(s_raw["year_founded"]) if s_raw.get("year_founded") else None),
        "team_size": int(comp["team_size"]) if comp.get("team_size") else (int(s_raw["team_size"]) if s_raw.get("team_size") else None),
        "is_open_source": bool(comp.get("is_open_source") or s_raw.get("is_open_source")),
        "github_url": (comp.get("github_url") or s_raw.get("github_url") or None),
        "social_links": comp.get("social_links") or s_raw.get("social_links") or {},
        "contact_emails": comp.get("contact_emails") or s_raw.get("contact_emails") or [],
        "ats_provider": ats_prov,
        "ats_board_slug": ats_slug,
        "ats_confidence": 95 if ats_prov else 0,
        "careers_type": comp.get("careers_type") or "none",
        "careers_url": comp.get("careers_url") or None,
        "liveness_status": "alive",
        "open_jobs_count": int(comp.get("open_jobs_count") or 0),
        "data_sources": sources,
        "content_hash": startup_hash,
        "last_verified_at": now,
        "last_enriched_at": now,
        "next_due_at": plus_days_iso(1 if ats_prov else 14),
        "ats_next_due_at": plus_days_iso(1 if ats_prov else 14),
        "updated_at": now,
    }

    job_rows: list[dict[str, Any]] = []
    for j in gate_result.get("approved_jobs") or []:
        url = (j.get("job_url") or j.get("url") or "").strip()
        title = " ".join((j.get("title") or "").split()).strip()
        if not url or not title:
            continue
        ats_type = (j.get("ats_type") or ats_prov or "native_website").strip()
        ats_id = str(j.get("ats_id") or j.get("id") or "").strip() or _sha256_text(f"{url}|{title}")[:16]
        gid = (j.get("global_id") or f"{ats_type}:{dom}:{ats_id}")[:180]
        j_hash = _sha256_text(f"{gid}|{title}|{j.get('location')}|{j.get('salary_min')}|{j.get('salary_max')}")
        smin = int(j["salary_min"]) if isinstance(j.get("salary_min"), (int, float)) and j.get("salary_min") else None
        smax = int(j["salary_max"]) if isinstance(j.get("salary_max"), (int, float)) and j.get("salary_max") else None
        is_rem = bool(j.get("is_remote") or j.get("remote"))
        rf = j.get("role_family") or "other"
        dept = j.get("department") or (rf.replace("_", " ").title() if rf != "other" else None)
        job_rows.append({
            "global_id": gid,
            "startup_domain": dom,
            "ats_type": ats_type,
            "ats_slug": (j.get("ats_slug") or ats_slug or dom).strip(),
            "ats_id": ats_id,
            "url": url,
            "apply_url": (j.get("apply_url") or url),
            "title": title[:300],
            "department": dept,
            "team": j.get("team") or None,
            "role_family": rf,
            "seniority": j.get("seniority") or "mid",
            "employment_type": j.get("employment_type") or "full_time",
            "workplace_type": j.get("workplace_type") or ("remote" if is_rem else "onsite"),
            "is_remote": is_rem,
            "location_raw": j.get("location") or j.get("location_raw") or hq or None,
            "country_iso": j.get("country_iso") or None,
            "region": j.get("region") or None,
            "salary_currency": j.get("salary_currency") or ("USD" if smin else None),
            "salary_period": "year" if smin else None,
            "salary_min": smin,
            "salary_max": smax,
            "salary_summary": j.get("salary_quote") or j.get("salary_summary") or None,
            "offers_equity": bool(j.get("offers_equity")),
            "required_skills": j.get("required_skills") or [],
            "description_plain": (j.get("description") or "")[:4000] or None,
            "data_sources": [f"v5:{ats_type}"],
            "content_hash": j_hash,
            "status": "open",
            "missed_runs_count": 0,
            "posted_at": j.get("posted_at") or None,
            "first_seen_at": now,
            "last_seen_at": now,
            "last_verified_at": now,
            "updated_at": now,
        })

    founder_rows: list[dict[str, Any]] = []
    for f in gate_result.get("approved_founders") or []:
        fn = " ".join((f.get("full_name") or "").split()).strip()
        if not fn:
            continue
        nk = _norm_name_key(fn)
        title = (f.get("title") or "Co-Founder").strip()
        social = {}
        if f.get("linkedin_url"):
            social["linkedin"] = f["linkedin_url"]
        if f.get("twitter_url"):
            social["x"] = f["twitter_url"]
        bio = (f.get("bio") or "").strip()
        founder_rows.append({
            "startup_domain": dom,
            "name_key": nk,
            "full_name": fn,
            "role_type": "founder_and_ceo" if "ceo" in title.lower() else "founder",
            "title": title[:120],
            "is_current": bool(f.get("is_current", True)),
            "headline": f"{title[:80]} at {startup_row['name']}"[:180],
            "location": hq or None,
            "bio": bio[:2000] or None,
            "avatar_url": f.get("avatar_url") or None,
            "social_links": social,
            "past_companies": f.get("past_companies") or [],
            "education": f.get("education") or [],
            "sources_used": ["yc_waas", "v5_deterministic"],
            "evidence_url": f.get("evidence_url") or (f"https://www.workatastartup.com/companies/{comp.get('yc_slug')}" if comp.get("yc_slug") else None),
            "confidence": 0.9 if f.get("linkedin_status") == "verified" else 0.75,
            "last_verified_at": now,
            "updated_at": now,
        })

    snapshot_row = {
        "entity_type": "startup",
        "entity_id": dom,
        "source_name": "v5_pipeline",
        "source_url": startup_row["website_url"],
        "content_hash": startup_hash,
        "retrieved_at": now,
        "raw_json": {
            "name": startup_row["name"],
            "yc_slug": startup_row["yc_slug"],
            "quality_score": comp.get("quality_score"),
            "verification_status": comp.get("verification_status"),
            "open_jobs_count": startup_row["open_jobs_count"],
            "founders_count": len(founder_rows),
        },
    }
    return startup_row, job_rows, founder_rows, snapshot_row


def _dedupe_rows(rows: list[dict[str, Any]], key_fn) -> list[dict[str, Any]]:
    seen: dict[Any, dict[str, Any]] = {}
    for row in rows:
        k = key_fn(row)
        if k is not None:
            seen[k] = row
    return list(seen.values())


def push_system1_to_supabase(
    sb: SupabaseREST,
    evaluated_items: list[dict[str, Any]],
    *,
    run_id: str,
    started_ts: float,
    summary: dict[str, Any],
    workflow_name: str = "discover_daily_v5",
) -> dict[str, Any]:
    """Upsert all APPROVED System 1 startups, jobs, founders, and log run in github_action_runs."""
    db_run_id = sb.start_run(workflow_name, notes=f"run_id={run_id}")
    now = utc_now_iso()

    startups: list[dict[str, Any]] = []
    jobs: list[dict[str, Any]] = []
    founders: list[dict[str, Any]] = []
    snapshots: list[dict[str, Any]] = []
    processed_domains: list[str] = []
    processed_slugs: list[str] = []

    for item in evaluated_items:
        raw = item["raw"]
        gate = item["gate"]
        s_raw = raw.get("startup") or {}
        d = _norm_domain(s_raw.get("domain"))
        slug = (s_raw.get("yc_slug") or "").strip().lower()
        if d:
            processed_domains.append(d)
        if slug:
            processed_slugs.append(slug)

        if gate.get("decision") == "APPROVED":
            sr, jr, fr, sn = map_approved_to_supabase(gate, raw, now_iso=now)
            if sr:
                startups.append(sr)
            jobs.extend(jr)
            founders.extend(fr)
            if sn:
                snapshots.append(sn)

    startups = _dedupe_rows(startups, lambda r: r["domain"])
    jobs = _dedupe_rows(jobs, lambda r: r["global_id"])
    founders = _dedupe_rows(founders, lambda r: (r["startup_domain"], r["name_key"]))
    snapshots = _dedupe_rows(snapshots, lambda r: (r["entity_type"], r["entity_id"], r["source_name"]))

    try:
        s_cnt = sb.upsert_batch("startups", startups, on_conflict="domain")
        j_cnt = sb.upsert_batch("jobs", jobs, on_conflict="global_id")
        f_cnt = sb.upsert_batch("founders", founders, on_conflict="startup_domain,name_key")
        sb.upsert_batch("source_snapshots", snapshots, on_conflict="entity_type,entity_id,source_name")
        boards_polled = sum(1 for s in startups if s.get("ats_provider"))

        sb.finish_run(
            db_run_id,
            started_ts,
            "success",
            startups_synced=s_cnt,
            founders_synced=f_cnt,
            boards_polled=boards_polled,
            jobs_opened=j_cnt,
            jobs_closed=0,
            jobs_updated=0,
            run_report={
                "run_id": run_id,
                "pipeline_version": "v5.4",
                "summary": summary,
                "processed_domains": sorted(set(processed_domains)),
                "processed_slugs": sorted(set(processed_slugs)),
            },
        )
        return {
            "ok": True,
            "db_run_id": db_run_id,
            "startups_synced": s_cnt,
            "jobs_synced": j_cnt,
            "founders_synced": f_cnt,
            "snapshots_synced": len(snapshots),
        }
    except Exception as exc:
        sb.finish_run(db_run_id, started_ts, "failed", notes=str(exc)[:500])
        raise


def hydrate_sqlite_from_supabase(sb: SupabaseREST, store: Any, *, max_startups: int = 1000) -> dict[str, int]:
    """Pull startups & open jobs from live Supabase into local SQLite V5StagingStore so System 2 works in stateless CI."""
    import json

    s_rows = sb.select_all(
        "startups",
        select="domain,name,website_url,yc_slug,yc_batch,one_liner,pricing_model,hq_location,total_raised_usd,ats_provider,ats_board_slug,careers_type,careers_url,liveness_status,open_jobs_count,content_hash,last_verified_at,next_due_at,ats_next_due_at",
        order="next_due_at.asc.nullsfirst",
        max_rows=max_startups,
    )
    j_rows = sb.select_all(
        "jobs",
        select="global_id,startup_domain,ats_type,ats_slug,ats_id,url,apply_url,title,department,employment_type,workplace_type,is_remote,location_raw,salary_currency,salary_min,salary_max,salary_summary,status,missed_runs_count,content_hash,first_seen_at,last_seen_at,last_verified_at,closed_at",
        filters={"status": "eq.open"},
        max_rows=10000,
    )
    now = utc_now_iso()
    s_loaded = j_loaded = 0
    for r in s_rows:
        dom = _norm_domain(r.get("domain"))
        if not dom:
            continue
        ats_prov = r.get("ats_provider")
        refresh_tier = "ats_daily" if ats_prov else "native_stale"
        next_at = r.get("ats_next_due_at") if ats_prov else r.get("next_due_at")
        payload_obj = {
            "domain": dom,
            "name": r.get("name") or dom,
            "website_url": r.get("website_url") or f"https://{dom}",
            "yc_slug": r.get("yc_slug"),
            "yc_batch": r.get("yc_batch") or "",
            "one_liner": r.get("one_liner") or "",
            "operational_status": "Active",
            "hq_location": r.get("hq_location") or "",
            "pricing_model": r.get("pricing_model") or "unknown",
            "careers_type": r.get("careers_type") or "none",
            "careers_url": r.get("careers_url") or "",
            "ats_provider": ats_prov,
            "ats_slug": r.get("ats_board_slug"),
            "open_jobs_count": int(r.get("open_jobs_count") or 0),
            "total_raised_usd": r.get("total_raised_usd"),
            "quality_score": 90.0,
            "quality_decision": "APPROVED",
            "verification_status": "VERIFIED",
        }
        store.conn.execute(
            """
            INSERT OR REPLACE INTO companies (
                domain, name, payload_json, quality_decision, verification_status,
                quality_score, pipeline_version, revision, last_verified_at,
                refresh_tier, next_refresh_at, content_hash, consecutive_failures
            ) VALUES (?, ?, ?, 'APPROVED', 'VERIFIED', 90.0, 'v5.4-hydrated', 1, ?, ?, ?, ?, 0)
            """,
            (
                dom,
                payload_obj["name"],
                json.dumps(payload_obj),
                r.get("last_verified_at") or now,
                refresh_tier,
                next_at or now,
                r.get("content_hash") or "",
            ),
        )
        s_loaded += 1

    for j in j_rows:
        dom = _norm_domain(j.get("startup_domain"))
        if not dom:
            continue
        job_payload = {
            "global_id": j["global_id"],
            "company_domain": dom,
            "title": j.get("title") or "",
            "ats_type": j.get("ats_type") or "native_website",
            "ats_slug": j.get("ats_slug"),
            "ats_id": j.get("ats_id"),
            "job_url": j.get("url") or "",
            "apply_url": j.get("apply_url") or j.get("url") or "",
            "location": j.get("location_raw") or "",
            "salary_currency": j.get("salary_currency"),
            "salary_min": j.get("salary_min"),
            "salary_max": j.get("salary_max"),
            "salary_quote": j.get("salary_summary"),
        }
        store.conn.execute(
            """
            INSERT OR REPLACE INTO jobs (
                global_id, company_domain, title, payload_json, verification_status,
                pipeline_version, revision, last_verified_at, status,
                missed_runs_count, content_hash, closed_at
            ) VALUES (?, ?, ?, ?, 'VERIFIED', 'v5.4-hydrated', 1, ?, ?, ?, ?, ?)
            """,
            (
                j["global_id"],
                dom,
                job_payload["title"],
                json.dumps(job_payload),
                j.get("last_verified_at") or now,
                j.get("status") or "open",
                int(j.get("missed_runs_count") or 0),
                j.get("content_hash") or "",
                j.get("closed_at"),
            ),
        )
        j_loaded += 1

    store.conn.commit()
    return {"startups_hydrated": s_loaded, "jobs_hydrated": j_loaded}


def push_system2_to_supabase(
    sb: SupabaseREST,
    *,
    updated_startup_domains: list[str],
    store: Any,
    rep: dict[str, Any],
    started_ts: float,
) -> dict[str, Any]:
    """Push System 2 refreshed startups and job open/update/close transitions back to Supabase."""
    import json

    db_run_id = sb.start_run("refresh_due_v5", notes=f"run_at={rep.get('run_at')}")
    now = utc_now_iso()
    domains = sorted(set(_norm_domain(d) for d in updated_startup_domains if d))
    s_upserts: list[dict[str, Any]] = []
    j_upserts: list[dict[str, Any]] = []

    if domains:
        placeholders = ",".join("?" for _ in domains)
        c_rows = store.conn.execute(
            f"SELECT * FROM companies WHERE domain IN ({placeholders})", domains
        ).fetchall()
        for r in c_rows:
            pl = json.loads(r["payload_json"])
            ats_prov = pl.get("ats_provider")
            open_cnt = store.conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE company_domain = ? AND status = 'open'",
                (r["domain"],),
            ).fetchone()[0]
            s_upserts.append({
                "domain": r["domain"],
                "name": r["name"],
                "website_url": pl.get("website_url") or f"https://{r['domain']}",
                "yc_slug": pl.get("yc_slug"),
                "yc_batch": pl.get("yc_batch") or None,
                "one_liner": pl.get("one_liner") or None,
                "primary_category": ((pl.get("industry") or "").strip()[:120] or "EnterpriseSaaS"),
                "pricing_model": pl.get("pricing_model") or "unknown",
                "hq_location": pl.get("hq_location") or None,
                "ats_provider": ats_prov,
                "ats_board_slug": pl.get("ats_slug"),
                "ats_confidence": 95 if ats_prov else 0,
                "careers_type": pl.get("careers_type") or "none",
                "careers_url": pl.get("careers_url") or None,
                "liveness_status": "alive",
                "open_jobs_count": int(open_cnt),
                "content_hash": r["content_hash"] or _sha256_text(f"{r['domain']}|{open_cnt}"),
                "last_verified_at": r["last_verified_at"] or now,
                "next_due_at": r["next_refresh_at"] or plus_days_iso(1 if ats_prov else 14),
                "ats_next_due_at": r["next_refresh_at"] or plus_days_iso(1 if ats_prov else 14),
                "updated_at": now,
            })

        j_rows = store.conn.execute(
            f"SELECT * FROM jobs WHERE company_domain IN ({placeholders})", domains
        ).fetchall()
        for j in j_rows:
            jpl = json.loads(j["payload_json"])
            url = (jpl.get("job_url") or jpl.get("url") or "").strip()
            if not url:
                continue
            ats_t = jpl.get("ats_type") or "native_website"
            is_rem = bool(jpl.get("is_remote"))
            j_upserts.append({
                "global_id": j["global_id"],
                "startup_domain": j["company_domain"],
                "ats_type": ats_t,
                "ats_slug": (jpl.get("ats_slug") or j["company_domain"]).strip(),
                "ats_id": str(jpl.get("ats_id") or str(j["global_id"]).split(":")[-1])[:120],
                "url": url,
                "apply_url": jpl.get("apply_url") or url,
                "title": j["title"],
                "role_family": jpl.get("role_family") or "other",
                "seniority": jpl.get("seniority") or "mid",
                "workplace_type": jpl.get("workplace_type") or ("remote" if is_rem else "unknown"),
                "is_remote": is_rem,
                "location_raw": jpl.get("location") or None,
                "salary_currency": jpl.get("salary_currency"),
                "salary_min": jpl.get("salary_min"),
                "salary_max": jpl.get("salary_max"),
                "salary_summary": jpl.get("salary_quote"),
                "content_hash": j["content_hash"] or _sha256_text(f"{j['global_id']}|{j['title']}"),
                "status": j["status"],
                "missed_runs_count": int(j["missed_runs_count"] or 0),
                "last_seen_at": j["last_verified_at"] or now,
                "last_verified_at": now,
                "closed_at": j["closed_at"],
                "updated_at": now,
            })

    s_upserts = _dedupe_rows(s_upserts, lambda r: r["domain"])
    j_upserts = _dedupe_rows(j_upserts, lambda r: r["global_id"])

    try:
        s_cnt = sb.upsert_batch("startups", s_upserts, on_conflict="domain")
        j_cnt = sb.upsert_batch("jobs", j_upserts, on_conflict="global_id")
        t1 = rep.get("tier1_ats") or {}
        sb.finish_run(
            db_run_id,
            started_ts,
            "success",
            startups_synced=s_cnt,
            founders_synced=0,
            boards_polled=int(t1.get("due") or 0),
            jobs_opened=int(t1.get("jobs_opened") or 0),
            jobs_closed=int(t1.get("jobs_closed") or 0),
            jobs_updated=int(t1.get("jobs_updated") or 0),
            run_report=rep,
        )
        return {"ok": True, "db_run_id": db_run_id, "startups_synced": s_cnt, "jobs_synced": j_cnt}
    except Exception as exc:
        sb.finish_run(db_run_id, started_ts, "failed", notes=str(exc)[:500])
        raise

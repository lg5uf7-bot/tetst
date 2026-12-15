"""Strict v5 Data Quality Gate, Field-Level Publication Policy, Scoring & Safe-Upsert Engine."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from extractors.deterministic import is_plausible_job_title, sanitize_avatar_url

# Explicit quality statuses
VERIFIED = "VERIFIED"
VERIFIED_WITH_LIMITATIONS = "VERIFIED_WITH_LIMITATIONS"
NEEDS_REVIEW = "NEEDS_REVIEW"
UNVERIFIED = "UNVERIFIED"
INVALID = "INVALID"
STALE = "STALE"
MISSING = "MISSING"

# Publication decisions
APPROVED = "APPROVED"
QUARANTINED = "QUARANTINED"
REJECTED = "REJECTED"


def normalize_company_domain(website: str, raw_domain: str = "") -> str:
    src = (raw_domain or website or "").strip().lower()
    src = re.sub(r"^https?://", "", src)
    src = src.split("/")[0].split("?")[0].lstrip("www.")
    return src


def _is_stale(extracted_at: str | None, max_age_days: int = 30) -> bool:
    if not extracted_at:
        return False
    try:
        dt = datetime.fromisoformat(extracted_at.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - dt).days > max_age_days
    except Exception:
        return False


def evaluate_company_record(raw_record: dict[str, Any], dataset_name: str = "daily", pipeline_version: str = "v5.1") -> dict[str, Any]:
    """
    Execute: NORMALIZATION -> FIELD-LEVEL VALIDATION -> CROSS-FIELD CONSISTENCY ->
    SOURCE PROVENANCE -> DUPLICATE DETECTION -> EXPLAINABLE 8-DIM SCORING -> DECISION ENGINE.
    """
    comp = dict(raw_record.get("startup") or raw_record)
    name = " ".join((comp.get("name") or "").split()).strip()
    website = (comp.get("website_url") or comp.get("website") or "").strip()
    dom = normalize_company_domain(website, comp.get("domain") or "")
    op_status = (comp.get("operational_status") or comp.get("status") or "Active").strip()
    home_meta = (comp.get("pages_meta") or [{}])[0] if comp.get("pages_meta") else {}
    home_http = comp.get("home_http_code", home_meta.get("http_code"))
    home_final = comp.get("home_final_url", home_meta.get("final_url") or website)
    home_provider = comp.get("home_provider", home_meta.get("provider") or "unknown")
    home_chars = comp.get("home_chars", home_meta.get("chars"))
    extracted_at = comp.get("extracted_at") or datetime.now(timezone.utc).isoformat()

    reasons: list[str] = []
    review_cases: list[dict[str, Any]] = []
    quarantined_jobs: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # 1. Identity & Domain Ownership Validation
    # ------------------------------------------------------------------
    if not name or not dom or "." not in dom or not website.startswith("http"):
        identity_status = INVALID
        reasons.append("missing_or_invalid_domain")
    elif op_status in ("Inactive",) and (home_provider == "failed" or (home_http or 0) >= 400 or (home_http or 0) == 0):
        identity_status = STALE
        reasons.append("inactive_company_dead_domain")
    elif op_status == "Acquired" and ((home_http or 0) >= 400 or (home_http or 0) == 0):
        identity_status = STALE
        reasons.append("acquired_company_unreachable_domain")
    elif (home_http or 0) >= 400 or (home_http or 0) == 0 or (home_provider == "failed" and (home_chars or 0) < 20):
        identity_status = NEEDS_REVIEW
        reasons.append("website_unreachable_or_blocked_or_empty_spa_shell")
    else:
        final_dom = normalize_company_domain(home_final or "")
        name_root = re.sub(r"[^a-z0-9]", "", name.lower())
        dom_root = re.sub(r"[^a-z0-9]", "", dom.split(".")[0])
        final_root = re.sub(r"[^a-z0-9]", "", final_dom.split(".")[0]) if final_dom else dom_root
        former_roots = [re.sub(r"[^a-z0-9]", "", fn.lower()) for fn in (comp.get("former_names") or [])]

        same_registrable_root = bool(
            final_dom and dom and (final_dom == dom or final_dom.endswith(f".{dom}") or dom.endswith(f".{final_dom}"))
        )
        cross_domain_redirect = bool(
            final_dom and not same_registrable_root and dom_root not in final_root and final_root not in dom_root
        )
        # Allow documented rebrands (e.g. afer.ai -> wafer.ai when former_names/name matches)
        rebrand_ok = bool(
            cross_domain_redirect
            and ((name_root and (name_root in final_root or final_root in name_root)) or any(fr and fr in final_root for fr in former_roots))
        )
        if op_status == "Acquired" and cross_domain_redirect and not rebrand_ok:
            identity_status = NEEDS_REVIEW
            reasons.append(f"acquired_cross_domain_redirect:{dom}->{final_dom}")
            review_cases.append({
                "company_domain": dom, "entity_type": "company", "field_name": "website_url",
                "issue_type": "contradiction", "existing_verified_value": website,
                "proposed_value": home_final, "root_cause_group": "cross_domain_redirect",
            })
        elif cross_domain_redirect and not rebrand_ok:
            identity_status = NEEDS_REVIEW
            reasons.append(f"cross_domain_redirect:{dom}->{final_dom}")
            review_cases.append({
                "company_domain": dom, "entity_type": "company", "field_name": "domain",
                "issue_type": "ambiguous_identity", "existing_verified_value": dom,
                "proposed_value": final_dom, "root_cause_group": "cross_domain_redirect",
            })
        else:
            identity_status = VERIFIED

    # ------------------------------------------------------------------
    # 2. Traceable Sources & Provenance
    # ------------------------------------------------------------------
    has_yc = bool(comp.get("yc_slug"))
    has_live_web = bool(home_provider != "failed" and (home_http or 0) == 200)
    if has_yc and has_live_web:
        sources_status = VERIFIED
    elif has_yc or has_live_web:
        sources_status = VERIFIED_WITH_LIMITATIONS
    else:
        sources_status = UNVERIFIED
        reasons.append("no_traceable_live_source")

    # ------------------------------------------------------------------
    # 3. ATS Ownership & Rejected Evidence Preservation
    # ------------------------------------------------------------------
    for rej_ats in raw_record.get("rejected_ats") or comp.get("rejected_ats") or []:
        quarantined_jobs.append({
            "company_domain": dom or name.lower(),
            "proposed_title": f"[ATS_BOARD:{rej_ats.get('provider')}:{rej_ats.get('slug')}]",
            "ats_type": rej_ats.get("provider") or "ats",
            "reason_code": "unverified_ats_ownership",
            "decision": REJECTED,
            "proposed_payload": rej_ats,
            "raw_evidence": {"reason": rej_ats.get("reason")},
        })
        review_cases.append({
            "company_domain": dom or name.lower(), "entity_type": "ats_board", "field_name": "ats_slug",
            "issue_type": "unverified_ownership", "existing_verified_value": None,
            "proposed_value": f"{rej_ats.get('provider')}:{rej_ats.get('slug')}",
            "evidence": rej_ats, "root_cause_group": "ats_ownership_collision",
        })

    for rej_pg in raw_record.get("rejected_careers_pages") or comp.get("rejected_careers_pages") or []:
        review_cases.append({
            "company_domain": dom or name.lower(), "entity_type": "careers_page", "field_name": "careers_url",
            "issue_type": "missing_evidence" if rej_pg.get("reason") != "redirected_to_homepage" else "contradiction",
            "existing_verified_value": None, "proposed_value": rej_pg.get("url"),
            "evidence": rej_pg, "root_cause_group": f"careers_{rej_pg.get('reason')}",
        })

    # ------------------------------------------------------------------
    # 4. Field-Level Job Validation + Duplicate Detection
    # ------------------------------------------------------------------
    raw_jobs = raw_record.get("jobs") or comp.get("jobs") or []
    approved_jobs: list[dict[str, Any]] = []
    seen_job_keys: set[str] = set()
    dup_jobs_blocked = 0

    for j in raw_jobs:
        title = " ".join((j.get("title") or "").split()).strip()
        ats_type = (j.get("ats_type") or "").strip()
        j_url = (j.get("job_url") or "").strip()
        src_url = (j.get("source_url") or j_url or website).strip()
        norm_key = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()

        if not title or not j_url or not j_url.startswith("http"):
            quarantined_jobs.append({
                "company_domain": dom, "proposed_title": title or "<empty>", "ats_type": ats_type,
                "reason_code": "missing_title_or_url", "decision": REJECTED,
                "proposed_payload": j, "raw_evidence": {"source_url": src_url},
            })
            continue
        if norm_key in seen_job_keys:
            dup_jobs_blocked += 1
            quarantined_jobs.append({
                "company_domain": dom, "proposed_title": title, "ats_type": ats_type,
                "reason_code": "duplicate_job_title", "decision": REJECTED,
                "proposed_payload": j, "raw_evidence": {"duplicate_of": norm_key},
            })
            continue
        if ats_type == "native_website" and not is_plausible_job_title(title, name):
            quarantined_jobs.append({
                "company_domain": dom, "proposed_title": title, "ats_type": ats_type,
                "reason_code": "implausible_native_job_title", "decision": REJECTED,
                "proposed_payload": j, "raw_evidence": {"source_url": src_url},
            })
            review_cases.append({
                "company_domain": dom, "entity_type": "job", "field_name": "title",
                "issue_type": "missing_evidence", "existing_verified_value": None,
                "proposed_value": title, "evidence": j, "root_cause_group": "native_title_noise",
            })
            continue
        # Guard: if a native_website job link points to an external ATS board (e.g. partner board), verify slug matches company
        if ats_type == "native_website":
            ext_ats_m = re.search(
                r"https?://(?:jobs\.ashbyhq\.com/|(?:boards|job-boards)\.greenhouse\.io/|jobs\.lever\.co/|apply\.workable\.com/|jobs\.gem\.com/|ats\.rippling\.com/(?:[a-z]{2}-[A-Z]{2}/)?|(?:app|jobs)\.dover\.com/(?:jobs/|apply/|careers/)?)([a-zA-Z0-9._-]+)",
                j_url,
                re.I,
            )
            if ext_ats_m:
                ext_slug = re.sub(r"[^a-z0-9]", "", ext_ats_m.group(1).lower())
                c_name_root = re.sub(r"[^a-z0-9]", "", name.lower())
                c_dom_root = re.sub(r"[^a-z0-9]", "", dom.split(".")[0])
                c_former = [re.sub(r"[^a-z0-9]", "", fn.lower()) for fn in (comp.get("former_names") or [])]
                slug_ok = any(
                    tok and len(tok) >= 3 and (tok in ext_slug or ext_slug in tok)
                    for tok in [c_name_root, c_dom_root, *c_former]
                )
                if not slug_ok:
                    quarantined_jobs.append({
                        "company_domain": dom, "proposed_title": title, "ats_type": ats_type,
                        "reason_code": "unverified_outbound_ats_link", "decision": REJECTED,
                        "proposed_payload": j, "raw_evidence": {"job_url": j_url, "ext_slug": ext_ats_m.group(1)},
                    })
                    review_cases.append({
                        "company_domain": dom, "entity_type": "job", "field_name": "job_url",
                        "issue_type": "unverified_ownership", "existing_verified_value": None,
                        "proposed_value": j_url, "evidence": j, "root_cause_group": "outbound_ats_mismatch",
                    })
                    continue
        if op_status in ("Inactive", "Acquired") and ats_type in ("waas", "native_website"):
            quarantined_jobs.append({
                "company_domain": dom, "proposed_title": title, "ats_type": ats_type,
                "reason_code": f"stale_job_on_{op_status.lower()}_startup", "decision": QUARANTINED,
                "proposed_payload": j, "raw_evidence": {"operational_status": op_status},
            })
            continue

        # Validate salary field independently (missing salary != invalid job)
        smin, smax = j.get("salary_min"), j.get("salary_max")
        sal_valid = (smin is None and smax is None) or (
            isinstance(smin, (int, float)) and 25_000 <= smin <= 1_500_000 and (smax is None or smax >= smin)
        )
        if not sal_valid:
            j = {**j, "salary_min": None, "salary_max": None, "salary_currency": None, "salary_quote": ""}
            review_cases.append({
                "company_domain": dom, "entity_type": "job", "field_name": "salary",
                "issue_type": "missing_evidence", "existing_verified_value": None,
                "proposed_value": smin, "root_cause_group": "salary_out_of_bounds",
            })

        seen_job_keys.add(norm_key)
        approved_jobs.append({
            **j,
            "company_domain": dom,
            "verification_status": VERIFIED,
            "quality_decision": APPROVED,
            "pipeline_version": pipeline_version,
        })

    if approved_jobs:
        jobs_status = VERIFIED if not any(qj["decision"] == QUARANTINED for qj in quarantined_jobs) else VERIFIED_WITH_LIMITATIONS
    elif any(qj["decision"] == QUARANTINED for qj in quarantined_jobs):
        jobs_status = STALE
    else:
        jobs_status = MISSING  # No open jobs is NOT an error

    # ------------------------------------------------------------------
    # 5. Field-Level Founder Validation
    # ------------------------------------------------------------------
    raw_founders = raw_record.get("founders") or []
    approved_founders: list[dict[str, Any]] = []
    verified_li_count = 0
    unverified_li_count = 0
    for f in raw_founders:
        fn = " ".join((f.get("full_name") or "").split()).strip()
        if not fn:
            continue
        av = sanitize_avatar_url(f.get("avatar_url"))
        li_url = f.get("linkedin_url") or f.get("verified_linkedin")
        li_status = f.get("linkedin_status") or ("verified" if li_url else "missing")
        if li_status == "verified" and li_url:
            verified_li_count += 1
            f_ver_status = VERIFIED
        elif li_url and li_status != "verified":
            # Do NOT publish unverified LinkedIn collisions to production; quarantine for review!
            unverified_li_count += 1
            f_ver_status = VERIFIED_WITH_LIMITATIONS
            review_cases.append({
                "company_domain": dom, "entity_type": "founder", "field_name": "linkedin_url",
                "issue_type": "unverified_ownership", "existing_verified_value": None,
                "proposed_value": li_url, "evidence": {"full_name": fn}, "root_cause_group": "unverified_linkedin",
            })
            li_url = None
            li_status = "unverified"
        else:
            f_ver_status = VERIFIED_WITH_LIMITATIONS

        approved_founders.append({
            **f,
            "company_domain": dom,
            "full_name": fn,
            "linkedin_url": li_url,
            "linkedin_status": li_status,
            "avatar_url": av,
            "verification_status": f_ver_status,
            "pipeline_version": pipeline_version,
        })

    if not approved_founders:
        founders_status = MISSING
    elif unverified_li_count == 0:
        founders_status = VERIFIED
    else:
        founders_status = VERIFIED_WITH_LIMITATIONS

    # ------------------------------------------------------------------
    # 6. Funding Validation (MISSING != INVALID!)
    # ------------------------------------------------------------------
    f_usd = comp.get("total_raised_usd") or comp.get("funding_usd")
    f_conf = comp.get("funding_confidence") or "missing"
    f_tier = comp.get("funding_tier")
    f_url = comp.get("funding_url") or ""
    if not f_usd:
        funding_status = MISSING
    elif f_conf in ("verified_primary", "verified_press") and f_url:
        funding_status = VERIFIED
    elif f_conf == "aggregator_estimate" and f_url:
        funding_status = VERIFIED_WITH_LIMITATIONS
    else:
        funding_status = NEEDS_REVIEW
        f_usd = None  # Protect production from unverified/unsourced funding claims
        review_cases.append({
            "company_domain": dom, "entity_type": "funding", "field_name": "total_raised_usd",
            "issue_type": "missing_evidence", "existing_verified_value": None,
            "proposed_value": comp.get("total_raised_usd") or comp.get("funding_usd"),
            "root_cause_group": "unsourced_funding",
        })

    # ------------------------------------------------------------------
    # 7. Media Validation (Logo + Avatars)
    # ------------------------------------------------------------------
    logo_ok = bool(comp.get("logo_verified") or comp.get("logo_url"))
    media_status = VERIFIED if logo_ok else MISSING

    # ------------------------------------------------------------------
    # 8. Cross-Field Consistency & Freshness
    # ------------------------------------------------------------------
    stale_flag = _is_stale(extracted_at)
    if stale_flag:
        consistency_status = STALE
        reasons.append("stale_evidence")
    elif identity_status in (INVALID, NEEDS_REVIEW, STALE):
        consistency_status = identity_status
    else:
        consistency_status = VERIFIED

    # ------------------------------------------------------------------
    # Transparent Rule-Based 8-Dimension Scoring (0 - 100)
    # ------------------------------------------------------------------
    dim_scores = {
        "identity": 20.0 if identity_status == VERIFIED else (8.0 if identity_status == NEEDS_REVIEW else 0.0),
        "sources": 15.0 if sources_status == VERIFIED else (10.0 if sources_status == VERIFIED_WITH_LIMITATIONS else 0.0),
        "hiring": 10.0 if (approved_jobs or not comp.get("rejected_careers_pages")) else 6.0,
        "jobs": 15.0 if jobs_status in (VERIFIED, MISSING) else (11.0 if jobs_status == VERIFIED_WITH_LIMITATIONS else 4.0),
        "founders": 15.0 if founders_status in (VERIFIED, MISSING) else 11.0,
        "funding": 10.0 if funding_status == VERIFIED else (8.0 if funding_status in (VERIFIED_WITH_LIMITATIONS, MISSING) else 4.0),
        "media": 5.0 if media_status == VERIFIED else 2.5,
        "consistency_freshness": 10.0 if consistency_status == VERIFIED else (4.0 if consistency_status in (NEEDS_REVIEW, STALE) else 0.0),
    }
    quality_score = round(sum(dim_scores.values()), 2)

    field_statuses = {
        "identity": identity_status,
        "sources": sources_status,
        "jobs": jobs_status,
        "founders": founders_status,
        "funding": funding_status,
        "media": media_status,
        "consistency_freshness": consistency_status,
    }

    # ------------------------------------------------------------------
    # Decision Engine: APPROVED | QUARANTINED | REJECTED
    # ------------------------------------------------------------------
    if identity_status == INVALID:
        decision = REJECTED
        overall_status = INVALID
    elif identity_status in (NEEDS_REVIEW, STALE) or sources_status == UNVERIFIED:
        decision = QUARANTINED
        overall_status = identity_status if identity_status in (NEEDS_REVIEW, STALE) else UNVERIFIED
    elif any(v in (VERIFIED_WITH_LIMITATIONS, MISSING) for v in field_statuses.values()):
        decision = APPROVED
        overall_status = VERIFIED_WITH_LIMITATIONS
    else:
        decision = APPROVED
        overall_status = VERIFIED

    clean_company = {
        "domain": dom,
        "name": name,
        "website_url": website,
        "yc_slug": comp.get("yc_slug"),
        "yc_batch": comp.get("yc_batch") or comp.get("batch") or "",
        "one_liner": comp.get("one_liner") or "",
        "description": comp.get("description") or "",
        "industry": comp.get("industry") or "",
        "sub_categories": comp.get("sub_categories") or [],
        "smart_tags": comp.get("smart_tags") or [],
        "team_size": comp.get("team_size"),
        "year_founded": comp.get("year_founded"),
        "yc_stage": comp.get("yc_stage") or "",
        "regions": comp.get("regions") or [],
        "is_open_source": bool(comp.get("is_open_source")),
        "github_url": comp.get("github_url") or "",
        "social_links": comp.get("social_links") or {},
        "contact_emails": comp.get("contact_emails") or [],
        "yc_url": comp.get("yc_url") or "",
        "operational_status": op_status,
        "hq_location": comp.get("hq_location") or "",
        "pricing_model": comp.get("pricing_model") or "unknown",
        "careers_type": "ats" if comp.get("verified_ats") or comp.get("ats_provider") else ("waas" if comp.get("waas_jobs_count") else ("custom_website" if approved_jobs else "none")),
        "careers_url": comp.get("careers_url") or (approved_jobs[0]["job_url"] if approved_jobs else ""),
        "ats_provider": comp.get("ats_provider") or (comp.get("verified_ats") or {}).get("provider"),
        "ats_slug": comp.get("ats_slug") or (comp.get("verified_ats") or {}).get("slug"),
        "open_jobs_count": len(approved_jobs),
        "total_raised_usd": f_usd,
        "funding_confidence": f_conf if f_usd else "missing",
        "funding_tier": f_tier if f_usd else None,
        "funding_url": f_url if f_usd else "",
        "logo_url": comp.get("logo_url") or "",
        "field_statuses": field_statuses,
        "quality_score": quality_score,
        "dimension_scores": dim_scores,
        "quality_decision": decision,
        "verification_status": overall_status,
        "source_url": comp.get("source_url") or website,
        "pipeline_version": pipeline_version,
        "extracted_at": extracted_at,
    }

    return {
        "decision": decision,
        "verification_status": overall_status,
        "quality_score": quality_score,
        "dimension_scores": dim_scores,
        "field_statuses": field_statuses,
        "reasons": reasons,
        "duplicate_jobs_blocked": dup_jobs_blocked,
        "approved_company": clean_company if decision == APPROVED else None,
        "approved_jobs": approved_jobs if decision == APPROVED else [],
        "approved_founders": approved_founders if decision == APPROVED else [],
        "quarantined_company": None if decision == APPROVED else {
            "company_domain": dom or name.lower(),
            "company_name": name,
            "dataset_name": dataset_name,
            "decision": decision,
            "reason_codes": reasons,
            "proposed_payload": clean_company,
            "raw_evidence": {"home_http": home_http, "home_final": home_final, "home_provider": home_provider, "operational_status": op_status},
            "pipeline_version": pipeline_version,
        },
        "quarantined_jobs": quarantined_jobs,
        "review_cases": review_cases,
    }


def safe_merge_production_record(
    existing_row: dict[str, Any] | None,
    proposed_row: dict[str, Any],
    *,
    protected_fields: tuple[str, ...] = ("total_raised_usd", "funding_confidence", "logo_url", "ats_provider", "ats_slug", "pricing_model"),
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """
    Protect production data against silent downgrades or contradictory overwrites:
    - Never overwrite a previously VERIFIED/non-empty field with missing/unknown/weaker value.
    - If a contradictory value arrives for an already verified field, keep the verified value and emit a review_case.
    """
    if not existing_row:
        return dict(proposed_row), []

    merged = dict(existing_row)
    blocked_reviews: list[dict[str, Any]] = []
    old_statuses = existing_row.get("field_statuses") or {}
    new_statuses = proposed_row.get("field_statuses") or {}

    for k, new_val in proposed_row.items():
        if k in ("revision", "last_verified_at", "extracted_at", "field_statuses", "dimension_scores"):
            continue
        old_val = existing_row.get(k)
        if k in protected_fields:
            is_new_empty = new_val in (None, "", "unknown", "missing")
            is_old_populated = old_val not in (None, "", "unknown", "missing")
            if is_old_populated and is_new_empty:
                blocked_reviews.append({
                    "company_domain": existing_row["domain"],
                    "entity_type": "company",
                    "field_name": k,
                    "issue_type": "overwrite_blocked",
                    "existing_verified_value": old_val,
                    "proposed_value": new_val,
                    "root_cause_group": "downgrade_prevented",
                })
                continue
            # Prevent Tier-4 aggregator from overwriting Tier-1/2 primary/press funding
            if k == "total_raised_usd" and is_old_populated and old_val != new_val:
                old_tier = existing_row.get("funding_tier") or 9
                new_tier = proposed_row.get("funding_tier") or 9
                if old_tier <= 2 and new_tier > old_tier:
                    blocked_reviews.append({
                        "company_domain": existing_row["domain"],
                        "entity_type": "funding",
                        "field_name": "total_raised_usd",
                        "issue_type": "contradiction",
                        "existing_verified_value": old_val,
                        "proposed_value": new_val,
                        "root_cause_group": "weaker_source_overwrite_blocked",
                    })
                    continue
                if old_statuses.get("funding") == VERIFIED and new_statuses.get("funding") != VERIFIED:
                    continue
        if new_val not in (None, ""):
            merged[k] = new_val

    merged["field_statuses"] = {**old_statuses, **new_statuses}
    merged["revision"] = int(existing_row.get("revision") or 1) + 1
    return merged, blocked_reviews

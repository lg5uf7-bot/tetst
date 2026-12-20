"""Canonical Pydantic v2 schemas and RunReport observability contracts."""
from __future__ import annotations

import hashlib
import html as _html
import json
import re
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def stable_hash(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


_TAG_RE = re.compile(r"<[^>]+>")
_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "fbclid", "gclid", "mc_cid", "mc_eid"}


def clean_plain_text(val: str | None, max_len: int = 400) -> str:
    if not val:
        return ""
    txt = _html.unescape(_TAG_RE.sub(" ", str(val)))
    txt = " ".join(txt.split())
    return txt[:max_len].strip()


def normalize_canonical_url(url: str | None) -> str:
    if not url:
        return ""
    u = url.strip()
    if not u.startswith(("http://", "https://")):
        return ""
    p = urlparse(u)
    clean_q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=False) if k.lower() not in _TRACKING_PARAMS]
    path = p.path.rstrip("/") or "/"
    return urlunparse((p.scheme.lower(), p.netloc.lower(), path, "", urlencode(clean_q), ""))


class StartupRecord(BaseModel):
    domain: str
    name: str
    website_url: str
    yc_slug: str | None = None
    yc_batch: str | None = None
    one_liner: str | None = None
    description: str | None = None
    description_source: str = "yc"
    primary_category: str = "uncategorized"
    sub_categories: list[str] = Field(default_factory=list)
    smart_tags: list[str] = Field(default_factory=list)
    use_cases: list[str] = Field(default_factory=list)
    ai_tier: str = "non_ai"
    business_model: str | None = None
    pricing_model: str | None = None
    target_customer: str | None = None
    what_sets_it_apart: str | None = None
    hq_location: str | None = None
    country: str | None = None
    funding_stage: str | None = None
    total_raised_usd: int | None = None
    year_founded: int | None = None
    team_size: int | None = None
    is_open_source: bool = False
    github_url: str | None = None
    github_stars: int = 0
    producthunt_slug: str | None = None
    producthunt_votes: int | None = None
    sec_cik: str | None = None
    wikidata_id: str | None = None
    social_links: dict[str, str] = Field(default_factory=dict)
    contact_emails: list[str] = Field(default_factory=list)
    ats_provider: str | None = None
    ats_board_slug: str | None = None
    ats_confidence: int = 0
    careers_type: str = "unfound"  # ats_api | custom_careers | unfound
    careers_url: str | None = None
    custom_careers_evidence: str | None = None
    liveness_status: str = "active"  # active | parked | dead | acquired | inactive
    open_jobs_count: int = 0
    data_sources: list[str] = Field(default_factory=list)
    field_sources: dict[str, str] = Field(default_factory=dict)
    classification_confidence: float | None = None
    classification_route: str = "auto"  # auto | review
    content_hash: str = ""

    def compute_hash(self) -> str:
        self.content_hash = stable_hash({
            "name": self.name,
            "description": self.description,
            "ats_provider": self.ats_provider,
            "ats_board_slug": self.ats_board_slug,
            "primary_category": self.primary_category,
            "ai_tier": self.ai_tier,
            "liveness_status": self.liveness_status,
        })
        return self.content_hash


class JobRecord(BaseModel):
    global_id: str
    startup_domain: str
    ats_type: str
    ats_slug: str
    ats_id: str
    url: str
    apply_url: str
    title: str
    department: str | None = None
    team: str | None = None
    role_family: str | None = None
    seniority: str | None = None
    employment_type: str | None = None
    workplace_type: str | None = None
    is_remote: bool = False
    location_raw: str | None = None
    country_iso: str | None = None
    region: str | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    salary_summary: str | None = None
    salary_status: str = "not_listed"  # listed | not_listed
    offers_equity: bool = False
    required_skills: list[str] = Field(default_factory=list)
    description_plain: str | None = None
    data_sources: list[str] = Field(default_factory=list)
    field_sources: dict[str, str] = Field(default_factory=dict)
    classification_confidence: float | None = None
    classification_route: str = "auto"
    status: str = "open"
    posted_at: str | None = None
    content_hash: str = ""

    def compute_hash(self) -> str:
        self.content_hash = stable_hash({
            "title": self.title,
            "location_raw": self.location_raw,
            "department": self.department,
            "salary_min": self.salary_min,
            "salary_max": self.salary_max,
            "description_plain": (self.description_plain or "")[:500],
        })
        return self.content_hash


class FounderRecord(BaseModel):
    startup_domain: str
    name_key: str
    full_name: str
    role_type: str = "founder"
    title: str = "Founder"
    is_current: bool = True
    headline: str | None = None
    location: str | None = None
    bio: str | None = None
    bio_source: str = "primary"  # primary | ai_synthesized | verified_assembled | empty
    avatar_url: str | None = None
    x_handle: str | None = None
    x_followers: int | None = None
    github_url: str | None = None
    portfolio_url: str | None = None
    producthunt_handle: str | None = None
    social_links: dict[str, str] = Field(default_factory=dict)
    past_companies: list[str] = Field(default_factory=list)
    education: list[str] = Field(default_factory=list)
    is_repeat_founder: bool = False
    sources_used: list[str] = Field(default_factory=list)
    field_sources: dict[str, str] = Field(default_factory=dict)
    evidence_url: str | None = None
    confidence: float = 0.85
    classification_route: str = "auto"


class NewsRecord(BaseModel):
    canonical_url: str
    title: str
    summary: str | None = None
    source_name: str
    source_type: Literal["rss", "api"] = "rss"
    startup_domain: str | None = None
    topic_tags: list[str] = Field(default_factory=list)
    published_at: str | None = None
    content_hash: str = ""

    def compute_hash(self) -> str:
        self.content_hash = stable_hash({
            "canonical_url": self.canonical_url,
            "title": self.title,
            "published_at": self.published_at,
        })
        return self.content_hash


class DealRecord(BaseModel):
    canonical_url: str
    company_name: str
    startup_domain: str | None = None
    deal_type: Literal["announced_round", "sec_form_d"]
    round_stage: str | None = None
    amount_usd: int | None = None
    original_currency: str = "USD"
    lead_investors: list[str] = Field(default_factory=list)
    source_name: str
    summary: str | None = None
    announced_at: str | None = None
    confidence: float = 0.85
    content_hash: str = ""

    def compute_hash(self) -> str:
        self.content_hash = stable_hash({
            "canonical_url": self.canonical_url,
            "company_name": self.company_name,
            "deal_type": self.deal_type,
            "round_stage": self.round_stage,
            "amount_usd": self.amount_usd,
        })
        return self.content_hash


class EventRecord(BaseModel):
    canonical_url: str
    title: str
    source_name: str
    starts_at: str
    ends_at: str | None = None
    timezone: str = "UTC"
    is_online: bool = False
    city: str | None = None
    country: str | None = None
    venue: str | None = None
    organizer_name: str | None = None
    startup_domain: str | None = None
    category_tags: list[str] = Field(default_factory=list)
    is_cancelled: bool = False
    content_hash: str = ""

    def compute_hash(self) -> str:
        self.content_hash = stable_hash({
            "canonical_url": self.canonical_url,
            "title": self.title,
            "starts_at": self.starts_at,
            "is_cancelled": self.is_cancelled,
        })
        return self.content_hash


class FieldAccuracyReport(BaseModel):
    field_name: str
    coverage_pct: float
    precision: float
    recall: float
    f1: float
    accuracy: float
    support: int
    route_review_pct: float = 0.0


class CostBreakdown(BaseModel):
    jevos_calls: int = 0
    gliner_batches: int = 0
    aistudio_calls: int = 0
    aistudio_tokens: int = 0
    openrouter_calls: int = 0
    openrouter_tokens: int = 0
    jina_calls: int = 0
    tavily_calls: int = 0
    tinyfish_calls: int = 0
    paid_scraper_calls: int = 0
    estimated_cost_usd: float = 0.0


class ApiDiagnostic(BaseModel):
    name: str
    category: str  # source | scraper | search | specialist_model | llm | db | notify
    status: str = "unused"  # ok | partial | failed | skipped_no_key | unused
    calls: int = 0
    hits: int = 0
    failures: int = 0
    last_error: str | None = None
    note: str | None = None


class StartupOutcome(BaseModel):
    domain: str
    name: str
    is_new: bool = True
    ats_provider: str | None = None
    careers_type: str = "unfound"
    jobs_found: int = 0
    jobs_gained: int = 0
    jobs_updated: int = 0
    founders_found: int = 0
    founders_gained: int = 0
    why_no_jobs: str | None = None
    why_no_founders: str | None = None
    sources_used: list[str] = Field(default_factory=list)


class RunReport(BaseModel):
    workflow_name: str
    status: str = "running"
    startups_total: int = 0
    startups_gained: int = 0
    startups_skipped_fresh: int = 0
    jobs_total: int = 0
    jobs_gained: int = 0
    jobs_updated: int = 0
    jobs_skipped_unchanged: int = 0
    jobs_closed_detected: int = 0
    founders_total: int = 0
    founders_gained: int = 0
    news_total: int = 0
    news_gained: int = 0
    deals_total: int = 0
    deals_gained: int = 0
    events_total: int = 0
    events_gained: int = 0
    feed_etag_skips: int = 0
    source_hits: dict[str, int] = Field(default_factory=dict)
    source_failures: dict[str, int] = Field(default_factory=dict)
    scrape_methods: dict[str, int] = Field(default_factory=dict)
    ats_providers: dict[str, int] = Field(default_factory=dict)
    field_provenance: dict[str, dict[str, int]] = Field(default_factory=dict)
    coverage_pct: dict[str, float] = Field(default_factory=dict)
    accuracy_metrics: dict[str, FieldAccuracyReport] = Field(default_factory=dict)
    cost: CostBreakdown = Field(default_factory=CostBreakdown)
    api_diagnostics: dict[str, ApiDiagnostic] = Field(default_factory=dict)
    startup_outcomes: list[StartupOutcome] = Field(default_factory=list)
    review_queue_count: int = 0
    model_calls: dict[str, int] = Field(default_factory=dict)
    zip_bundle_path: str | None = None
    errors: list[str] = Field(default_factory=list)
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = None
    duration_seconds: float | None = None

    def record_api(
        self,
        name: str,
        category: str,
        *,
        ok: bool | None = None,
        skipped_no_key: bool = False,
        error: str | None = None,
        note: str | None = None,
    ) -> None:
        d = self.api_diagnostics.get(name) or ApiDiagnostic(name=name, category=category)
        if skipped_no_key:
            if d.calls == 0:
                d.status = "skipped_no_key"
            d.note = note or d.note or "API key / URL not set in environment"
        else:
            d.calls += 1
            if ok:
                d.hits += 1
                d.status = "ok" if d.failures == 0 else "partial"
            elif ok is False:
                d.failures += 1
                d.status = "failed" if d.hits == 0 else "partial"
                if error:
                    d.last_error = error[:240]
        if note:
            d.note = note
        self.api_diagnostics[name] = d

    def bump_hit(self, source: str) -> None:
        self.source_hits[source] = self.source_hits.get(source, 0) + 1

    def bump_fail(self, source: str) -> None:
        self.source_failures[source] = self.source_failures.get(source, 0) + 1

    def bump_provenance(self, field_name: str, provider: str) -> None:
        bucket = self.field_provenance.setdefault(field_name, {})
        bucket[provider] = bucket.get(provider, 0) + 1

"""Strict Pydantic v2 schemas for Sub-Agents 1, 2, 3 (v3.3 SEO/AEO + Unified Socials)."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field

CategoryType = Literal[
    "AI_ML",
    "DevTools_Data",
    "Cybersecurity",
    "Fintech",
    "Healthcare_Bio",
    "EnterpriseSaaS",
    "Robotics_Hardware",
    "Climate_Energy",
    "Ecommerce_Retail",
    "PropTech_Logistics",
    "HR_Workforce",
    "EdTech",
    "Crypto_Web3",
    "Consumer_Social",
    "Aerospace_Hardware",
    "Other",
]

AITierType = Literal["ai_native", "ai_enabled", "non_ai"]
PricingModelType = Literal[
    "free_open_source",
    "freemium",
    "subscription",
    "usage_based",
    "marketplace_fee",
    "enterprise_custom",
    "unknown",
]
RoleType = Literal["founder", "current_ceo", "founder_and_ceo", "executive"]
CareersType = Literal["ats", "custom_website", "none", "unknown"]


class StartupClassification(BaseModel):
    """Sub-Agent 1 strict JSON output."""

    primary_category: CategoryType
    sub_categories: list[str] = Field(default_factory=list, max_length=4)
    smart_tags: list[str] = Field(default_factory=list, max_length=8)
    use_cases: list[str] = Field(
        default_factory=list,
        max_length=5,
        description="3-5 concrete user problems/workflows solved (for SEO/AEO matching)",
    )
    ai_tier: AITierType
    business_model: str = Field(
        default="B2B_SaaS",
        description="B2B_SaaS | Usage_Based_API | Developer_Platform | Marketplace | Fintech | Hardware | Consumer | Biotech",
    )
    pricing_model: PricingModelType = "unknown"
    target_customer: str = Field(default="Businesses")
    description_enriched: str = Field(
        default="",
        description="Clear 2-4 sentence factual product overview in clean plain text",
    )
    what_sets_it_apart: str = Field(
        default="",
        description="1-2 concise factual sentences on differentiation grounded in evidence",
    )
    hq_location: str = ""
    country: str = Field(default="", description="ISO 2-letter code e.g. US, GB, DE")
    funding_stage: str = Field(
        default="",
        description="Exact stage e.g. Pre-Seed, Seed, Series A, Series B+, Bootstrapped, Acquired",
    )
    total_raised_usd: int | None = Field(
        default=None,
        description="Total known funding raised in USD as integer (e.g. 2500000), or null if unknown",
    )
    is_open_source: bool = Field(
        default=False,
        description="TRUE ONLY if the startup's core product is open-source (NOT merely having SDKs/cookbooks on GitHub)",
    )
    social_links: dict[str, str] = Field(
        default_factory=dict,
        description="Clean map of official company URLs e.g. {linkedin, x, github, youtube, discord, instagram, crunchbase}",
    )
    contact_emails: list[str] = Field(default_factory=list, max_length=5)


class ATSCareersDecision(BaseModel):
    """Sub-Agent 2 fallback output (reason placed first for schema-ordered chain-of-thought)."""

    reason: str = ""
    careers_type: CareersType = "unknown"
    ats_provider: str | None = None
    ats_board_slug: str | None = None
    ats_url: str | None = None
    confidence_score: int = Field(ge=0, le=100, default=0)
    careers_url: str = ""
    custom_careers_evidence: str = ""


class FounderRecord(BaseModel):
    """Single normalized founder or current CEO with full social/career context."""

    full_name: str = Field(min_length=2)
    role_type: RoleType = "founder"
    title: str = "Founder"
    is_current: bool = True
    headline: str = ""
    location: str = ""
    bio: str = ""
    avatar_url: str = ""
    social_links: dict[str, str] = Field(
        default_factory=dict,
        description="Unified map e.g. {linkedin, x, github, portfolio, email, substack, youtube}",
    )
    past_companies: list[str] = Field(default_factory=list, max_length=8)
    education: list[str] = Field(default_factory=list, max_length=5)
    is_repeat_founder: bool = False
    sources_used: list[str] = Field(default_factory=list, max_length=10)
    evidence_url: str = ""
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)


class FoundersOutput(BaseModel):
    """Sub-Agent 3 strict JSON output."""

    founders: list[FounderRecord] = Field(default_factory=list, max_length=15)
    notes: str = ""

"""Strict Pydantic v2 schemas for Sub-Agents 1, 2, 3 and deterministic Jobs."""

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
RoleType = Literal["founder", "current_ceo", "founder_and_ceo", "executive"]
CareersType = Literal["ats", "custom_website", "none"]


class StartupClassification(BaseModel):
    """Sub-Agent 1 strict JSON output."""

    primary_category: CategoryType
    sub_categories: list[str] = Field(default_factory=list, max_length=4)
    smart_tags: list[str] = Field(default_factory=list, max_length=8)
    ai_tier: AITierType
    business_model: str = Field(
        default="B2B_SaaS",
        description="Normalized model: B2B_SaaS | Usage_Based_API | Developer_Platform | Marketplace | Fintech | Hardware | Consumer | Biotech",
    )
    target_customer: str = Field(
        default="Businesses",
        description="Primary buyer or end-user segment",
    )
    what_sets_it_apart: str = Field(
        default="",
        description="1-2 concise factual sentences describing the startup's differentiation from fetched evidence",
    )
    hq_location: str = ""
    country: str = Field(default="", description="ISO 2-letter code or country name e.g. US, GB, DE")
    funding_stage: str = ""
    linkedin_url: str = ""
    twitter_url: str = ""
    social_links: list[str] = Field(default_factory=list, max_length=8)
    tech_stack_inferred: list[str] = Field(default_factory=list, max_length=12)


class ATSCareersDecision(BaseModel):
    """Sub-Agent 2 fallback output when deterministic ATS probe did not auto-verify."""

    ats_provider: str | None = Field(
        default=None,
        description="Normalized ATS name e.g. greenhouse, lever, ashby, rippling, workable, smartrecruiters, or None",
    )
    ats_board_slug: str | None = None
    ats_url: str | None = None
    confidence_score: int = Field(ge=0, le=100, default=0)
    careers_type: CareersType = "none"
    careers_url: str = ""
    custom_careers_evidence: str = Field(
        default="",
        description="If careers_type=='custom_website', summarize evidence of native jobs posted on the company's own website",
    )
    reason: str = ""


class FounderRecord(BaseModel):
    """Single normalized founder or current CEO."""

    full_name: str = Field(min_length=2)
    role_type: RoleType = "founder"
    title: str = "Founder"
    is_current: bool = True
    linkedin_url: str = ""
    twitter_url: str = ""
    bio: str = ""
    avatar_url: str = ""
    sources_used: list[str] = Field(default_factory=list)
    evidence_url: str = ""
    confidence: float = Field(ge=0.0, le=1.0, default=0.90)


class FoundersOutput(BaseModel):
    """Sub-Agent 3 strict JSON output."""

    founders: list[FounderRecord] = Field(default_factory=list)
    notes: str = ""

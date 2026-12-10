"""Deterministic unit & contract tests for guardrails, ATS ownership, normalizers, and SSRF bounds."""

from __future__ import annotations

import json
from types import SimpleNamespace

from src.ats_engine import _jobs_match_domain, extract_salary_from_text, infer_country_from_location
from src.config import RunTelemetry
from src.guardrails import (
    apply_founders_guardrails,
    apply_startup_guardrails,
    clean_avatar_url,
    format_seed_people_bullets,
    is_safe_public_url,
    safe_tool_json,
)
from src.models import ATSCareersDecision, FounderRecord, FoundersOutput, StartupClassification


def test_country_canada_vs_california_collision() -> None:
    assert infer_country_from_location("Toronto, CA") == "CA"
    assert infer_country_from_location("Montreal, QC, Canada") == "CA"
    assert infer_country_from_location("San Francisco, CA") == "US"
    assert infer_country_from_location("London, UK") == "GB"


def test_salary_eur_gbp_usd_parsing() -> None:
    lo, hi, cur, _ = extract_salary_from_text("Compensation: €85,000 - €110,000 per year")
    assert (lo, hi, cur) == (85000, 110000, "EUR")
    lo2, hi2, cur2, _ = extract_salary_from_text("£70k - £95k + equity")
    assert (lo2, hi2, cur2) == (70000, 95000, "GBP")
    lo3, hi3, cur3, _ = extract_salary_from_text("$160k - $210k")
    assert (lo3, hi3, cur3) == (160000, 210000, "USD")


def test_ssrf_url_blocking() -> None:
    assert is_safe_public_url("https://acme.com/careers") is True
    assert is_safe_public_url("http://127.0.0.1:8080/admin") is False
    assert is_safe_public_url("http://169.254.169.254/latest/meta-data/") is False
    assert is_safe_public_url("http://10.0.0.1/internal") is False
    assert is_safe_public_url("http://localhost:3000") is False
    assert is_safe_public_url("file:///etc/passwd") is False


def test_lossless_tool_json() -> None:
    raw = safe_tool_json({"markdown": "A" * 5000, "items": list(range(30))}, max_str=120, max_items=5)
    parsed = json.loads(raw)
    assert len(parsed["markdown"]) == 120
    assert len(parsed["items"]) == 5


def test_telemetry_whitespace_collapse() -> None:
    t = RunTelemetry()
    t.record_tool_error("ddgs", "Timeout   on \n\t query")
    t.record_tool_error("ddgs", "Timeout on query")
    assert len(t.tool_errors) == 1
    assert t.tool_errors[0] == "ddgs: Timeout on query"


def test_startup_guardrails_rejects_invented_email_funding_and_oss() -> None:
    cls = StartupClassification(
        primary_category="AI_ML",
        ai_tier="ai_native",
        total_raised_usd=5000000,
        is_open_source=True,
        contact_emails=["invented@acme.ai", "founders@acme.ai"],
        social_links={"x": "https://x.com/acme_ai", "linkedin": "https://linkedin.com/company/fake-example"},
    )
    out = apply_startup_guardrails(
        cls,
        evidence_blob="Acme AI builds workflow automation. Contact founders@acme.ai. https://x.com/acme_ai",
        seed={"domain": "acme.ai", "tags": ["AI"], "one_liner": "Workflow automation"},
        home_data={},
        gh_data={"github_stars": 0, "top_repos": []},
        allowed_emails=["founders@acme.ai"],
        merged_seed_socials={"x": "https://x.com/acme_ai"},
    )
    assert out.contact_emails == ["founders@acme.ai"]
    assert out.total_raised_usd is None
    assert out.is_open_source is False
    assert "linkedin" not in out.social_links


def test_founders_guardrails_rejects_hallucination_and_recovers_dropped_seed() -> None:
    seed_people = [
        {"full_name": "Alice Smith", "title": "Co-Founder & CEO", "source": "yc_data_page", "linkedin_url": "https://linkedin.com/in/alicesmith"},
        {"full_name": "Bob Jones", "title": "Co-Founder & CTO", "source": "yc_data_page"},
    ]
    bullets = format_seed_people_bullets(seed_people)
    assert "Alice Smith" in bullets and "Bob Jones" in bullets

    llm_out = FoundersOutput(
        founders=[
            FounderRecord(full_name="Alice Smith, PhD", role_type="founder_and_ceo", title="Co-Founder & CEO"),
            FounderRecord(full_name="Imaginary Person", role_type="founder", title="Founder"),
        ]
    )
    cleaned = apply_founders_guardrails(
        llm_out,
        seed_people=seed_people,
        evidence_blob=bullets,
        domain="acme.ai",
        model_info="test-model",
        clean_social_fn=lambda m, **_: m,
        extract_extras_fn=lambda _b, s: s,
    )
    names = [f.full_name for f in cleaned.founders]
    assert names == ["Alice Smith", "Bob Jones"]
    assert cleaned.founders[0].confidence >= 0.95


def test_ats_reason_first_and_domain_matching() -> None:
    fields = list(ATSCareersDecision.model_fields.keys())
    assert fields[0] == "reason"
    fake_job = SimpleNamespace(
        company="Trellis",
        title="Founding Engineer",
        description="Join Trellis (runtrellis.com) to automate workflows",
        url="https://jobs.ashbyhq.com/runtrellis/123",
        apply_url="https://jobs.ashbyhq.com/runtrellis/123/application",
    )
    assert _jobs_match_domain([fake_job], "runtrellis.com", "Trellis AI") is True
    collision_job = SimpleNamespace(
        company="Origin Materials",
        title="Construction Manager",
        description="Origin construction site operations",
        url="https://origin.bamboohr.com/careers/1",
        apply_url="",
    )
    assert _jobs_match_domain([collision_job], "origin.bio", "Origin") is False

    miso_job = SimpleNamespace(
        company="misolabs",
        title="Founding Researcher",
        description="At Miso Labs, our goal is to pass the voice Turing test.",
        url="https://jobs.ashbyhq.com/misolabs/39a55312",
        apply_url="",
    )
    assert _jobs_match_domain([miso_job], "misolabs.ai", "Miso Labs") is True

    dental_autumn = SimpleNamespace(
        company="Autumn",
        title="Founding Engineering Lead",
        description="At Autumn we automate revenue cycle management for dentists.",
        url="https://jobs.ashbyhq.com/autumn/2a0dc8a3",
        apply_url="",
    )
    assert _jobs_match_domain([dental_autumn], "autumn.ai", "Autumn") is False


def test_non_expiring_avatars_and_500k_yc_filter() -> None:
    li_av = "https://unavatar.io/linkedin/igormartinsa?fallback=false"
    yc_av = "https://bookface-images.s3.us-west-2.amazonaws.com/avatars/abc.jpg?X-Amz-Expires=3600"
    assert clean_avatar_url(li_av, {"x": "https://x.com/igorm", "github": "https://github.com/igorm"}, yc_avatar_url=yc_av) == li_av
    assert clean_avatar_url("", {"x": "https://x.com/igorm", "github": "https://github.com/igorm"}, yc_avatar_url=yc_av) == "https://unavatar.io/x/igorm"
    assert clean_avatar_url("", {"github": "https://github.com/Godlysk"}, yc_avatar_url=yc_av) == "https://github.com/Godlysk.png"
    assert clean_avatar_url("", {}, yc_avatar_url=yc_av) == yc_av
    assert clean_avatar_url("", {}, yc_avatar_url="") == ""
    assert clean_avatar_url("https://pbs.twimg.com/profile_images/1/pic.jpg", {}) == "https://pbs.twimg.com/profile_images/1/pic.jpg"

    cls = StartupClassification(primary_category="AI_ML", ai_tier="ai_native", total_raised_usd=500000)
    out = apply_startup_guardrails(
        cls,
        evidence_blob="YC standard deal $500,000 for 7% equity. Company builds humanoid robots.",
        seed={"domain": "os3robotics.com", "tags": ["Robotics"], "one_liner": "Humanoid robots"},
        home_data={},
        gh_data={},
        allowed_emails=[],
        merged_seed_socials={},
    )
    assert out.total_raised_usd is None

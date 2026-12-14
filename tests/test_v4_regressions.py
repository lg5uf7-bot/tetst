"""Regression test suite verifying every v4 baseline failure & Phase 1 audit defect is fixed in v5."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from extractors.deterministic import (
    classify_funding_tier,
    enrich_job_fields,
    extract_deterministic_native_jobs,
    extract_native_careers_window,
    find_role_salary,
    is_plausible_job_title,
    is_valid_careers_page,
    parse_funding_evidence,
    parse_salary,
    sanitize_avatar_url,
    verify_linkedin_from_search,
)
from sources.public_apis import verify_ats_ownership
from pipeline.run_v5_simulation import determine_pricing_model

V5_OUT = json.loads((Path(__file__).resolve().parent.parent / "data" / "v5_simulation_output_20.json").read_text())
V4_BASE = json.loads((Path(__file__).resolve().parent.parent / "data" / "v4_baseline.json").read_text())
BY_DOM = {s["domain"]: s for s in V5_OUT["startups"]}


def test_v4_ats_false_positives_rejected():
    for dom in ("askclara.com", "tryrender.ai", "oxus-ai.com", "humwork.ai", "autumn.ai"):
        assert BY_DOM[dom]["rejected_ats_false_positives"] >= 1
        assert BY_DOM[dom]["ats_provider"] in ("waas", None)


def test_dover_and_waas_coverage_20_of_20():
    assert all(s["open_jobs_count"] >= 1 for s in V5_OUT["startups"])
    assert BY_DOM["autostep.ai"]["ats_provider"] == "dover"
    assert BY_DOM["autostep.ai"]["open_jobs_count"] == 3


def test_salary_extraction_and_hourly_abstention():
    sun_jobs = [j for j in V5_OUT["jobs"] if j["startup_domain"] == "sunflowerclinic.com"]
    pmhnp = [j for j in sun_jobs if "PMHNP" in j["title"]][0]
    therapist = [j for j in sun_jobs if "Therapist" in j["title"]][0]
    assert pmhnp["salary_min"] is None  # $125/hr must abstain from annual salary
    assert (therapist["salary_min"], therapist["salary_max"]) == (60000, 90000)

    oxus_jobs = {j["title"]: j for j in V5_OUT["jobs"] if j["startup_domain"] == "oxus-ai.com"}
    assert (oxus_jobs["Founding Engineer"]["salary_min"], oxus_jobs["Founding Engineer"]["salary_max"]) == (150000, 250000)
    assert (oxus_jobs["Founding Auditor"]["salary_min"], oxus_jobs["Founding Auditor"]["salary_max"]) == (100000, 300000)

    front_jobs = [j for j in V5_OUT["jobs"] if j["startup_domain"] == "frontier.site"]
    assert all(j["salary_currency"] == "GBP" and j["salary_min"] == 90000 and j["salary_max"] == 250000 for j in front_jobs)


def test_pricing_regressions_and_moon_guard():
    assert BY_DOM["askclara.com"]["pricing_model"] == "subscription"
    assert BY_DOM["tryrender.ai"]["pricing_model"] == "subscription"
    assert BY_DOM["vectorlegal.com"]["pricing_model"] == "subscription"
    assert BY_DOM["gru.space"]["pricing_model"] != "subscription"  # "/moon" must never match "/mo"


def test_expiring_s3_avatars_eliminated():
    assert all(
        sanitize_avatar_url(f["avatar_url"]) == f["avatar_url"]
        for f in V5_OUT["founders"]
        if f["avatar_url"] is not None
    )
    assert not any(f["avatar_url"] and "X-Amz-Signature" in f["avatar_url"] for f in V5_OUT["founders"])


def test_founder_linkedin_anti_collision_and_departures():
    f_map = {(f["startup_domain"], f["full_name"]): f for f in V5_OUT["founders"]}
    assert f_map[("oxus-ai.com", "Janet Liu")]["verified_linkedin"] == "https://linkedin.com/in/liujanet8"
    assert f_map[("generalastro.com", "Shibo Zhou")]["is_current"] is False
    assert f_map[("generalastro.com", "Bram Schork")]["title"] == "Co-Founder & CEO"
    for active in [
        ("autumn.ai", "Shiv Kampani"),
        ("colony.tech", "Rad El Gharbi"),
        ("colony.tech", "Adam Walker"),
        ("lucebox.com", "Alessandro Puppo"),
        ("tryrender.ai", "Danny Chmaytelli"),
        ("vectorlegal.com", "Mitch Duncombe"),
    ]:
        assert f_map[active]["is_current"] is True


def test_funding_tier_honesty_and_savings_guard():
    assert BY_DOM["vectorlegal.com"]["total_raised_usd"] == 5190000
    assert BY_DOM["vectorlegal.com"]["funding_confidence"] == "verified_primary"
    assert BY_DOM["ploy.ai"]["funding_confidence"] == "verified_primary"
    assert BY_DOM["waddlelabs.ai"]["total_raised_usd"] == 19000000
    assert BY_DOM["waddlelabs.ai"]["funding_confidence"] == "verified_press"
    for agg in ("autostep.ai", "autumn.ai", "misolabs.ai", "tryrender.ai", "gru.space"):
        assert BY_DOM[agg]["funding_confidence"] == "aggregator_estimate"


def test_native_careers_window_no_truncation():
    sample = "# About\n" + ("intro text " * 200) + "\n## Open Positions\n### Product Manager\n### Marketing Manager"
    win = extract_native_careers_window(sample, max_chars=500)
    assert "Product Manager" in win and "Marketing Manager" in win
    assert classify_funding_tier("https://www.fastaijobs.com/companies/autostep") == 4
    assert sanitize_avatar_url("https://bookface.s3.amazonaws.com/img.png?X-Amz-Signature=abc") is None


def test_lexius_redirect_and_open_application_rejected():
    ok_redir, reason_redir = is_valid_careers_page(
        "https://lexius.ai/careers", "https://lexius.ai/", "https://lexius.ai", "## Skip-scan\nBanana trick at checkout. " * 10
    )
    assert ok_redir is False and reason_redir == "redirected_to_homepage"

    ok_open, reason_open = is_valid_careers_page(
        "https://arcprize.org/jobs",
        "https://arcprize.org/jobs",
        "https://arcprize.org",
        "# Jobs @ ARC Prize\n## Open Roles\n### Open Application\nWe don't have your ideal role listed yet. Submit an application. " + ("Details about mission and research. " * 4),
    )
    assert ok_open is False and reason_open == "open_application_only"


def test_product_features_and_cta_links_rejected_from_jobs():
    for fake in ("Intelligent LOS", "Kita Capture", "Apply", "View and apply on YC", "Engineering", "Sales", "Success"):
        assert is_plausible_job_title(fake, "Kita", has_role_anchor=True) is False
    for real in ("Chief of Staff", "Founding Engineer", "Founding GTM", "Senior Underwriting Consultant — Product Advisory"):
        assert is_plausible_job_title(real, "Kita", has_role_anchor=True) is True


def test_operon_deterministic_and_consistent_salary_enrichment():
    assert BY_DOM["operonsolutions.com"]["open_jobs_count"] == 4
    # Hourly and monthly rates must never leak as annual salary
    assert parse_salary("Compensation: $125/hr plus bonus")["salary_min"] is None
    assert parse_salary("Compensation: $120k–$180k base + equity")["salary_min"] == 120000
    enriched = enrich_job_fields({"title": "Founding Engineer", "description": "Base salary $140,000 - $210,000 USD"})
    assert (enriched["salary_min"], enriched["salary_max"], enriched["role_family"]) == (140000, 210000, "engineering")


def test_catchall_careers_homepage_clone_rejected():
    # Next.js catch-all route serving homepage product/Solutions copy at /careers without redirecting
    ok, reason = is_valid_careers_page(
        "https://foresight.tt/careers",
        "https://foresight.tt/careers",
        "https://foresight.tt",
        "# Consumer testing in minutes, not months | Foresight creates AI-powered simulations of your consumers. | ## Solutions | * Copy Testing: validate messaging | * Concept Testing: apply insights immediately. " * 2,
    )
    assert ok is False and reason == "no_careers_intent"


def test_homepage_marquee_ats_fp_rejected():
    # twentytwo.bio homepage customer marquee linking jobs.ashbyhq.com/LatchBio must be rejected
    fake_board = {"provider": "ashby", "slug": "LatchBio", "company_meta": {}, "jobs": [{"title": "Bioinformatics Engineer", "description": "At LatchBio"}], "raw_text": "LatchBio"}
    ok_fake, reason_fake = verify_ats_ownership("twentytwo.bio", "TwentyTwo", fake_board, discovered_from_own_site=True)
    assert ok_fake is False and "marquee" in reason_fake

    # Legitimate own-site ATS or rebrand (afer.ai -> wafer) must still pass
    real_board = {"provider": "ashby", "slug": "wafer", "company_meta": {}, "jobs": [{"title": "Founding Engineer", "description": "Afer / Wafer team"}], "raw_text": "afer"}
    ok_real, _ = verify_ats_ownership("afer.ai", "Afer", real_board, discovered_from_own_site=True)
    assert ok_real is True


def test_funding_tier_requires_own_domain_for_primary():
    assert classify_funding_tier("https://blog.southparkcommons.com/p/july-2026-update", domain="preseen.com") == 2
    assert classify_funding_tier("https://kindredventures.com/announcement/dedalus-labs/", domain="dedaluslabs.ai") == 2
    assert classify_funding_tier("https://www.halluminate.ai/blog/series-a", domain="halluminate.ai") == 1



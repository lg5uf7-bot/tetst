"""Seam tests for Founder merging, SpecialistModelClient routing, grounded bio synth, and RunReport."""
import asyncio

import httpx

from src.models_client.hf_spaces import SpecialistModelClient
from src.normalizers.founders import merge_founders
from src.pipeline import compute_field_coverage
from src.schemas import JobRecord, StartupRecord
from src.synthesizer.grounded_bio import synthesize_founder_bio_if_needed


def test_merge_founders_deduplicates_yigi_waas_and_sec():
    founders = merge_founders(
        domain="acme.ai",
        company_name="Acme",
        yigi_founders=[{"name": "Jane Doe", "role": "CEO", "twitter": "https://x.com/janedoe"}],
        waas_founders=[{"name": "Jane Doe", "bio": "Built distributed systems at Stripe and MIT grad.", "pastCompanies": "Stripe, Meta"}],
        sec_persons=[{"name": "Jane Doe", "relationships": ["Executive Officer"]}, {"name": "Bob Smith", "relationships": ["Executive Officer"]}],
    )
    assert len(founders) == 2
    jane = [f for f in founders if f.full_name == "Jane Doe"][0]
    assert jane.role_type == "ceo_business"
    assert jane.past_companies == ["Stripe", "Meta"]
    assert set(jane.sources_used) >= {"yc_yigi", "waas", "sec_edgar"}


def test_grounded_bio_synthesizer_uses_only_verified_facts_when_no_api_key():
    founders = merge_founders(
        domain="acme.ai",
        company_name="Acme",
        yigi_founders=[{"name": "Jane Doe", "role": "CTO"}],
        waas_founders=[{"name": "Jane Doe", "pastCompanies": "Google, Dropbox"}],
    )
    f = founders[0]
    assert f.bio_source == "empty"

    async def _run():
        async with httpx.AsyncClient() as c:
            return await synthesize_founder_bio_if_needed(c, f, "Acme", extra_evidence={"x_bio": "Building compilers"})

    out = asyncio.run(_run())
    assert "Google, Dropbox" in (out.bio or "")
    assert "Building compilers" in (out.bio or "")
    assert out.bio_source == "verified_assembled"


def test_specialist_model_client_skips_when_all_fields_already_resolved_in_code():
    j = JobRecord(
        global_id="greenhouse:acme:1",
        startup_domain="acme.ai",
        ats_type="greenhouse",
        ats_slug="acme",
        ats_id="1",
        url="https://boards.greenhouse.io/acme/jobs/1",
        title="Senior Software Engineer",
        apply_url="https://boards.greenhouse.io/acme/jobs/1",
        role_family="engineering",
        seniority="senior",
        workplace_type="remote",
        is_remote=True,
    )
    client_model = SpecialistModelClient(jevos_url="http://localhost:9999")

    async def _run():
        async with httpx.AsyncClient() as c:
            return await client_model.enrich_unresolved_job(c, j)

    res = asyncio.run(_run())
    assert res.classification_confidence == 1.0
    assert res.classification_route == "auto"


def test_compute_field_coverage_tracks_source_omitted_vs_extracted():
    s = StartupRecord(domain="acme.ai", name="Acme", website_url="https://acme.ai", description="Valid desc", ats_provider="ashby")
    j = JobRecord(
        global_id="ashby:acme:1",
        startup_domain="acme.ai",
        ats_type="ashby",
        ats_slug="acme",
        ats_id="1",
        url="https://jobs.ashbyhq.com/acme/1",
        title="Backend Engineer",
        apply_url="https://jobs.ashbyhq.com/acme/1",
        description_plain="Build APIs",
        location_raw="NYC",
        role_family="engineering",
        seniority="mid",
        workplace_type="onsite",
        salary_status="not_listed",
    )
    cov = compute_field_coverage([s], [j], [])
    assert cov["startup_description_pct"] == 100.0
    assert cov["job_salary_listed_pct"] == 0.0
    assert cov["job_salary_tagged_pct"] == 100.0

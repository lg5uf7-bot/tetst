"""Seam tests for 12-ATS detection, normalizers, and >=90% code-first rules."""
from src.normalizers.ats import (
    ATS_PATTERNS,
    code_infer_role_family,
    code_infer_seniority,
    code_infer_workplace,
    detect_ats_from_links,
    extract_salary_from_text,
    normalize_recruitee,
    normalize_teamtailor_rss,
    normalize_personio_xml,
    parse_markdown_careers,
)


def test_all_12_ats_platforms_detectable():
    samples = [
        (["https://jobs.ashbyhq.com/linear/123"], "", ("ashby", "linear")),
        (["https://boards.greenhouse.io/vercel/jobs/1"], "", ("greenhouse", "vercel")),
        (["https://jobs.lever.co/mistral/abc"], "", ("lever", "mistral")),
        (["https://careers.smartrecruiters.com/Visa/1"], "", ("smartrecruiters", "Visa")),
        (["https://apply.workable.com/hotjar/j/123"], "", ("workable", "hotjar")),
        (["https://coolco.recruitee.com/o/eng"], "", ("recruitee", "coolco")),
        (["https://teamco.teamtailor.com/jobs/1"], "", ("teamtailor", "teamco")),
        (["https://de-co.jobs.personio.de/job/1"], "", ("personio", "de-co")),
        (["https://bamco.bamboohr.com/careers/23"], "", ("bamboohr", "bamco")),
        (["https://ats.rippling.com/ripco/jobs/1"], "", ("rippling", "ripco")),
        (["https://breezyco.breezy.hr/p/abc"], "", ("breezy", "breezyco")),
        (["https://jobs.gem.com/gemco/am9i"], "", ("gem", "gemco")),
        (["https://app.dover.com/jobs/doverco"], "", ("dover", "doverco")),
    ]
    for links, html, expected in samples:
        assert detect_ats_from_links(links, html) == expected
    assert len(ATS_PATTERNS) == 16


def test_code_normalizer_avoids_gtm_false_positive_and_extracts_salary():
    rf, src = code_infer_role_family("Solutions Architect", None, None)
    assert rf == "gtm_sales"
    assert src == "code_title"

    rf2, src2 = code_infer_role_family("Member of Technical Staff", None, None)
    assert rf2 is None and src2 == "needs_model"

    rf3, _ = code_infer_role_family("Senior Backend Engineer", "Engineering", None)
    sen, _ = code_infer_seniority("Senior Backend Engineer")
    wp, _ = code_infer_workplace(None, None, "San Francisco, CA (Hybrid)", "")
    smin, smax, curr = extract_salary_from_text("Compensation: $180,000 - $220,000 base salary plus equity.")
    assert (rf3, sen, wp, smin, smax, curr) == ("engineering", "senior", "hybrid", 180000, 220000, "USD")


def test_teamtailor_personio_recruitee_and_markdown_parsers():
    rss = b"""<rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel><item>
      <guid>tt-1</guid><title>Platform Engineer</title>
      <link>https://co.teamtailor.com/jobs/1</link>
      <description><![CDATA[<p>Location: Stockholm, Sweden</p><p>Build infra.</p>]]></description>
    </item></channel></rss>"""
    tt_jobs = normalize_teamtailor_rss("co.com", "co", rss)
    assert len(tt_jobs) == 1
    assert tt_jobs[0].location_raw == "Stockholm, Sweden"
    assert tt_jobs[0].role_family == "engineering"

    pxml = b"""<workzag-jobs><position><id>99</id><name>ML Engineer</name><department>AI</department>
      <office>Berlin</office><employmentType>Full-time</employmentType>
      <jobDescriptionCombined><![CDATA[<p>Train models</p>]]></jobDescriptionCombined>
    </position></workzag-jobs>"""
    p_jobs = normalize_personio_xml("co.com", "co", pxml)
    assert p_jobs[0].role_family == "ai_ml"
    assert p_jobs[0].location_raw == "Berlin"

    r_jobs = normalize_recruitee("co.com", "co", {"offers": [
        {"id": "rc1", "title": "Product Designer", "department": "Design", "careers_url": "https://co.recruitee.com/o/pd", "remote": True, "location": "Remote"}
    ]})
    assert r_jobs[0].role_family == "product_design"
    assert r_jobs[0].is_remote is True

    md = "## Open Roles\n- [Senior Rust Engineer](https://co.com/jobs/rust)\n- [Account Executive](https://co.com/jobs/ae)"
    m_jobs = parse_markdown_careers(md, "co.com", "https://co.com/careers")
    assert len(m_jobs) == 2
    assert m_jobs[0].role_family == "engineering"

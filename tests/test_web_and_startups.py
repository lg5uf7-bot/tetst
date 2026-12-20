"""Seam tests for web cleaning, parked-domain protection, and startup normalizers."""
from src.fetchers.web import canonical_domain, parse_clean_html
from src.normalizers.startups import (
    merge_startup,
    normalize_producthunt_atom,
    normalize_website,
    normalize_yc_oss,
    parse_sec_form_d_xml,
)


def test_canonical_domain_strips_www_and_port():
    assert canonical_domain("https://www.Raycast.com:443/careers?ref=yc") == "raycast.com"
    assert canonical_domain("example.ai") == "example.ai"


def test_parked_domain_never_overwrites_yc_description():
    parked_html = "<html><title>Buy this domain</title><body>This domain is for sale on Dan.com</body></html>"
    parsed = parse_clean_html(parked_html, "https://deadstartup.io")
    assert parsed["is_parked"] is True

    yc = normalize_yc_oss({
        "name": "DeadStartup",
        "slug": "deadstartup",
        "website": "https://deadstartup.io",
        "one_liner": "Original YC description",
        "long_description": "Built developer tools in W21.",
        "status": "Active",
    })
    web_norm = normalize_website(parsed)
    merged = merge_startup(yc, web=web_norm)
    assert merged.liveness_status == "parked"
    assert merged.description == "Built developer tools in W21."
    assert merged.description_source == "yc_oss"


def test_parse_clean_html_strips_nav_and_extracts_json_ld():
    html = """
    <html><head>
      <title>Acme AI</title>
      <script type="application/ld+json">{"@type":"Organization","description":"Real JSON-LD summary"}</script>
    </head><body>
      <nav>Home Pricing Login Docs</nav>
      <main><p>We automate compliance audits for fintechs.</p><a href="https://jobs.ashbyhq.com/acme">Careers</a></main>
      <footer>Copyright 2026</footer>
    </body></html>
    """
    parsed = parse_clean_html(html, "https://acme.ai")
    assert parsed["is_parked"] is False
    assert "Home Pricing" not in parsed["clean_text"]
    assert "automate compliance audits" in parsed["clean_text"]
    assert parsed["json_ld"][0]["@type"] == "Organization"
    assert "https://jobs.ashbyhq.com/acme" in parsed["links"]


def test_parse_sec_form_d_and_producthunt_atom():
    sec_xml = b"""<edgarSubmission><primaryIssuer><cik>0001888123</cik><entityName>Acme Inc</entityName>
      <issuerAddress><stateOrCountryDescription>CALIFORNIA</stateOrCountryDescription></issuerAddress></primaryIssuer>
      <yearOfInc><value>2023</value></yearOfInc>
      <offeringData><offeringSalesAmounts><totalAmountSold>4500000</totalAmountSold></offeringSalesAmounts></offeringData>
      <relatedPersonsList><relatedPersonInfo><relatedPersonName><firstName>Jane</firstName><lastName>Doe</lastName></relatedPersonName>
      <relatedPersonRelationshipList><relationship>Executive Officer</relationship></relatedPersonRelationshipList></relatedPersonInfo></relatedPersonsList>
    </edgarSubmission>"""
    sec = parse_sec_form_d_xml(sec_xml)
    assert sec["sec_cik"] == "0001888123"
    assert sec["total_raised_usd"] == 4500000
    assert sec["related_persons"][0]["name"] == "Jane Doe"

    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Acme</title>
      <link href="https://www.producthunt.com/products/acme-ai"/><content>AI tool</content></entry></feed>"""
    entries = normalize_producthunt_atom(atom)
    assert entries[0]["producthunt_slug"] == "acme-ai"

"""Phase 2: External Service Ablation, Real Rate-Limit Burst Test, and 2026 Terms Check."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

EV = json.loads(Path("/home/user/startup-jobs-v5-exp/data/collected_evidence_20.json").read_text())

print("=== 1. PROVIDER USAGE BREAKDOWN ACROSS ALL 20 STARTUPS ===")
prov_counts = {}
for s in EV["startups"]:
    for p in s["pages"]:
        prov_counts[p["provider"]] = prov_counts.get(p["provider"], 0) + 1
print("Page extraction providers used in 20-startup run:", prov_counts)


def burst_test(name: str, make_req, count: int = 8, delay_s: float = 0.2):
    codes = []
    lats = []
    for i in range(count):
        t0 = time.time()
        try:
            with urllib.request.urlopen(make_req(i), timeout=15) as r:
                _ = r.read(256)
                codes.append(r.status)
        except urllib.error.HTTPError as e:
            codes.append(e.code)
        except Exception as e:
            codes.append(type(e).__name__)
        lats.append(round(time.time() - t0, 2))
        time.sleep(delay_s)
    print(f"BURST [{name:20s}] ({count} reqs @ {delay_s}s): codes={codes} avg_lat={round(sum(lats)/len(lats),2)}s")
    return {"service": name, "codes": codes, "avg_lat_s": round(sum(lats) / len(lats), 2)}


print("\n=== 2. LIVE RATE-LIMIT BURST TESTS (8 RAPID REQUESTS EACH) ===")
burst_results = []
burst_results.append(burst_test(
    "markdown.new",
    lambda i: urllib.request.Request(f"https://markdown.new/https://example.com?b={i}", headers={"User-Agent": "v5-audit/1.0"}),
))
burst_results.append(burst_test(
    "context.dev_scrape",
    lambda i: urllib.request.Request(
        "https://api.context.dev/v1/web/scrape",
        data=json.dumps({"url": f"https://example.com/?b={i}"}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "v5-audit/1.0"},
        method="POST",
    ),
))
burst_results.append(burst_test(
    "firecrawl_keyless",
    lambda i: urllib.request.Request(
        "https://api.firecrawl.dev/v2/scrape",
        data=json.dumps({"url": f"https://example.com/?b={i}", "formats": ["markdown"]}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "v5-audit/1.0"},
        method="POST",
    ),
))
burst_results.append(burst_test(
    "exa_mcp_search",
    lambda i: urllib.request.Request(
        "https://mcp.exa.ai/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "web_search_exa", "arguments": {"query": f"Y Combinator startup {i}", "numResults": 2}}}).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": "v5-audit/1.0"},
        method="POST",
    ),
))
burst_results.append(burst_test(
    "context.dev_search",
    lambda i: urllib.request.Request(
        "https://api.context.dev/v1/web/search",
        data=json.dumps({"query": f"Y Combinator startup {i}"}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "v5-audit/1.0"},
        method="POST",
    ),
))
burst_results.append(burst_test(
    "r.jina.ai",
    lambda i: urllib.request.Request(f"https://r.jina.ai/https://example.com?b={i}", headers={"User-Agent": "v5-audit/1.0"}),
))

# Also test whether Firecrawl is needed if we only have static_html + markdown.new + context.dev
print("\n=== 3. ABLATION: CAN static_html + markdown.new + context.dev HANDLE EVERY HARD SPA WITHOUT FIRECRAWL OR JINA? ===")
hard_urls = [
    ("dover_autostep", "https://jobs.dover.com/autostep", ["Founding Engineer", "Founding GTM"]),
    ("waas_clara", "https://www.workatastartup.com/companies/clara-2", ["Clara", "Founding"]),
    ("waddle_careers", "https://www.waddlelabs.ai/careers", ["Founding Research Engineer"]),
    ("sunflower_home", "https://sunflowerclinic.com", ["$89", "$267"]),
    ("oxus_careers", "https://www.oxus-ai.com/careers", ["Founding Engineer", "Founding Auditor"]),
    ("operon_careers", "https://operonsolutions.com/en/careers", ["Forward Deployed Engineer", "AI Engineer"]),
]
for label, url, facts in hard_urls:
    # Note: Dover & WaaS already have zero-auth direct JSON APIs in v5!
    req_md = urllib.request.Request(f"https://markdown.new/{url}", headers={"User-Agent": "v5-audit/1.0"})
    try:
        md_txt = urllib.request.urlopen(req_md, timeout=15).read().decode("utf-8", "ignore")
    except Exception:
        md_txt = ""
    md_hits = sum(1 for f in facts if f.lower() in md_txt.lower())
    ctx_txt = ""
    if md_hits < len(facts):
        req_ctx = urllib.request.Request(
            "https://api.context.dev/v1/web/scrape",
            data=json.dumps({"url": url}).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "v5-audit/1.0"},
            method="POST",
        )
        try:
            ctx_txt = (json.loads(urllib.request.urlopen(req_ctx, timeout=20).read().decode()).get("markdown") or {}).get("data") or ""
        except Exception:
            ctx_txt = ""
    ctx_hits = sum(1 for f in facts if f.lower() in ctx_txt.lower())
    print(f"  {label:16s}: markdown.new={md_hits}/{len(facts)} | context.dev={ctx_hits}/{len(facts)}")

Path("/home/user/startup-jobs-v5-exp/benchmarks/service_audit_results.json").write_text(json.dumps({"prov_counts": prov_counts, "burst_results": burst_results}, indent=2))

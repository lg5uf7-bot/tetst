"""Empirical Benchmark: Keyless URL-to-Markdown & Search APIs across v4 Audit Hard Targets."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from bs4 import BeautifulSoup

TARGETS = [
    {
        "domain": "gru.space",
        "url": "https://gru.space/careers",
        "expected_facts": ["Mechanical Engineer", "Materials Engineer", "Electronics Engineer"],
        "kind": "webflow_careers",
    },
    {
        "domain": "waddlelabs.ai",
        "url": "https://www.waddlelabs.ai/careers",
        "expected_facts": ["Founding Research Engineer"],
        "kind": "spa_careers",
    },
    {
        "domain": "autostep.ai",
        "url": "https://jobs.dover.com/autostep",
        "expected_facts": ["Founding Engineer", "Founding GTM", "Account Executive"],
        "kind": "dover_spa",
    },
    {
        "domain": "sunflowerclinic.com",
        "url": "https://sunflowerclinic.com",
        "expected_facts": ["$89", "$267", "$20"],
        "kind": "nextjs_pricing",
    },
    {
        "domain": "lucebox.com",
        "url": "https://www.lucebox.com/",
        "expected_facts": ["5,999", "Lucebox Zero"],
        "kind": "storefront_pricing",
    },
    {
        "domain": "os3robotics.com",
        "url": "https://os3robotics.com/",
        "expected_facts": ["HALE 1.0", "24/7", "Buy"],
        "kind": "robotics_site",
    },
    {
        "domain": "operonsolutions.com",
        "url": "https://operonsolutions.com/en/careers",
        "expected_facts": ["Engineer", "Operon"],
        "kind": "native_careers",
    },
    {
        "domain": "oxus-ai.com",
        "url": "https://www.oxus-ai.com/careers",
        "expected_facts": ["Engineer", "Oxus"],
        "kind": "native_careers",
    },
    {
        "domain": "catchbackcards.com",
        "url": "https://catchbackcards.com/careers",
        "expected_facts": ["Engineer", "CatchBack"],
        "kind": "native_careers",
    },
    {
        "domain": "colony.tech",
        "url": "https://colony.tech/recruitment",
        "expected_facts": ["Colony", "drone"],
        "kind": "native_careers",
    },
    {
        "domain": "frontier.site",
        "url": "https://frontier.site/careers/mts-eng/",
        "expected_facts": ["Member of Technical Staff", "Frontier"],
        "kind": "native_careers",
    },
    {
        "domain": "askclara.com",
        "url": "https://www.workatastartup.com/companies/clara-2",
        "expected_facts": ["Clara", "Engineer"],
        "kind": "waas_careers",
    },
]


def http_req(method: str, url: str, headers: dict | None = None, body: bytes | None = None, timeout: int = 25):
    t0 = time.time()
    req = urllib.request.Request(url, data=body, headers=headers or {"User-Agent": "Mozilla/5.0"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "ignore")
            return r.status, time.time() - t0, raw, None
    except urllib.error.HTTPError as e:
        return e.code, time.time() - t0, e.read().decode("utf-8", "ignore"), f"HTTP {e.code}"
    except Exception as e:
        return 0, time.time() - t0, "", repr(e)


def call_extractor(ext_name: str, url: str) -> dict:
    if ext_name == "static_bs4":
        code, lat, raw, err = http_req("GET", url, {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"})
        text = ""
        if raw:
            soup = BeautifulSoup(raw, "html.parser")
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            text = " ".join(soup.get_text(" ").split())
        return {"code": code, "lat": lat, "text": text, "err": err}

    if ext_name == "jina_reader":
        code, lat, raw, err = http_req("GET", f"https://r.jina.ai/{url}", {"User-Agent": "v5-bench/1.0"})
        return {"code": code, "lat": lat, "text": raw, "err": err}

    if ext_name == "markdown_new":
        code, lat, raw, err = http_req("GET", f"https://markdown.new/{url}", {"User-Agent": "v5-bench/1.0"})
        return {"code": code, "lat": lat, "text": raw, "err": err}

    if ext_name == "defuddle_md":
        code, lat, raw, err = http_req("GET", f"https://defuddle.md/{url}", {"User-Agent": "v5-bench/1.0"})
        return {"code": code, "lat": lat, "text": raw, "err": err}

    if ext_name == "context_dev":
        code, lat, raw, err = http_req(
            "POST",
            "https://api.context.dev/v1/web/scrape",
            {"Content-Type": "application/json", "User-Agent": "v5-bench/1.0"},
            json.dumps({"url": url}).encode(),
        )
        text = ""
        if raw and code == 200:
            try:
                j = json.loads(raw)
                text = (j.get("markdown") or {}).get("data") or ""
            except Exception:
                text = raw
        return {"code": code, "lat": lat, "text": text, "err": err}

    if ext_name == "firecrawl_keyless":
        code, lat, raw, err = http_req(
            "POST",
            "https://api.firecrawl.dev/v2/scrape",
            {"Content-Type": "application/json", "User-Agent": "v5-bench/1.0"},
            json.dumps({"url": url, "formats": ["markdown"], "waitFor": 2000}).encode(),
        )
        text = ""
        if raw and code == 200:
            try:
                text = (json.loads(raw).get("data") or {}).get("markdown") or ""
            except Exception:
                text = raw
        return {"code": code, "lat": lat, "text": text, "err": err}

    if ext_name == "tavily_keyless":
        code, lat, raw, err = http_req(
            "POST",
            "https://api.tavily.com/extract",
            {"Content-Type": "application/json", "X-Tavily-Access-Mode": "keyless", "User-Agent": "v5-bench/1.0"},
            json.dumps({"urls": [url]}).encode(),
        )
        text = ""
        if raw and code == 200:
            try:
                res = json.loads(raw).get("results") or []
                text = res[0].get("raw_content", "") if res else ""
            except Exception:
                text = raw
        return {"code": code, "lat": lat, "text": text, "err": err}

    if ext_name == "exa_mcp":
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "web_fetch_exa", "arguments": {"urls": [url]}},
        }
        code, lat, raw, err = http_req(
            "POST",
            "https://mcp.exa.ai/mcp",
            {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": "v5-bench/1.0"},
            json.dumps(payload).encode(),
        )
        text = raw
        return {"code": code, "lat": lat, "text": text, "err": err}

    raise ValueError(ext_name)


def run():
    extractors = [
        "static_bs4",
        "jina_reader",
        "markdown_new",
        "defuddle_md",
        "context_dev",
        "firecrawl_keyless",
        "tavily_keyless",
        "exa_mcp",
    ]
    rows = []
    summary = {e: {"ok": 0, "facts_hit": 0, "facts_total": 0, "lat_sum": 0.0, "chars_sum": 0} for e in extractors}

    for t in TARGETS:
        print(f"\n=== {t['domain']} ({t['kind']}) -> {t['url']} ===")
        for ext in extractors:
            res = call_extractor(ext, t["url"])
            txt_low = res["text"].lower()
            hits = [f for f in t["expected_facts"] if f.lower() in txt_low]
            ok = res["code"] == 200 and len(res["text"].strip()) >= 150
            summary[ext]["ok"] += int(ok)
            summary[ext]["facts_hit"] += len(hits)
            summary[ext]["facts_total"] += len(t["expected_facts"])
            summary[ext]["lat_sum"] += res["lat"]
            summary[ext]["chars_sum"] += len(res["text"])
            rows.append({
                "domain": t["domain"],
                "url": t["url"],
                "kind": t["kind"],
                "extractor": ext,
                "http_code": res["code"],
                "latency_s": round(res["lat"], 2),
                "chars": len(res["text"]),
                "facts_hit": len(hits),
                "facts_total": len(t["expected_facts"]),
                "matched_facts": hits,
                "err": res["err"],
            })
            print(f"  {ext:18} code={res['code']:3d} {res['lat']:5.2f}s chars={len(res['text']):6d} facts={len(hits)}/{len(t['expected_facts'])} {res['err'] or ''}")
            time.sleep(0.25)

    out_path = Path("/home/user/startup-jobs-v5-exp/benchmarks/extractor_results.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2))
    print("\n=== EXTRACTOR SUMMARY ===")
    for ext, s in summary.items():
        n = len(TARGETS)
        print(f"{ext:18}: ok={s['ok']}/{n} facts={s['facts_hit']}/{s['facts_total']} ({100*s['facts_hit']/max(1,s['facts_total']):.1f}%) avg_lat={s['lat_sum']/n:.2f}s avg_chars={s['chars_sum']//n}")


if __name__ == "__main__":
    run()

"""Empirical Benchmark: Keyless Search & Public Data APIs across v4 Audit Queries."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from bs4 import BeautifulSoup

QUERIES = [
    {
        "id": "Q1_vector_funding",
        "query": "Vector Legal Base10 seed funding",
        "expected_tokens": ["5.19", "base10"],
        "kind": "funding",
    },
    {
        "id": "Q2_catchback_funding",
        "query": "CatchBack Cards funding seed",
        "expected_tokens": ["7.8", "seed"],
        "kind": "funding",
    },
    {
        "id": "Q3_sunflower_funding",
        "query": "Sunflower Clinic sobriety funding raised",
        "expected_tokens": ["10m", "10 million", "sunflower"],
        "kind": "funding",
    },
    {
        "id": "Q4_voltair_funding",
        "query": "Voltair Labs drone funding raised",
        "expected_tokens": ["2.5", "voltair"],
        "kind": "funding",
    },
    {
        "id": "Q5_generalastro_funding",
        "query": "General Astronautics Planet Ventures funding",
        "expected_tokens": ["600", "general astronautics"],
        "kind": "funding",
    },
    {
        "id": "Q6_shibo_zhou_departure",
        "query": "Shibo Zhou Exa General Astronautics",
        "expected_tokens": ["exa", "shibo"],
        "kind": "founder_status",
    },
    {
        "id": "Q7_oxus_janet_liu",
        "query": "Janet Liu Oxus YC LinkedIn",
        "expected_tokens": ["oxus", "liujanet8", "janet"],
        "kind": "founder_identity",
    },
    {
        "id": "Q8_misolabs_roles",
        "query": "Miso Labs Cassidy Dalva Aoden Teo CEO President",
        "expected_tokens": ["aoden", "cassidy"],
        "kind": "founder_roles",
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


def search_provider(name: str, query: str) -> dict:
    if name == "tavily_keyless":
        code, lat, raw, err = http_req(
            "POST",
            "https://api.tavily.com/search",
            {"Content-Type": "application/json", "X-Tavily-Access-Mode": "keyless", "User-Agent": "v5-bench/1.0"},
            json.dumps({"query": query, "max_results": 5}).encode(),
        )
        urls, text = [], raw
        if code == 200 and raw:
            try:
                res = json.loads(raw).get("results") or []
                urls = [r.get("url", "") for r in res]
                text = "\n".join(f"{r.get('title','')} {r.get('url','')} {r.get('content','')}" for r in res)
            except Exception:
                pass
        return {"code": code, "lat": lat, "urls": urls, "text": text, "err": err}

    if name == "exa_mcp":
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "web_search_exa", "arguments": {"query": query, "numResults": 5}},
        }
        code, lat, raw, err = http_req(
            "POST",
            "https://mcp.exa.ai/mcp",
            {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": "v5-bench/1.0"},
            json.dumps(payload).encode(),
        )
        return {"code": code, "lat": lat, "urls": [], "text": raw, "err": err}

    if name == "context_dev":
        code, lat, raw, err = http_req(
            "POST",
            "https://api.context.dev/v1/web/search",
            {"Content-Type": "application/json", "User-Agent": "v5-bench/1.0"},
            json.dumps({"query": query}).encode(),
        )
        urls, text = [], raw
        if code == 200 and raw:
            try:
                res = json.loads(raw).get("results") or []
                urls = [r.get("url", "") for r in res]
                text = "\n".join(f"{r.get('title','')} {r.get('url','')} {r.get('description','')}" for r in res)
            except Exception:
                pass
        return {"code": code, "lat": lat, "urls": urls, "text": text, "err": err}

    if name == "firecrawl_keyless":
        code, lat, raw, err = http_req(
            "POST",
            "https://api.firecrawl.dev/v2/search",
            {"Content-Type": "application/json", "User-Agent": "v5-bench/1.0"},
            json.dumps({"query": query, "limit": 5}).encode(),
        )
        urls, text = [], raw
        if code == 200 and raw:
            try:
                data = json.loads(raw).get("data")
                items = data.get("web", []) if isinstance(data, dict) else (data or [])
                urls = [r.get("url", "") for r in items]
                text = "\n".join(f"{r.get('title','')} {r.get('url','')} {r.get('description','')}" for r in items)
            except Exception:
                pass
        return {"code": code, "lat": lat, "urls": urls, "text": text, "err": err}

    if name == "ddg_html":
        code, lat, raw, err = http_req(
            "GET",
            "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query),
            {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
        )
        urls, text = [], ""
        if raw:
            soup = BeautifulSoup(raw, "html.parser")
            snippets = [el.get_text(" ", strip=True) for el in soup.select(".result__a, .result__snippet")]
            text = "\n".join(snippets)
        return {"code": code, "lat": lat, "urls": urls, "text": text, "err": err}

    raise ValueError(name)


def run():
    providers = ["tavily_keyless", "exa_mcp", "context_dev", "firecrawl_keyless", "ddg_html"]
    summary = {p: {"ok": 0, "tok_hits": 0, "tok_total": 0, "lat_sum": 0.0, "nonempty": 0} for p in providers}
    rows = []

    for q in QUERIES:
        print(f"\n=== {q['id']}: {q['query']} ===")
        for p in providers:
            res = search_provider(p, q["query"])
            low = res["text"].lower()
            matched = [t for t in q["expected_tokens"] if t.lower() in low]
            ok = res["code"] == 200 and len(res["text"]) > 50
            summary[p]["ok"] += int(ok)
            summary[p]["nonempty"] += int(len(res["text"].strip()) > 30)
            summary[p]["tok_hits"] += len(matched)
            summary[p]["tok_total"] += len(q["expected_tokens"])
            summary[p]["lat_sum"] += res["lat"]
            rows.append({
                "query_id": q["id"],
                "provider": p,
                "code": res["code"],
                "lat": round(res["lat"], 2),
                "chars": len(res["text"]),
                "matched": matched,
                "expected_count": len(q["expected_tokens"]),
                "err": res["err"],
            })
            print(f"  {p:18} code={res['code']:3d} {res['lat']:5.2f}s chars={len(res['text']):5d} hits={len(matched)}/{len(q['expected_tokens'])} {matched} {res['err'] or ''}")
            time.sleep(0.35)

    out_path = Path("/home/user/startup-jobs-v5-exp/benchmarks/search_results.json")
    out_path.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2))
    print("\n=== SEARCH SUMMARY ===")
    for p, s in summary.items():
        n = len(QUERIES)
        print(f"{p:18}: ok={s['ok']}/{n} nonempty={s['nonempty']}/{n} token_recall={s['tok_hits']}/{s['tok_total']} ({100*s['tok_hits']/max(1,s['tok_total']):.1f}%) avg_lat={s['lat_sum']/n:.2f}s")


if __name__ == "__main__":
    run()

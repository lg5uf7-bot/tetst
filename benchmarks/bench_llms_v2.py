"""Phase 3: Expanded Small-Model & Free Hosted LLM Benchmark (Identical 20 Tasks + 8 Hard Regression Tasks)."""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, "/home/user/startup-jobs-v5-exp/benchmarks")
from bench_llms import (
    EVIDENCE_PATH,
    LLAMA_BIN,
    MODEL_DIR,
    build_benchmark_cases,
    call_openai_chat,
    extract_json,
    run_model_suite,
)

OUT_V2 = Path("/home/user/startup-jobs-v5-exp/benchmarks/llm_benchmark_v2_results.json")


def build_hard_regression_cases() -> list[dict]:
    ev = json.loads(EVIDENCE_PATH.read_text())
    by_dom = {s["domain"]: s for s in ev["startups"]}

    def founder_snip(dom: str, fname: str) -> str:
        s = by_dom[dom]
        for f in s["founders"]:
            if f["full_name"] == fname:
                return "\n".join(f"[{sn['url']}] {sn['title']} | {sn['snippet']}" for sn in f["search_snippets"])[:1400]
        return ""

    # Test strict categorical CURRENT/DEPARTED prompt (default CURRENT unless explicit departure)
    def dep_prompt(dom: str, fname: str, sname: str, base_title: str) -> str:
        return (
            f"Classify {fname}'s employment status at {sname} ({dom}).\n"
            f"DEFAULT IS \"CURRENT\". Only output \"DEPARTED\" if the evidence EXPLICITLY states {fname} left {sname} or now works full-time at a DIFFERENT current employer.\n"
            f"Mentioning past roles like 'Former SLAC', 'Ex-Notion', 'previously co-founded', or lacking a date does NOT mean departed — those are \"CURRENT\".\n"
            f"Do NOT copy company taglines into title; use baseline '{base_title}' unless a clearer job title (CEO/CTO/COO/President/Founder) is explicitly shown.\n"
            f"Return JSON: {{\"status\": \"CURRENT\"|\"DEPARTED\", \"title\": str, \"reason\": str}}.\n\nEVIDENCE:\n"
            + founder_snip(dom, fname)
        )

    return [
        {"id": "R1_shiv_active", "dom": "autumn.ai", "prompt": dep_prompt("autumn.ai", "Shiv Kampani", "Autumn", "Co-Founder & CTO"), "want_status": "CURRENT"},
        {"id": "R2_rad_active", "dom": "colony.tech", "prompt": dep_prompt("colony.tech", "Rad El Gharbi", "Colony", "Founder & CEO"), "want_status": "CURRENT"},
        {"id": "R3_adam_active", "dom": "colony.tech", "prompt": dep_prompt("colony.tech", "Adam Walker", "Colony", "Co-Founder & COO"), "want_status": "CURRENT"},
        {"id": "R4_shibo_departed", "dom": "generalastro.com", "prompt": dep_prompt("generalastro.com", "Shibo Zhou", "General Astronautics", "Co-Founder & CTO"), "want_status": "DEPARTED"},
        {"id": "R5_bram_title", "dom": "generalastro.com", "prompt": dep_prompt("generalastro.com", "Bram Schork", "General Astronautics", "Co-Founder & CEO"), "want_status": "CURRENT", "forbid_title": "superintelligent"},
        {"id": "R6_puppo_active", "dom": "lucebox.com", "prompt": dep_prompt("lucebox.com", "Alessandro Puppo", "Lucebox", "Co-Founder & CEO"), "want_status": "CURRENT"},
        {"id": "R7_danny_active", "dom": "tryrender.ai", "prompt": dep_prompt("tryrender.ai", "Danny Chmaytelli", "Render", "Founder & CEO"), "want_status": "CURRENT"},
        {"id": "R8_mitch_active", "dom": "vectorlegal.com", "prompt": dep_prompt("vectorlegal.com", "Mitch Duncombe", "Vector Legal", "Co-Founder & CEO"), "want_status": "CURRENT"},
    ]


def run_hard_cases(label: str, endpoint: str, model_id: str, hard_cases: list[dict]) -> dict:
    passed = 0
    rows = []
    for hc in hard_cases:
        resp = call_openai_chat(endpoint, model_id, hc["prompt"], max_tokens=160)
        parsed = extract_json(resp["content"]) if resp["ok"] else None
        ok = False
        note = "bad_json"
        if isinstance(parsed, dict):
            st = str(parsed.get("status") or "").upper()
            tt = str(parsed.get("title") or "").lower()
            ok = (st == hc["want_status"])
            if ok and hc.get("forbid_title") and hc["forbid_title"] in tt:
                ok = False
                note = f"title_polluted={parsed.get('title')}"
            else:
                note = f"status={st} title={parsed.get('title')}"
        passed += int(ok)
        rows.append({"id": hc["id"], "ok": ok, "note": note, "lat_s": round(resp["lat"], 2)})
        print(f"  [HARD] {hc['id']:18s} ok={str(ok):5s} ({note})")
    print(f"  HARD SUMMARY {label}: {passed}/{len(hard_cases)}")
    return {"passed": passed, "total": len(hard_cases), "rows": rows}


def probe_free_hosted(cases_subset: list[dict]):
    hosted = {}
    # 1. llm7.io with XiaomiMiMo/MiMo-V2.6-Pro (the only model without tier=pro)
    req = urllib.request.Request(
        "https://api.llm7.io/v1/chat/completions",
        data=json.dumps({"model": "XiaomiMiMo/MiMo-V2.6-Pro", "messages": [{"role": "user", "content": "Return JSON: {\"ok\": true}"}], "max_tokens": 20}).encode(),
        headers={"Authorization": "Bearer unused", "Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            hosted["llm7_probe"] = {"status": r.status, "body": r.read().decode("utf-8", "ignore")[:250]}
    except urllib.error.HTTPError as e:
        hosted["llm7_probe"] = {"status": e.code, "body": e.read().decode("utf-8", "ignore")[:250]}
    except Exception as e:
        hosted["llm7_probe"] = {"status": "ERR", "body": repr(e)}
    print("LLM7 probe:", hosted["llm7_probe"])

    # 2. Pollinations 'openai' model on first 6 cases (check reliability across burst)
    ok_cnt = 0
    statuses = []
    for c in cases_subset:
        resp = call_openai_chat("https://text.pollinations.ai/openai", "openai", c["prompt"], max_tokens=250)
        statuses.append(resp["err"] or "200")
        if resp["ok"]:
            ok_cnt += 1
        time.sleep(2.0)
    hosted["pollinations_openai_6"] = {"ok": ok_cnt, "total": len(cases_subset), "statuses": statuses}
    print("Pollinations 6-call probe:", hosted["pollinations_openai_6"])
    return hosted


def main():
    base_cases = build_benchmark_cases()
    hard_cases = build_hard_regression_cases()
    existing = json.loads(Path("/home/user/startup-jobs-v5-exp/benchmarks/llm_benchmark_results.json").read_text())

    out = {"baseline_20_existing": {k: v["summary"] for k, v in existing.items()}, "new_local": {}, "hard_regression": {}}

    local_models = [
        ("local_llama3.2_1b", "Llama-3.2-1B-Instruct-Q4_K_M.gguf"),
        ("local_smollm2_1.7b", "SmolLM2-1.7B-Instruct-Q4_K_M.gguf"),
        ("local_qwen2.5_1.5b_fixed_prompt", "qwen2.5-1.5b-q3_k_m.gguf"),
    ]

    port = 18095
    for label, fname in local_models:
        proc = subprocess.Popen(
            [LLAMA_BIN, "-m", str(MODEL_DIR / fname), "--host", "127.0.0.1", "--port", str(port), "-c", "2048", "-t", "2"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(50):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                        if r.status == 200:
                            break
                except Exception:
                    time.sleep(0.4)
            if label != "local_qwen2.5_1.5b_fixed_prompt":
                out["new_local"][label] = run_model_suite(label, f"http://127.0.0.1:{port}/v1/chat/completions", "local", base_cases, max_tokens=450)
            out["hard_regression"][label] = run_hard_cases(label, f"http://127.0.0.1:{port}/v1/chat/completions", "local", hard_cases)
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            port += 1

    out["hosted_probes"] = probe_free_hosted(base_cases[:6])
    OUT_V2.write_text(json.dumps(out, indent=2))
    print("\nSaved ->", OUT_V2)


if __name__ == "__main__":
    main()

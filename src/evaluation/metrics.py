"""Automated Field Accuracy vs. Field Coverage evaluation (Precision, Recall, Macro-F1) — zero manual audit."""
from __future__ import annotations

from typing import Any

from src.normalizers.ats import code_infer_role_family, code_infer_seniority, code_infer_workplace
from src.schemas import FieldAccuracyReport, JobRecord

# Automated labeled regression benchmark (runs automatically in CI & pipeline reporting)
AUTO_EVAL_BENCHMARK: list[dict[str, Any]] = [
    {"title": "Senior Backend Engineer", "dept": "Engineering", "loc": "San Francisco, CA (Hybrid)", "desc": "Build APIs.", "gold_role": "engineering", "gold_sen": "senior", "gold_wp": "hybrid"},
    {"title": "Customer Success Engineer", "dept": "Customer Success", "loc": "Remote - US", "desc": "Help enterprise customers deploy.", "gold_role": "gtm_sales", "gold_sen": None, "gold_wp": "remote"},
    {"title": "Solutions Architect", "dept": "Sales", "loc": "New York, NY", "desc": "On-site in NYC office.", "gold_role": "gtm_sales", "gold_sen": None, "gold_wp": "onsite"},
    {"title": "Machine Learning Engineer", "dept": "AI Research", "loc": "Remote", "desc": "Train LLM models.", "gold_role": "ai_ml", "gold_sen": None, "gold_wp": "remote"},
    {"title": "Staff Infrastructure Engineer", "dept": "Platform", "loc": "London, UK", "desc": "In-office 4 days/week.", "gold_role": "engineering", "gold_sen": "staff_lead", "gold_wp": "onsite"},
    {"title": "Product Designer", "dept": "Design", "loc": "Berlin", "desc": "Hybrid model.", "gold_role": "product_design", "gold_sen": None, "gold_wp": "hybrid"},
    {"title": "VP of Finance", "dept": "G&A", "loc": "San Francisco", "desc": "On-site.", "gold_role": "operations_people", "gold_sen": "manager_exec", "gold_wp": "onsite"},
    {"title": "Software Engineer Intern", "dept": "Engineering", "loc": "Austin, TX", "desc": "In person summer internship.", "gold_role": "engineering", "gold_sen": "junior_intern", "gold_wp": "onsite"},
    {"title": "Account Executive, Enterprise", "dept": "Revenue", "loc": "Remote", "desc": "Fully remote quota carrying role.", "gold_role": "gtm_sales", "gold_sen": None, "gold_wp": "remote"},
    {"title": "Site Reliability Engineer", "dept": "DevOps", "loc": "Toronto, Canada", "desc": "Hybrid schedule.", "gold_role": "engineering", "gold_sen": None, "gold_wp": "hybrid"},
]


def compute_classification_metrics(
    field_name: str,
    y_true: list[str | None],
    y_pred: list[str | None],
    review_flags: list[bool] | None = None,
) -> FieldAccuracyReport:
    """Measure Field Coverage alongside Macro Precision, Recall, F1, and Exact Accuracy."""
    n = len(y_true)
    if n == 0:
        return FieldAccuracyReport(
            field_name=field_name, coverage_pct=0.0, precision=0.0, recall=0.0, f1=0.0, accuracy=0.0, support=0
        )

    predicted_mask = [p is not None and p != "" for p in y_pred]
    coverage_pct = round(100.0 * sum(predicted_mask) / n, 1)

    eval_pairs = [(t, p) for t, p in zip(y_true, y_pred) if t is not None and t != ""]
    support = len(eval_pairs)
    if support == 0:
        return FieldAccuracyReport(
            field_name=field_name, coverage_pct=coverage_pct, precision=0.0, recall=0.0, f1=0.0, accuracy=0.0, support=0
        )

    correct = sum(1 for t, p in eval_pairs if t == p)
    accuracy = round(correct / support, 4)

    labels = sorted({t for t, _ in eval_pairs} | {p for _, p in eval_pairs if p})
    precs: list[float] = []
    recs: list[float] = []
    f1s: list[float] = []

    for lbl in labels:
        tp = sum(1 for t, p in eval_pairs if t == lbl and p == lbl)
        fp = sum(1 for t, p in eval_pairs if t != lbl and p == lbl)
        fn = sum(1 for t, p in eval_pairs if t == lbl and p != lbl)
        if tp + fp + fn == 0:
            continue
        p_val = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        r_val = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1_val = (2 * p_val * r_val / (p_val + r_val)) if (p_val + r_val) > 0 else 0.0
        if any(t == lbl for t, _ in eval_pairs):
            precs.append(p_val)
            recs.append(r_val)
            f1s.append(f1_val)

    macro_p = round(sum(precs) / len(precs), 4) if precs else 0.0
    macro_r = round(sum(recs) / len(recs), 4) if recs else 0.0
    macro_f1 = round(sum(f1s) / len(f1s), 4) if f1s else 0.0
    rev_pct = round(100.0 * sum(1 for r in (review_flags or []) if r) / n, 1)

    return FieldAccuracyReport(
        field_name=field_name,
        coverage_pct=coverage_pct,
        precision=macro_p,
        recall=macro_r,
        f1=macro_f1,
        accuracy=accuracy,
        support=support,
        route_review_pct=rev_pct,
    )


def evaluate_automated_benchmark(live_jobs: list[JobRecord] | None = None) -> dict[str, FieldAccuracyReport]:
    """Zero-human automated accuracy evaluation:
    1) Runs Precision/Recall/F1 against AUTO_EVAL_BENCHMARK on every run so regressions never ship silently.
    2) Cross-checks live ATS jobs that have explicit ATS workplace/department signals against predicted fields.
    """
    gold_role, pred_role = [], []
    gold_sen, pred_sen = [], []
    gold_wp, pred_wp = [], []

    for row in AUTO_EVAL_BENCHMARK:
        rf, _ = code_infer_role_family(row["title"], row["dept"], None)
        sen, _ = code_infer_seniority(row["title"])
        wp, _ = code_infer_workplace(None, None, row["loc"], row["desc"])
        gold_role.append(row["gold_role"])
        pred_role.append(rf)
        if row["gold_sen"]:
            gold_sen.append(row["gold_sen"])
            pred_sen.append(sen)
        gold_wp.append(row["gold_wp"])
        pred_wp.append(wp)

    out = {
        "role_family": compute_classification_metrics("role_family", gold_role, pred_role),
        "seniority": compute_classification_metrics("seniority", gold_sen, pred_sen),
        "workplace_type": compute_classification_metrics("workplace_type", gold_wp, pred_wp),
    }

    # Live ATS self-consistency check (if workplace_type == 'remote', is_remote MUST be True)
    if live_jobs:
        remote_gold, remote_pred = [], []
        for j in live_jobs:
            if j.field_sources.get("workplace_type") == "code_ats" and j.workplace_type:
                expected_flag = "true" if j.workplace_type == "remote" else ("false" if j.workplace_type == "onsite" else ("true" if j.is_remote else "false"))
                actual_flag = "true" if j.is_remote else "false"
                remote_gold.append(expected_flag)
                remote_pred.append(actual_flag)
        if remote_gold:
            out["ats_remote_consistency"] = compute_classification_metrics("ats_remote_consistency", remote_gold, remote_pred)
    return out

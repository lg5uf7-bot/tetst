from __future__ import annotations

import re

from ..models import ATSCareersDecision

_OPEN_ROLES_RE = re.compile(
    r"\b(open\s+roles|open\s+positions|current\s+openings|job\s+openings|we(?:'re|\s+are)\s+hiring|apply\s+now|full[- ]?time|software\s+engineer|product\s+engineer|founding\s+engineer|account\s+executive|product\s+designer|ml\s+engineer|ai\s+engineer)\b",
    re.I,
)
_NON_JOBS_SLUG_RE = re.compile(r"/(?:recruiterfaq|recruiters?|faq|privacy|terms|pricing|login|signup)(?:/|$)", re.I)


def apply_ats_guardrails(
    decision: ATSCareersDecision,
    fetched_careers_text: str = "",
) -> ATSCareersDecision:
    if decision.careers_type == "custom_website":
        c_url = (decision.careers_url or "").strip()
        if _NON_JOBS_SLUG_RE.search(c_url):
            decision.careers_type = "none"
            decision.careers_url = ""
            decision.custom_careers_evidence = ""
            decision.reason = "rejected_non_jobs_path"
            return decision
        combined = f"{decision.custom_careers_evidence or ''}\n{fetched_careers_text or ''}"
        if not _OPEN_ROLES_RE.search(combined):
            decision.careers_type = "none"
            decision.careers_url = ""
            decision.custom_careers_evidence = ""
            decision.reason = "rejected_no_open_roles_evidence"
    return decision

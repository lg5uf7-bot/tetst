from __future__ import annotations

import re
from typing import Any

from ..tools import clean_person_name, clean_plain_text, sha256_text

_VOLATILE_NUM_RE = re.compile(r"\b\d{1,4}(?:[:/-]\d{1,4})+\b|\b\d+\b")
_WS_RE = re.compile(r"\s+")


def compute_content_hash(
    one_liner: str = "",
    description: str = "",
    main_text: str = "",
    yc_founders: list[dict[str, Any]] | list[str] | None = None,
) -> str:
    desc_norm = _WS_RE.sub(" ", clean_plain_text(description or "")[:3500]).strip().lower()
    ol_norm = _WS_RE.sub(" ", clean_plain_text(one_liner or "")[:400]).strip().lower()
    txt_norm = _VOLATILE_NUM_RE.sub("#", clean_plain_text(main_text or "")[:2500]).lower()
    txt_norm = _WS_RE.sub(" ", txt_norm).strip()
    names: list[str] = []
    for item in yc_founders or []:
        raw = item.get("full_name") if isinstance(item, dict) else str(item)
        cn = clean_person_name(raw or "").lower()
        if cn:
            names.append(cn)
    names_norm = "|".join(sorted(set(names)))
    return sha256_text(f"v2|{ol_norm}|{desc_norm}|{txt_norm}|{names_norm}")

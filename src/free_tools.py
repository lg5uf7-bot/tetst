"""Backward-compatible re-export shim for modularized `src.tools` package."""

from __future__ import annotations

from .tools import (  # noqa: F401
    BAD_EMAIL_DOMAINS,
    BAD_EMAIL_PREFIXES,
    CREDENTIAL_SUFFIX_RE,
    EMAIL_RE,
    ROLE_WORDS_RE,
    TESTIMONIAL_PHRASES,
    YC_OSS_ALL_URL,
    FreeToolkit,
    FreeToolkitBase,
    GitHubMixin,
    SearchMixin,
    WebsiteMixin,
    WikipediaMixin,
    XProfileMixin,
    YCMixin,
    classify_social_url,
    clean_domain,
    clean_person_name,
    clean_plain_text,
    sha256_text,
)

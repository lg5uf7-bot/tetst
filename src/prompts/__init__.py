"""Separated engineering-grade system prompts and tool schemas for all specialist sub-agents."""

from .ats_careers import SYSTEM_PROMPT as ATS_SYSTEM_PROMPT
from .ats_careers import TOOLS_SCHEMA as ATS_TOOLS_SCHEMA
from .founders_ceo import SYSTEM_PROMPT as FOUNDERS_SYSTEM_PROMPT
from .founders_ceo import TOOLS_SCHEMA as FOUNDERS_TOOLS_SCHEMA
from .startup_classifier import SYSTEM_PROMPT as STARTUP_SYSTEM_PROMPT
from .startup_classifier import TOOLS_SCHEMA as STARTUP_TOOLS_SCHEMA

__all__ = [
    "ATS_SYSTEM_PROMPT",
    "ATS_TOOLS_SCHEMA",
    "FOUNDERS_SYSTEM_PROMPT",
    "FOUNDERS_TOOLS_SCHEMA",
    "STARTUP_SYSTEM_PROMPT",
    "STARTUP_TOOLS_SCHEMA",
]

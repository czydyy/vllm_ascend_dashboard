"""Standalone DeepSeek Harness (DSH) runtime and MCP tools for CI/Nightly failure analysis.

Completely decoupled from ``daily_pipeline`` (independent config, harness home,
environment variables, GitHub credentials, and read-only MCP tool server).
"""

from failure_analysis.dsh.analyzer import (
    DEFAULT_AI_CATEGORY_OPTIONS,
    AICategoryOption,
    CIStructuredAnalysis,
    build_ci_dsh_prompt,
    build_storage_payload,
    category_to_zh,
    parse_ci_dsh_output,
)
from failure_analysis.dsh.runtime import (
    CIAnalysisContext,
    CIHarnessError,
    CIHarnessOptions,
    run_ci_dsh_session,
)

__all__ = [
    "AICategoryOption",
    "CIAnalysisContext",
    "CIHarnessError",
    "CIHarnessOptions",
    "CIStructuredAnalysis",
    "DEFAULT_AI_CATEGORY_OPTIONS",
    "build_ci_dsh_prompt",
    "build_storage_payload",
    "category_to_zh",
    "parse_ci_dsh_output",
    "run_ci_dsh_session",
]

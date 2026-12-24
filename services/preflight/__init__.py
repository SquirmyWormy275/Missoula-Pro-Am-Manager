"""Preflight checks for scheduling and registration consistency.

DOMAIN_CONTRACT (2026-04-27): preflight is a safety gate, not a substitute
for service-layer validation. The codes listed in ``BLOCKING_CODES`` are
hard-blockers — generation services already refuse to place affected
competitors, so the dashboard surfaces them as red banners with a
click-path fix rather than as advisory warnings.
"""
from __future__ import annotations

from services.preflight.context import (
    BLOCKING_CODES,
    POST_GENERATION_BLOCKING_CODES,
    PRE_GENERATION_BLOCKING_CODES,
    PreflightContext,
    _signed_up_competitors_for_event,
    _signed_up_count_for_event,
    _signed_up_pro_count,
    get_blocking_issues,
    get_post_generation_blocking_issues,
    get_pre_generation_blocking_issues,
)
from services.preflight.report import build_preflight_report

__all__ = [
    'BLOCKING_CODES',
    'POST_GENERATION_BLOCKING_CODES',
    'PRE_GENERATION_BLOCKING_CODES',
    'PreflightContext',
    '_signed_up_competitors_for_event',
    '_signed_up_count_for_event',
    '_signed_up_pro_count',
    'build_preflight_report',
    'get_blocking_issues',
    'get_post_generation_blocking_issues',
    'get_pre_generation_blocking_issues',
]

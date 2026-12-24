"""Top-level preflight report assembly."""
from __future__ import annotations

from typing import Any

from models import Tournament
from services.preflight.context import (
    POST_GENERATION_BLOCKING_CODES,
    PRE_GENERATION_BLOCKING_CODES,
    build_preflight_context,
)
from services.preflight.gear_checks import (
    check_gear_sharing_integrity,
    check_gear_vs_partner_mismatch,
)
from services.preflight.partner_checks import (
    check_odd_partner_pools,
    check_partner_declarations,
    check_partnered_axe_state,
)
from services.preflight.roster_checks import (
    check_college_closed_event_limit,
    check_handicap_marks_unreviewed,
    check_pro_earnings_cache_mismatch,
)
from services.preflight.scheduling_checks import (
    check_built_flight_structure,
    check_competitor_rest_gaps,
    check_event_sequence,
    check_left_dummy_turnaround,
    check_saved_heat_layout,
    check_spillover_integration,
    check_unbuilt_stand_conflicts,
)

_PREFLIGHT_CHECKS = (
    check_handicap_marks_unreviewed,
    check_odd_partner_pools,
    check_partnered_axe_state,
    check_partner_declarations,
    check_college_closed_event_limit,
    check_saved_heat_layout,
    check_gear_sharing_integrity,
    check_gear_vs_partner_mismatch,
    check_pro_earnings_cache_mismatch,
    check_left_dummy_turnaround,
    check_competitor_rest_gaps,
    check_event_sequence,
    check_spillover_integration,
    check_unbuilt_stand_conflicts,
    check_built_flight_structure,
)


def build_preflight_report(
    tournament: Tournament,
    saturday_college_event_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Run all preflight checks for ``tournament`` and return the summary dict."""
    ctx = build_preflight_context(tournament, saturday_college_event_ids)
    issues: list[dict[str, Any]] = []
    for check in _PREFLIGHT_CHECKS:
        issues.extend(check(ctx))

    by_severity: dict[str, int] = {'high': 0, 'medium': 0, 'low': 0}
    for item in issues:
        severity = str(item.get('severity', 'low'))
        by_severity[severity] = by_severity.get(severity, 0) + 1

    pre_generation_blocking = [
        issue for issue in issues
        if issue.get('code') in PRE_GENERATION_BLOCKING_CODES
    ]
    post_generation_blocking = [
        issue for issue in issues
        if issue.get('code') in POST_GENERATION_BLOCKING_CODES
    ]
    blocking = pre_generation_blocking + post_generation_blocking
    return {
        'issue_count': len(issues),
        'issues': issues,
        'severity': by_severity,
        'has_autofixable': any(i.get('autofix') for i in issues),
        'blocking': blocking,
        'has_blockers': bool(blocking),
        'pre_generation_blocking': pre_generation_blocking,
        'post_generation_blocking': post_generation_blocking,
    }

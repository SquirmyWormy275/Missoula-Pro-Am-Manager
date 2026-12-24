"""Roster, handicap mark review, and pro earnings ledger preflight checks."""
from __future__ import annotations

from typing import Any

from config import MAX_CLOSED_EVENTS_PER_ATHLETE
from models import Event, EventResult
from services.mark_assignment import is_mark_assignment_eligible
from services.preflight.context import PreflightContext, _name_list


def check_handicap_marks_unreviewed(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Flag active handicap entrants that have no explicit mark review timestamp.

    Zero is a legitimate scratch mark, so a value alone cannot distinguish a
    deliberate decision from a late entry created after marks were set.
    """
    unreviewed_marks: list[dict[str, Any]] = []
    handicap_events = [
        event for event in ctx.all_events
        if is_mark_assignment_eligible(event)
    ]
    for event in handicap_events:
        results = EventResult.query.filter_by(event_id=event.id).filter(
            EventResult.status.in_(['pending', 'completed'])
        ).all()
        for result in results:
            if result.mark_assigned_at is None:
                unreviewed_marks.append({
                    'event_id': event.id,
                    'event_name': event.display_name,
                    'result_id': result.id,
                    'competitor_name': result.competitor_name,
                })
    if not unreviewed_marks:
        return []
    names = ', '.join(
        f"{row['competitor_name']} ({row['event_name']})"
        for row in unreviewed_marks[:5]
    )
    suffix = (
        f' (+{len(unreviewed_marks) - 5} more)'
        if len(unreviewed_marks) > 5 else ''
    )
    return [{
        'severity': 'high',
        'code': 'handicap_marks_unreviewed',
        'title': 'Handicap marks need review',
        'detail': (
            f'{len(unreviewed_marks)} active handicap entrant(s) have no '
            f'explicit mark review. This includes late entrants and legacy '
            f'rows, where 0.0 may mean either scratch or unassigned. Review '
            f'the marks page before scoring: {names}{suffix}.'
        ),
        'autofix': False,
        'unreviewed_marks': unreviewed_marks,
    }]


def check_college_closed_event_limit(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Flag active college athletes exceeding the closed-event cap."""
    over_limit = [
        (c, count) for c in ctx.active_college
        if (count := c.count_closed_events(ctx.college_events)) > MAX_CLOSED_EVENTS_PER_ATHLETE
    ]
    if not over_limit:
        return []
    people = ', '.join(f'{c.display_name} ({count})' for c, count in over_limit[:5])
    return [{
        'code': 'college_closed_event_limit',
        'severity': 'high',
        'title': 'College closed-event limit exceeded',
        'detail': (
            f'{len(over_limit)} athlete(s) exceed the limit of {MAX_CLOSED_EVENTS_PER_ATHLETE} '
            f'closed events. Review registration for {people}.'
        ),
        'competitor_ids': [c.id for c, _ in over_limit],
        'autofix': False,
    }]


def check_pro_earnings_cache_mismatch(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Verify ProCompetitor.total_earnings matches SUM(EventResult.payout_amount)."""
    payout_totals: dict[int, float] = {}
    payout_rows = (
        EventResult.query.join(Event)
        .filter(
            Event.tournament_id == ctx.tournament.id,
            Event.event_type == 'pro',
            EventResult.competitor_type == 'pro',
            EventResult.payout_amount > 0,
        )
        .all()
    )
    for result in payout_rows:
        payout_totals[result.competitor_id] = (
            payout_totals.get(result.competitor_id, 0.0)
            + float(result.payout_amount or 0.0)
        )

    payout_mismatches: list[dict[str, Any]] = []
    for competitor in ctx.active_pros:
        ledger_total = round(payout_totals.get(competitor.id, 0.0), 2)
        cached_total = round(float(competitor.total_earnings or 0.0), 2)
        if ledger_total != cached_total:
            payout_mismatches.append({
                'competitor_name': competitor.name,
                'ledger_total': ledger_total,
                'cached_total': cached_total,
            })
    if not payout_mismatches:
        return []
    names = _name_list([item['competitor_name'] for item in payout_mismatches])
    return [{
        'severity': 'high',
        'code': 'pro_earnings_cache_mismatch',
        'title': 'Pro earnings cache does not match payout ledger',
        'detail': (
            f'{len(payout_mismatches)} active pro competitor(s) have earnings totals '
            f'that differ from their event payout rows: {names}. Review the '
            'event results and recalculate affected events before settling payouts.'
        ),
        'autofix': False,
        'mismatches': payout_mismatches,
    }]

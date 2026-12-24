"""Shared constants, snapshot context, and enrollment helpers for preflight checks."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from models import Event, Flight, Heat, Tournament
from models.competitor import CollegeCompetitor, ProCompetitor

# Input defects must be repaired before heat generation mutates the schedule.
PRE_GENERATION_BLOCKING_CODES = frozenset({
    'college_closed_event_limit',
    'missing_partner_name',
    'unresolved_partner_name',
    'self_reference_partner',
    'non_reciprocal_partnership',
    'invalid_partner_gender',
    'gear_details_not_parsed',
    'gear_missing_details',
    'gear_unmapped_event_keys',
    'gear_unknown_partner_names',
    'gear_self_reference',
    'gear_partner_mismatch',
    'partnered_axe_pair_state_invalid',
    'partnered_axe_prelims_incomplete',
    'partnered_axe_finals_not_advanced',
})

# These invariants can only be evaluated against the generated show layout.
POST_GENERATION_BLOCKING_CODES = frozenset({
    'invalid_heat_layout',
    'invalid_event_sequence',
    'invalid_flight_position',
    'duplicate_flight_position',
    'duplicate_flight_number',
    'chokerman_run2_missing_heats',
    'chokerman_run2_not_in_flights',
    'chokerman_run2_partially_in_flights',
    'chokerman_run2_invalid_closer',
})

# Public aggregate retained for the Preflight page and existing callers that
# need to answer the broad question "is any scheduling blocker present?".
BLOCKING_CODES = (
    PRE_GENERATION_BLOCKING_CODES | POST_GENERATION_BLOCKING_CODES
)


def get_blocking_issues(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the subset of report['issues'] whose ``code`` is a hard blocker.

    Routes that trigger generation should call this and refuse to proceed
    while the list is non-empty, redirecting the operator to the preflight
    page with the blocking issues highlighted.
    """
    issues = report.get('issues') or []
    return [i for i in issues if i.get('code') in BLOCKING_CODES]


def get_pre_generation_blocking_issues(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Return current input blockers that must be fixed before generation."""
    issues = report.get('issues') or []
    return [
        issue for issue in issues
        if issue.get('code') in PRE_GENERATION_BLOCKING_CODES
    ]


def get_post_generation_blocking_issues(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Return blockers evaluated against generated schedule artifacts."""
    issues = report.get('issues') or []
    return [
        issue for issue in issues
        if issue.get('code') in POST_GENERATION_BLOCKING_CODES
    ]


def _signed_up_pro_count(event: Event) -> int:
    target_id = str(event.id)
    target_names = {event.name.lower(), event.display_name.lower()}
    count = 0
    for comp in ProCompetitor.query.filter_by(
        tournament_id=event.tournament_id, status='active',
    ).all():
        entered = [str(v or '').strip() for v in comp.get_events_entered()]
        for value in entered:
            if not value:
                continue
            if value == target_id or value.lower() in target_names:
                count += 1
                break
    return count


def _signed_up_competitors_for_event(event: Event) -> list[Any]:
    """Return active competitors of the right type+gender enrolled in event.

    Used by partnered-event preflight checks (odd-pool, unresolved-partner,
    non-reciprocal). Mirrors the same enrollment-resolution rules
    services.heat_generator._get_event_competitors uses so what preflight
    sees matches what heat-gen sees.
    """
    target_id = str(event.id)
    target_names = {event.name.lower(), event.display_name.lower()}
    if event.event_type == 'college':
        rows: list[Any] = CollegeCompetitor.query.filter_by(
            tournament_id=event.tournament_id, status='active',
        ).all()
    else:
        rows = ProCompetitor.query.filter_by(
            tournament_id=event.tournament_id, status='active',
        ).all()
    if event.gender:
        rows = [c for c in rows if c.gender == event.gender]
    enrolled: list[Any] = []
    for comp in rows:
        entered = [str(v or '').strip() for v in (comp.get_events_entered() or [])]
        for value in entered:
            if not value:
                continue
            if value == target_id or value.lower() in target_names:
                enrolled.append(comp)
                break
    return enrolled


def _signed_up_count_for_event(event: Event) -> int:
    """Type-agnostic enrollment count (pro OR college)."""
    return len(_signed_up_competitors_for_event(event))


def _name_list(names: list[str], limit: int = 5) -> str:
    shown = names[:limit]
    suffix = f' (+{len(names) - limit} more)' if len(names) > limit else ''
    return ', '.join(shown) + suffix


@dataclass
class PreflightContext:
    """Pre-loaded tournament snapshot shared across preflight check functions."""

    tournament: Tournament
    saturday_ids: set[int]
    all_events: list[Event]
    pro_events: list[Event]
    college_events: list[Event]
    active_pros: list[ProCompetitor]
    active_college: list[CollegeCompetitor]
    saved_heats: list[Heat]
    flights: list[Flight]
    flight_ids: list[int]
    flight_number_by_id: dict[int, int]
    flight_order_by_id: dict[int, int]
    ordered_heats: list[Heat]

    def describe_start(self, heat: Heat) -> str:
        run = f', run {heat.run_number}' if heat.event.requires_dual_runs else ''
        return (
            f'Flight {self.flight_number_by_id[heat.flight_id]}, '
            f'slot {heat.flight_position} · '
            f'{heat.event.display_name}{run}, heat {heat.heat_number}'
        )


def build_preflight_context(
    tournament: Tournament,
    saturday_college_event_ids: list[int] | None = None,
) -> PreflightContext:
    """Load the tournament's events, active rosters, heats, and flights once."""
    saturday_ids = {int(v) for v in (saturday_college_event_ids or [])}
    all_events = tournament.events.all()
    pro_events = [e for e in all_events if e.event_type == 'pro']
    college_events = [e for e in all_events if e.event_type == 'college']
    active_pros = ProCompetitor.query.filter_by(
        tournament_id=tournament.id, status='active',
    ).all()
    active_college = CollegeCompetitor.query.filter_by(
        tournament_id=tournament.id, status='active',
    ).all()
    saved_heats = (
        Heat.query.join(Event)
        .filter(Event.tournament_id == tournament.id)
        .order_by(Heat.event_id, Heat.run_number, Heat.heat_number)
        .all()
    )
    flights = (
        Flight.query
        .filter_by(tournament_id=tournament.id)
        .order_by(Flight.flight_number, Flight.id)
        .all()
    )
    flight_ids = [flight.id for flight in flights]
    flight_number_by_id = {flight.id: flight.flight_number for flight in flights}
    flight_order_by_id = {flight.id: order for order, flight in enumerate(flights)}
    ordered_heats = [heat for heat in saved_heats if heat.flight_id in flight_order_by_id]
    ordered_heats.sort(key=lambda heat: (
        flight_order_by_id[heat.flight_id],
        heat.flight_position is None,
        heat.flight_position if heat.flight_position is not None else 0,
        heat.id,
    ))
    return PreflightContext(
        tournament=tournament,
        saturday_ids=saturday_ids,
        all_events=all_events,
        pro_events=pro_events,
        college_events=college_events,
        active_pros=active_pros,
        active_college=active_college,
        saved_heats=saved_heats,
        flights=flights,
        flight_ids=flight_ids,
        flight_number_by_id=flight_number_by_id,
        flight_order_by_id=flight_order_by_id,
        ordered_heats=ordered_heats,
    )

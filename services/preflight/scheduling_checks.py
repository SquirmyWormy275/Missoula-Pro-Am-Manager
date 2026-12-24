"""Heat layout, flight order, spillover, and shared-stand preflight checks."""
from __future__ import annotations

from typing import Any

from config import DAY_SPLIT_EVENT_NAMES
from models import Event, Flight, Heat
from services import flight_builder, heat_integrity
from services.preflight.context import PreflightContext


def check_saved_heat_layout(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Validate persisted heats against stand capacity and gear-sharing rules."""
    layout = heat_integrity.saved_heat_problems(
        ctx.tournament,
        ctx.saved_heats,
        [(ctx.pro_events, ctx.active_pros), (ctx.college_events, ctx.active_college)],
    )
    if not layout:
        return []
    return [{
        'severity': 'high',
        'code': 'invalid_heat_layout',
        'title': 'Saved heats need stand or equipment corrections',
        'detail': ' '.join(p['detail'] for p in layout[:5]) + (
            f' Plus {len(layout) - 5} more.' if len(layout) > 5 else ''
        ),
        'autofix': False,
        'heats': layout,
    }]


def check_left_dummy_turnaround(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Advise when two left-handed Springboard heats share a flight or run back-to-back."""
    issues: list[dict[str, Any]] = []
    left_ids = {
        c.id for c in ctx.active_pros
        if getattr(c, 'is_left_handed_springboard', False)
    }
    last_dummy: tuple[int, Heat] | None = None
    for index, heat in enumerate(ctx.ordered_heats):
        if (
            heat.event.event_type != 'pro'
            or heat.event.stand_type != 'springboard'
            or not left_ids.intersection(heat.get_competitors())
        ):
            continue
        if last_dummy is not None:
            previous, earlier = last_dummy
            if heat.flight_id == earlier.flight_id or index == previous + 1:
                issues.append({
                    'severity': 'medium',
                    'code': 'left_dummy_turnaround',
                    'title': 'Check stand 4 between left-handed Springboard heats',
                    'detail': (
                        f'{ctx.describe_start(earlier)} and {ctx.describe_start(heat)} both need the '
                        'left-handed dummy. Confirm reset time with the field crew.'
                    ),
                    'heat_ids': [earlier.id, heat.id],
                    'autofix': False,
                })
        last_dummy = (index, heat)
    return issues


def check_competitor_rest_gaps(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Report back-to-back athlete starts and other short rest intervals."""
    people_by_key: dict[tuple[str, int], Any] = {}
    for college_comp in ctx.active_college:
        people_by_key[('college', college_comp.id)] = college_comp
    for pro_comp in ctx.active_pros:
        people_by_key[('pro', pro_comp.id)] = pro_comp
    consecutive: list[dict[str, Any]] = []
    short: list[dict[str, Any]] = []
    for assignment, first, second, minimum in flight_builder.competitor_intervals(ctx.ordered_heats):
        gap = second - first
        if gap >= minimum:
            continue
        before, after = ctx.ordered_heats[first], ctx.ordered_heats[second]
        person = people_by_key.get((assignment.competitor_type, assignment.competitor_id))
        rows = consecutive if gap == 1 else short
        rows.append({
            'competitor_type': assignment.competitor_type,
            'competitor_id': assignment.competitor_id,
            'name': person.display_name if person else f'#{assignment.competitor_id}',
            'heat_ids': [before.id, after.id],
            'first': ctx.describe_start(before),
            'second': ctx.describe_start(after),
            'gap': gap,
            'minimum': minimum,
        })

    issues: list[dict[str, Any]] = []
    for starts, code, severity, title in (
        (consecutive, 'consecutive_starts', 'medium', 'Review back-to-back athlete starts'),
        (short, 'short_rest', 'low', 'Review other short rest gaps'),
    ):
        if starts:
            issues.append({
                'severity': severity,
                'code': code,
                'title': title,
                'detail': (
                    f'{len(starts)} start(s) below the rest target. '
                    'Check actual recovery time with the crew before printing.'
                ),
                'starts': starts,
                'autofix': False,
            })
    return issues


def check_event_sequence(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Flag Saturday heats whose run/heat order regresses across flights."""
    sequence_issues = flight_builder.event_sequence_violations(ctx.ordered_heats)
    if not sequence_issues:
        return []
    first = sequence_issues[0]
    return [{
        'severity': 'high',
        'code': 'invalid_event_sequence',
        'title': 'Saturday heats are out of order',
        'detail': (
            f"{first['event']} run {first['run_number']}, heat {first['heat_number']} "
            f"follows run {first['previous_run_number']}, heat {first['previous_heat_number']}. "
            'Rebuild the flights in run and heat order.'
        ),
        'violations': sequence_issues,
        'autofix': False,
    }]


def _check_chokerman_closer(
    ctx: PreflightContext,
    chokerman_events: list[Event],
    current_flight_ids: set[int],
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    chokerman_participation_complete = bool(chokerman_events)
    chokerman_run2_heats: list[Heat] = []

    for event in chokerman_events:
        run2_heats = (
            event.heats
            .filter_by(run_number=2)
            .order_by(Heat.heat_number, Heat.id)
            .all()
        )
        chokerman_run2_heats.extend(run2_heats)
        if not run2_heats:
            chokerman_participation_complete = False
            issues.append({
                'severity': 'high',
                'code': 'chokerman_run2_missing_heats',
                'title': "Mandatory Chokerman's Race Run 2 heats are missing",
                'detail': (
                    f'{event.display_name} has no Run 2 heats. Open Events and '
                    'run "Generate All Heats" before building or publishing '
                    'the Saturday flights.'
                ),
                'autofix': False,
                'event_id': event.id,
                'expected_run_number': 2,
                'heat_ids': [],
            })
            continue

        assigned = [heat for heat in run2_heats if heat.flight_id in current_flight_ids]
        unassigned = [heat for heat in run2_heats if heat.flight_id not in current_flight_ids]
        if not unassigned:
            continue

        chokerman_participation_complete = False
        if not assigned:
            code = 'chokerman_run2_not_in_flights'
            title = "Mandatory Chokerman's Race Run 2 is not in Saturday flights"
            assignment_summary = 'None of the generated Run 2 heats are assigned'
        else:
            code = 'chokerman_run2_partially_in_flights'
            title = "Mandatory Chokerman's Race Run 2 is only partly assigned"
            assignment_summary = (
                f'{len(assigned)} of {len(run2_heats)} generated Run 2 heats '
                'are assigned'
            )
        issues.append({
            'severity': 'high',
            'code': code,
            'title': title,
            'detail': (
                f'{event.display_name}: {assignment_summary} to this '
                "tournament's Saturday flights. Build or Rebuild Flights if "
                'needed, then run "Integrate College Spillover" so every '
                'Chokerman Run 2 heat closes the show.'
            ),
            'autofix': bool(ctx.flights),
            'event_id': event.id,
            'heat_ids': [heat.id for heat in run2_heats],
            'assigned_heat_ids': [heat.id for heat in assigned],
            'unassigned_heat_ids': [heat.id for heat in unassigned],
        })

    if chokerman_participation_complete:
        issues.extend(_validate_chokerman_closing_suffix(ctx, chokerman_events, chokerman_run2_heats))
    return issues


def _validate_chokerman_closing_suffix(
    ctx: PreflightContext,
    chokerman_events: list[Event],
    chokerman_run2_heats: list[Heat],
) -> list[dict[str, Any]]:
    try:
        flight_builder.validate_chokerman_closer_invariant(
            ctx.tournament,
            flights=ctx.flights,
            projected_order=ctx.ordered_heats,
        )
        return []
    except flight_builder.FlightRebuildSafetyError as exc:
        if exc.reason == 'chokerman_closer_order':
            return [{
                'severity': 'high',
                'code': 'chokerman_run2_invalid_closer',
                'title': "Chokerman's Race Run 2 heats are out of order",
                'detail': (
                    'All mandatory Chokerman Run 2 heats form the final '
                    'flight suffix, but their heat-number order is reversed '
                    'or otherwise invalid. Reorder that closing block by '
                    'heat number, or run "Rebuild Flights". Current closing '
                    'heat ID order: '
                    + ', '.join(str(heat.id) for heat in chokerman_run2_heats)
                    + '.'
                ),
                'autofix': False,
                'event_ids': [event.id for event in chokerman_events],
                'heat_ids': [heat.id for heat in chokerman_run2_heats],
                'last_flight_id': ctx.flights[-1].id if ctx.flights else None,
                'wrong_flight_heat_ids': [],
                'trailing_heat_ids': [],
            }]
        first_closer_index = next(
            index for index, heat in enumerate(ctx.ordered_heats)
            if heat in chokerman_run2_heats
        )
        trailing_heat_ids = [
            heat.id for heat in ctx.ordered_heats[first_closer_index + 1:]
            if heat not in chokerman_run2_heats
        ]
        last_flight_id = ctx.flights[-1].id if ctx.flights else None
        wrong_flight_heat_ids = [
            heat.id for heat in chokerman_run2_heats
            if heat.flight_id != last_flight_id
        ]
        offending_ids = wrong_flight_heat_ids + trailing_heat_ids
        offending_summary = ', '.join(str(heat_id) for heat_id in offending_ids)
        return [{
            'severity': 'high',
            'code': 'chokerman_run2_invalid_closer',
            'title': "Chokerman's Race Run 2 does not close the show",
            'detail': (
                'All mandatory Chokerman Run 2 heats are assigned, but '
                'they do not form the final suffix of the last flight. '
                'Run "Rebuild Flights" or reorder the affected heats so '
                'nothing follows Chokerman Run 2. Affected schedule heat '
                f'ID(s): {offending_summary or "unknown"}.'
            ),
            'autofix': False,
            'event_ids': [event.id for event in chokerman_events],
            'heat_ids': [heat.id for heat in chokerman_run2_heats],
            'last_flight_id': last_flight_id,
            'wrong_flight_heat_ids': wrong_flight_heat_ids,
            'trailing_heat_ids': trailing_heat_ids,
        }]


def check_spillover_integration(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Verify Chokerman Run 2 closing invariant and non-Chokerman Saturday spillover."""
    effective_spillover_events = sorted(
        (
            event for event in ctx.college_events
            if event.id in ctx.saturday_ids or event.name in DAY_SPLIT_EVENT_NAMES
        ),
        key=lambda event: (event.name, event.gender or '', event.id),
    )
    chokerman_events = [
        event for event in effective_spillover_events
        if event.name == "Chokerman's Race"
    ]
    current_flight_ids = set(ctx.flight_ids)
    issues = _check_chokerman_closer(ctx, chokerman_events, current_flight_ids)

    if not ctx.flights:
        return issues

    for event in effective_spillover_events:
        if event.name == "Chokerman's Race":
            continue
        if event.name in DAY_SPLIT_EVENT_NAMES:
            spillover_heats = (
                Heat.query
                .filter_by(event_id=event.id, run_number=2)
                .order_by(Heat.heat_number, Heat.id)
                .all()
            )
        else:
            spillover_heats = (
                Heat.query
                .filter_by(event_id=event.id)
                .order_by(Heat.run_number, Heat.heat_number, Heat.id)
                .all()
            )
        if not spillover_heats:
            issues.append({
                'severity': 'medium',
                'code': 'spillover_missing_heats',
                'title': 'Spillover has no heats',
                'detail': f'{event.display_name}: no heats to integrate.',
                'autofix': False,
                'event_id': event.id,
                'expected_run_number': 2 if event.name in DAY_SPLIT_EVENT_NAMES else None,
            })
            continue
        unassigned = [heat for heat in spillover_heats if heat.flight_id not in current_flight_ids]
        if unassigned:
            issues.append({
                'severity': 'high',
                'code': 'spillover_not_in_flights',
                'title': 'Spillover not integrated into flights',
                'detail': (
                    f'{event.display_name}: {len(unassigned)} heat(s) are '
                    'not assigned to a Saturday flight.'
                ),
                'autofix': True,
                'event_id': event.id,
                'unassigned_heat_ids': [heat.id for heat in unassigned],
            })
    return issues


def check_unbuilt_stand_conflicts(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Before flights exist, warn when both sides of a conflicting stand pair have heats."""
    configured_stand_pairs = sorted({
        tuple(sorted((stand_type, conflict_type)))
        for stand_type, conflict_types in flight_builder._CONFLICTING_STANDS.items()
        for conflict_type in conflict_types
    })
    if ctx.flights or not configured_stand_pairs:
        return []

    event_ids_with_heats = {
        event_id
        for event_id, in (
            Heat.query
            .with_entities(Heat.event_id)
            .filter(Heat.event_id.in_([event.id for event in ctx.all_events]))
            .distinct()
            .all()
        )
    }
    events_by_stand_type: dict[str, list[Event]] = {}
    for event in ctx.all_events:
        if event.id not in event_ids_with_heats or not event.stand_type:
            continue
        events_by_stand_type.setdefault(event.stand_type, []).append(event)

    unbuilt_conflicts: list[dict[str, Any]] = []
    pair_summaries: list[str] = []
    for first_type, second_type in configured_stand_pairs:
        first_names = tuple(sorted(
            event.display_name for event in events_by_stand_type.get(first_type, ())
        ))
        second_names = tuple(sorted(
            event.display_name for event in events_by_stand_type.get(second_type, ())
        ))
        if not first_names or not second_names:
            continue
        unbuilt_conflicts.append({
            'stand_types': (first_type, second_type),
            'event_names': (first_names, second_names),
            'required_gap': flight_builder._STAND_CONFLICT_GAP,
        })
        pair_summaries.append(
            f'{", ".join(first_names)} ({first_type}) / '
            f'{", ".join(second_names)} ({second_type})'
        )

    if not unbuilt_conflicts:
        return []
    return [{
        'severity': 'medium',
        'code': 'stand_conflict_no_flights',
        'title': 'Shared physical stands need flight spacing',
        'detail': (
            'Generated heats share physical stands across these event '
            f'pairs: {"; ".join(pair_summaries)}. Run "Rebuild Flights" '
            'after heat generation to enforce the required '
            f'{flight_builder._STAND_CONFLICT_GAP}-heat gap for each pair.'
        ),
        'autofix': False,
        'pairs': unbuilt_conflicts,
    }]


def _join_ids_english(ids: list[str]) -> str:
    if len(ids) == 2:
        return f'{ids[0]} and {ids[1]}'
    return f'{", ".join(ids[:-1])}, and {ids[-1]}'


def _check_invalid_flight_positions(ctx: PreflightContext) -> list[dict[str, Any]]:
    invalid_position_heats = sorted(
        (
            heat for heat in ctx.ordered_heats
            if heat.flight_position is None or heat.flight_position <= 0
        ),
        key=lambda heat: (ctx.flight_order_by_id[heat.flight_id], heat.id),
    )
    if not invalid_position_heats:
        return []
    invalid_details: list[dict[str, Any]] = []
    invalid_summaries: list[str] = []
    for heat in invalid_position_heats:
        problem = 'missing' if heat.flight_position is None else 'non_positive'
        invalid_details.append({
            'flight_id': heat.flight_id,
            'flight_number': ctx.flight_number_by_id[heat.flight_id],
            'heat_id': heat.id,
            'event_id': heat.event_id,
            'event_name': heat.event.display_name,
            'heat_number': heat.heat_number,
            'run_number': heat.run_number,
            'flight_position': heat.flight_position,
            'problem': problem,
        })
        position_summary = (
            'missing flight_position'
            if heat.flight_position is None
            else f'non-positive flight_position {heat.flight_position}'
        )
        invalid_summaries.append(
            f'Flight {ctx.flight_number_by_id[heat.flight_id]} heat {heat.id} '
            f'({heat.event.display_name} Heat {heat.heat_number}, '
            f'Run {heat.run_number}): {position_summary}'
        )
    return [{
        'severity': 'high',
        'code': 'invalid_flight_position',
        'title': 'Built flight heats have invalid positions',
        'detail': (
            f'{"; ".join(invalid_summaries)}. Open Flights and assign '
            'each heat a positive unique position, or run "Rebuild '
            'Flights" before integrating spillover.'
        ),
        'autofix': False,
        'heats': invalid_details,
    }]


def _check_duplicate_flight_positions(
    ctx: PreflightContext,
    heats_by_flight_id: dict[int, list[Heat]],
) -> list[dict[str, Any]]:
    duplicate_position_details: list[dict[str, Any]] = []
    duplicate_position_summaries: list[str] = []
    for flight in ctx.flights:
        heats_by_position: dict[int, list[Heat]] = {}
        for heat in heats_by_flight_id[flight.id]:
            if heat.flight_position is None:
                continue
            heats_by_position.setdefault(heat.flight_position, []).append(heat)
        for position, position_heats in sorted(heats_by_position.items()):
            if len(position_heats) < 2:
                continue
            position_heats.sort(key=lambda heat: heat.id)
            heat_details = tuple({
                'heat_id': heat.id,
                'event_id': heat.event_id,
                'event_name': heat.event.display_name,
                'heat_number': heat.heat_number,
                'run_number': heat.run_number,
            } for heat in position_heats)
            duplicate_position_details.append({
                'flight_id': flight.id,
                'flight_number': flight.flight_number,
                'flight_position': position,
                'heats': heat_details,
            })
            heat_id_summary = _join_ids_english([str(heat.id) for heat in position_heats])
            duplicate_position_summaries.append(
                f'Flight {flight.flight_number} position {position}: '
                f'heats {heat_id_summary}'
            )
    if not duplicate_position_details:
        return []
    return [{
        'severity': 'high',
        'code': 'duplicate_flight_position',
        'title': 'Built flight heats share positions',
        'detail': (
            f'{"; ".join(duplicate_position_summaries)}. Open Flights '
            'and assign each heat a positive unique position, or run '
            '"Rebuild Flights" before integrating spillover.'
        ),
        'autofix': False,
        'duplicates': duplicate_position_details,
    }]


def _check_duplicate_flight_numbers(
    ctx: PreflightContext,
    heats_by_flight_id: dict[int, list[Heat]],
) -> list[dict[str, Any]]:
    flights_by_number: dict[int, list[Flight]] = {}
    for flight in ctx.flights:
        flights_by_number.setdefault(flight.flight_number, []).append(flight)
    duplicate_number_details: list[dict[str, Any]] = []
    duplicate_number_summaries: list[str] = []
    for flight_number, number_flights in sorted(flights_by_number.items()):
        if len(number_flights) < 2:
            continue
        number_flights.sort(key=lambda flight: flight.id)
        flight_details = []
        for flight in number_flights:
            heat_details = tuple({
                'heat_id': heat.id,
                'event_id': heat.event_id,
                'event_name': heat.event.display_name,
                'heat_number': heat.heat_number,
                'run_number': heat.run_number,
                'flight_position': heat.flight_position,
            } for heat in heats_by_flight_id[flight.id])
            flight_details.append({'flight_id': flight.id, 'heats': heat_details})
        duplicate_number_details.append({
            'flight_number': flight_number,
            'flights': tuple(flight_details),
        })
        flight_id_summary = _join_ids_english([str(flight.id) for flight in number_flights])
        heat_id_summary = ', '.join(
            f'flight {flight.id}: '
            f'{", ".join(f"heat {heat.id}" for heat in heats_by_flight_id[flight.id]) or "no heats"}'
            for flight in number_flights
        )
        duplicate_number_summaries.append(
            f'Flight number {flight_number} is used by flights '
            f'{flight_id_summary} ({heat_id_summary})'
        )
    if not duplicate_number_details:
        return []
    return [{
        'severity': 'high',
        'code': 'duplicate_flight_number',
        'title': 'Built flights share flight numbers',
        'detail': (
            f'{"; ".join(duplicate_number_summaries)}. Open Flights and '
            'assign every flight a unique number, or run "Rebuild '
            'Flights" before integrating spillover.'
        ),
        'autofix': False,
        'duplicates': duplicate_number_details,
    }]


def _check_built_stand_conflicts(ctx: PreflightContext) -> list[dict[str, Any]]:
    detected_conflicts = flight_builder.find_stand_conflicts(ctx.ordered_heats)
    if not detected_conflicts:
        return []
    heat_by_id = {heat.id: heat for heat in ctx.ordered_heats}
    conflict_details: list[dict[str, Any]] = []
    summaries: list[str] = []
    for conflict in detected_conflicts:
        first_id, second_id = conflict['heat_ids']
        first_heat = heat_by_id[first_id]
        second_heat = heat_by_id[second_id]
        first_flight_number = ctx.flight_number_by_id[first_heat.flight_id]
        second_flight_number = ctx.flight_number_by_id[second_heat.flight_id]
        conflict_details.append({
            'heat_ids': (first_id, second_id),
            'stand_types': conflict['stand_types'],
            'events': (first_heat.event.display_name, second_heat.event.display_name),
            'heat_numbers': (first_heat.heat_number, second_heat.heat_number),
            'run_numbers': (first_heat.run_number, second_heat.run_number),
            'flight_numbers': (first_flight_number, second_flight_number),
            'flight_positions': (first_heat.flight_position, second_heat.flight_position),
            'gap': conflict['gap'],
            'required_gap': flight_builder._STAND_CONFLICT_GAP,
        })
        summaries.append(
            f'{first_heat.event.display_name} Heat {first_heat.heat_number} '
            f'(Run {first_heat.run_number}, Flight {first_flight_number}, '
            f'position {first_heat.flight_position}) and '
            f'{second_heat.event.display_name} Heat {second_heat.heat_number} '
            f'(Run {second_heat.run_number}, Flight {second_flight_number}, '
            f'position {second_heat.flight_position}): current gap '
            f"{conflict['gap']}, required gap {flight_builder._STAND_CONFLICT_GAP}"
        )

    shown = '; '.join(summaries[:5])
    suffix = f' (+{len(summaries) - 5} more)' if len(summaries) > 5 else ''
    return [{
        'severity': 'medium',
        'code': 'stand_conflict_built_flights',
        'title': 'Built flights contain physical shared-stand conflicts',
        'detail': (
            f'{len(conflict_details)} shared-stand conflict(s) are too '
            'close in the Saturday show order. Rebuild flights or '
            f'reorder these heats to meet the required gap: {shown}{suffix}.'
        ),
        'autofix': False,
        'conflicts': conflict_details,
    }]


def check_built_flight_structure(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Inspect built Saturday flights for position/number integrity and stand conflicts."""
    if not ctx.flights:
        return []
    heats_by_flight_id: dict[int, list[Heat]] = {flight.id: [] for flight in ctx.flights}
    for heat in ctx.ordered_heats:
        heats_by_flight_id[heat.flight_id].append(heat)

    issues: list[dict[str, Any]] = []
    issues.extend(_check_invalid_flight_positions(ctx))
    issues.extend(_check_duplicate_flight_positions(ctx, heats_by_flight_id))
    issues.extend(_check_duplicate_flight_numbers(ctx, heats_by_flight_id))
    issues.extend(_check_built_stand_conflicts(ctx))
    return issues

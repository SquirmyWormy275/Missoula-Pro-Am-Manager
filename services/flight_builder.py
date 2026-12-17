"""
Flight builder service for pro competition scheduling.
Builds flights with event variety for crowd engagement.
Ensures competitors have maximum rest between their events using tiered spacing:
  Tier 1 (springboard):  min=6, target=8 heats between appearances
  Tier 2 (saw_hand):     min=5, target=7 heats between appearances
  Tier 3 (all others):   min=4, target=5 heats between appearances
"""
import json
import logging
import math
import threading
from collections import Counter, defaultdict
from contextlib import contextmanager
from functools import wraps
from typing import NamedTuple

from config import DAY_SPLIT_EVENT_NAMES
from database import db
from models import Event, Flight, Heat, HeatAssignment, Tournament

logger = logging.getLogger(__name__)


# Global fallback spacing (used for unknown stand types and college heats)
MIN_HEAT_SPACING = 4
TARGET_HEAT_SPACING = 5

PARTNERED_AXE_EVENT_NAME = 'Partnered Axe Throw'
PARTNERED_AXE_SHOW_TEAM_COUNT = 4

# Placement modes for non-Chokerman spillover events (locked plan-eng-review
# decision: Speed Climb Run 2 defaults to round-robin with spacing, but judges
# can toggle to 'cluster' mode to greedy-fill Saturday flights from flight 1
# forward). Chokerman's Race is unaffected — it is always the show closer.
PLACEMENT_MODE_ROUNDROBIN = 'roundrobin'
PLACEMENT_MODE_CLUSTER = 'cluster'
VALID_PLACEMENT_MODES = {PLACEMENT_MODE_ROUNDROBIN, PLACEMENT_MODE_CLUSTER}
DEFAULT_HEATS_PER_FLIGHT = 8

# Phase 5: track LH flight-contention warnings from the most recent
# build_pro_flights() call so the route handler can surface them to the
# operator via flash. Keyed by tournament.id → list of warning dicts.
_last_lh_flight_warnings: dict[int, list[dict]] = {}

# SQLite ignores SELECT FOR UPDATE. Keep every schedule writer serialized by
# tournament within this process while PostgreSQL uses a stable Tournament row
# as the first lock in every write transaction.
_sqlite_schedule_locks_guard = threading.Lock()
_sqlite_schedule_locks: dict[tuple[str, int], threading.RLock] = {}


@contextmanager
def sqlite_schedule_writer_guard(tournament_or_id):
    """Serialize one tournament's schedule writers when the backend is SQLite."""
    tournament_id = int(getattr(tournament_or_id, 'id', tournament_or_id))
    bind = db.session.get_bind()
    if bind.dialect.name != 'sqlite':
        yield
        return

    engine = getattr(bind, 'engine', bind)
    lock_key = (str(engine.url), tournament_id)
    with _sqlite_schedule_locks_guard:
        lock = _sqlite_schedule_locks.setdefault(lock_key, threading.RLock())
    with lock:
        yield


def serialize_sqlite_schedule_writer(func):
    """Hold SQLite's per-tournament writer guard for an entire entry point."""
    @wraps(func)
    def serialized(*args, **kwargs):
        tournament_or_id = args[0] if args else (
            kwargs.get('tournament')
            or kwargs.get('tournament_id')
            or kwargs.get('target_tournament_id')
        )
        if tournament_or_id is None:
            raise TypeError(
                f'{func.__name__} requires a tournament or tournament_id'
            )
        with sqlite_schedule_writer_guard(tournament_or_id):
            return func(*args, **kwargs)

    return serialized


def lock_tournament_schedule(tournament_or_id) -> Tournament:
    """Acquire the canonical PostgreSQL parent lock for a schedule write."""
    tournament_id = int(getattr(tournament_or_id, 'id', tournament_or_id))
    return (
        Tournament.query
        .filter_by(id=tournament_id)
        .order_by(Tournament.id)
        .populate_existing()
        .with_for_update()
        .one()
    )


def get_last_lh_flight_warnings(tournament_id: int) -> list[dict]:
    """Return LH-flight-contention warnings from the most recent build for
    the given tournament (empty list when there were none).

    Warning dicts contain:
        flight_number (int), lh_count (int)
    """
    return list(_last_lh_flight_warnings.get(int(tournament_id), []))

# How many independent greedy passes to run; best result is kept.
N_OPTIMIZATION_PASSES = 5

# Per-stand-type spacing tiers: (min_spacing, target_spacing).
# Springboard is the most physically demanding (long axe strokes, 3 boards per cut).
# Saw events are moderately demanding. Everything else uses the global minimum.
EVENT_SPACING_TIERS: dict[str, tuple[int, int]] = {
    'springboard':    (6, 8),
    'saw_hand':       (5, 7),
    'underhand':      (4, 5),
    'standing_block': (4, 5),
    'cookie_stack':   (4, 5),
    'obstacle_pole':  (4, 5),
    'hot_saw':        (4, 5),
    'speed_climb':    (4, 5),
    'stock_saw':      (4, 5),
}

_CONFLICTING_STANDS: dict[str, set[str]] = {
    # Cookie Stack and Standing Block share 5 physical stands. Original entry.
    'standing_block': {'cookie_stack'},
    'cookie_stack': {'standing_block'},
    # Stock Saw uses stands 1–2 in both divisions. Hot Saw and the first
    # hand-saw block both use stands 1–4. Leave room to change equipment.
    'stock_saw': {'saw_hand', 'hot_saw'},
    'saw_hand': {'stock_saw', 'hot_saw'},
    'hot_saw': {'stock_saw', 'saw_hand'},
    # Obstacle Pole uses Pole 1 + Pole 2; Speed Climb uses Pole 2 + Pole 4.
    # Shared Pole 2 means simultaneous use is impossible. Speed Climb is a
    # day-split run-2 spillover so the collision is rare on Saturday but
    # real when both events land in adjacent flight slots after spillover.
    'obstacle_pole': {'speed_climb'},
    'speed_climb': {'obstacle_pole'},
}
# Minimum gap between conflicting stand types (approximately one flight block)
_STAND_CONFLICT_GAP = 8

# Same-stand-type CROSS-event adjacency: events sharing a stand_type use the same
# physical stands (Men's Underhand + Women's Underhand both draw from the 5 underhand
# stands; Single Buck + Double Buck + Jack & Jill all draw from the 8 hand-saw stands).
# Truly back-to-back placement (gap=1) forces the crew to reset the same stands with
# no break for the crowd. Penalize gap=1 only — gap>=2 means one heat of a different
# stand type breaks up the sequence, which is acceptable.
# Penalty is deliberately smaller than the distribution cap penalty so even-distribution
# still dominates scheduling; adjacency is a secondary ordering concern.
_SAME_STAND_TYPE_MIN_GAP = 2
_SAME_STAND_TYPE_PENALTY = 200.0

# Per-event per-flight distribution: each event's heats are targeted to spread
# evenly across flights as ceil(N_e / target_flights) per flight. Penalty per
# heat over that cap must outweigh first-appearance (+1000) and springboard
# opener (+500) so crowd variety wins over local spacing optimization when a
# heat's competitors never appear in any other event.
EVENT_FLIGHT_CAP_PENALTY = 2000.0
# Scoring-pass penalty is smaller (per-excess-heat) because it's summed across
# the whole ordering rather than applied at a single candidate step.
EVENT_FLIGHT_CAP_SCORE_PENALTY = 500.0


class FlightRebuildSafetyError(RuntimeError):
    """Raised when a schedule mutation would violate a race-day invariant."""

    def __init__(self, message: str, *, reason: str = 'schedule_safety'):
        super().__init__(message)
        self.reason = reason


def _is_chokerman_run2_heat(heat: Heat) -> bool:
    """Return whether a heat is a flighted college Chokerman Run 2 closer."""
    return (
        heat.event is not None
        and heat.event.event_type == 'college'
        and heat.event.name == "Chokerman's Race"
        and heat.run_number == 2
    )


def validate_chokerman_closer_invariant(
    tournament: Tournament,
    *,
    flights: list[Flight] | None = None,
    projected_order: list[Heat] | None = None,
) -> dict:
    """Require every flighted Chokerman Run 2 heat to close the final flight.

    Routes may call this with only a tournament to validate persisted schedule
    state. Scheduling code can pass its locked flights and projected heat order
    so the exact same invariant validates an in-memory plan before it is flushed.
    """
    ordered_flights = list(flights) if flights is not None else (
        Flight.query
        .filter_by(tournament_id=tournament.id)
        .order_by(Flight.flight_number, Flight.id)
        .all()
    )
    ordered_flights.sort(key=lambda flight: (flight.flight_number, flight.id))

    if projected_order is None:
        flight_indexes = {
            flight.id: index for index, flight in enumerate(ordered_flights)
        }
        if flight_indexes:
            projected_order = (
                Heat.query
                .filter(Heat.flight_id.in_(list(flight_indexes)))
                .all()
            )
            projected_order.sort(
                key=lambda heat: (
                    flight_indexes[heat.flight_id],
                    heat.flight_position is None,
                    heat.flight_position if heat.flight_position is not None else 0,
                    heat.id,
                )
            )
        else:
            projected_order = []
    else:
        projected_order = list(projected_order)

    closers = [heat for heat in projected_order if _is_chokerman_run2_heat(heat)]
    if not closers:
        return {
            'valid': True,
            'last_flight_id': ordered_flights[-1].id if ordered_flights else None,
            'chokerman_run2_heat_ids': [],
        }

    last_flight_id = ordered_flights[-1].id if ordered_flights else None
    first_closer_index = next(
        index
        for index, heat in enumerate(projected_order)
        if _is_chokerman_run2_heat(heat)
    )
    closer_is_final_suffix = (
        last_flight_id is not None
        and all(heat.flight_id == last_flight_id for heat in closers)
        and all(
            _is_chokerman_run2_heat(heat)
            for heat in projected_order[first_closer_index:]
        )
    )
    if not closer_is_final_suffix:
        raise FlightRebuildSafetyError(
            "College Chokerman's Race Run 2 heats must form the final suffix "
            'of the last flight.',
            reason='chokerman_closer_suffix',
        )

    expected_closers = sorted(
        closers,
        key=lambda heat: (
            heat.event.gender or '',
            heat.event_id,
            heat.heat_number,
            heat.id,
        ),
    )
    if [heat.id for heat in closers] != [heat.id for heat in expected_closers]:
        raise FlightRebuildSafetyError(
            "College Chokerman's Race Run 2 heats must preserve heat-number "
            'order within the final suffix.',
            reason='chokerman_closer_order',
        )

    return {
        'valid': True,
        'last_flight_id': last_flight_id,
        'chokerman_run2_heat_ids': [heat.id for heat in closers],
    }


def _get_spacing(event: Event | None) -> tuple[int, int]:
    """Return (min_spacing, target_spacing) for this event's stand type."""
    st = getattr(event, 'stand_type', None) or ''
    return EVENT_SPACING_TIERS.get(st, (MIN_HEAT_SPACING, TARGET_HEAT_SPACING))


@serialize_sqlite_schedule_writer
def build_pro_flights(tournament: Tournament, num_flights: int = None, commit: bool = True) -> int:
    """
    Build flights for pro competition with event variety and competitor spacing.

    Flights mix heats from different events to keep crowd engaged while
    ensuring competitors have adequate rest between their events.

    Springboard heats naturally open each flight via a large scoring bonus.
    Hot Saw heats receive a bonus when placed as the flight closer.
    The greedy algorithm runs N_OPTIMIZATION_PASSES times and keeps the best result.

    Args:
        tournament: Tournament to build flights for
        num_flights: Total number of flights to create. When provided, heats are
                     distributed evenly across that many flights. When omitted,
                     defaults to distributing in blocks of 8 heats per flight.
        commit: When True (default), commit the transaction at the end. When False,
                flush only so the caller can chain additional work
                (e.g. integrate_college_spillover_into_flights) inside a single
                outer transaction. Mirrors ProAmRelay._save_relay_data(commit=False).

    Returns:
        Number of flights created
    """
    lock_tournament_schedule(tournament)

    # A completed heat's flight and position are the published show record.
    # Reject before clearing any relationship so every caller, including async
    # and one-click paths, preserves exactly the same schedule snapshot.
    existing_flights = (
        Flight.query
        .filter_by(tournament_id=tournament.id)
        .order_by(Flight.id)
        .with_for_update()
        .all()
    )
    active_flights = [flight for flight in existing_flights if flight.status != 'pending']
    if active_flights:
        blocked = ', '.join(
            f'{flight.flight_number} ({flight.status})'
            for flight in active_flights
        )
        raise FlightRebuildSafetyError(
            'Cannot rebuild flights after a flight starts; blocked flight(s): '
            f'{blocked}.'
        )

    existing_flight_ids = [flight.id for flight in existing_flights]
    if existing_flight_ids:
        completed_heat_count = Heat.query.filter(
            Heat.flight_id.in_(existing_flight_ids),
            Heat.status == 'completed',
        ).count()
        if completed_heat_count:
            raise FlightRebuildSafetyError(
                'Flights cannot be rebuilt after scoring begins because completed '
                'heat placements are historical records.'
            )
        active_heat_count = Heat.query.filter(
            Heat.flight_id.in_(existing_flight_ids),
            Heat.status == 'in_progress',
        ).count()
        if active_heat_count:
            raise FlightRebuildSafetyError(
                'Cannot rebuild flights while a heat is in progress because '
                'its published placement is active race-day state.'
            )

    # Clear existing flights (null out Heat.flight_id first to satisfy FK constraints)
    if existing_flight_ids:
        Heat.query.filter(Heat.flight_id.in_(existing_flight_ids)).update(
            {'flight_id': None, 'flight_position': None}, synchronize_session=False
        )
    Flight.query.filter_by(tournament_id=tournament.id).delete(synchronize_session='fetch')

    # Get all pro event heats
    pro_events = tournament.events.filter_by(event_type='pro').all()
    partnered_axe_event = next(
        (event for event in pro_events if event.name == PARTNERED_AXE_EVENT_NAME),
        None
    )
    partnered_axe_heats = _prepare_partnered_axe_show_heats(partnered_axe_event)

    # Exclude Friday Night Feature events from Saturday flight building.
    # FNF events (e.g. Pro 1-Board, 3-Board Jigger) run Friday evening as a separate
    # showcase and must NOT appear in Saturday pro flights.
    fnf_event_ids: set[int] = set()
    try:
        schedule_config = tournament.get_schedule_config() or {}
        fnf_event_ids = {
            int(eid) for eid in schedule_config.get('friday_pro_event_ids', [])
            if str(eid).strip()
        }
    except Exception:
        logger.warning('flight_builder: could not read friday_pro_event_ids', exc_info=True)

    # Collect all non-axe heats with their competitor information.
    # Batch-load all heats for non-axe events in a single query to avoid N+1.
    non_axe_events = [
        e for e in pro_events
        if not (partnered_axe_event and e.id == partnered_axe_event.id)
        and e.id not in fnf_event_ids
    ]
    non_axe_event_ids = [e.id for e in non_axe_events]
    event_by_id = {e.id: e for e in non_axe_events}

    batched_heats = (
        Heat.query
        .filter(
            Heat.event_id.in_(non_axe_event_ids),
            Heat.run_number == 1,
            Heat.status != 'completed',
        )
        .order_by(Heat.event_id, Heat.heat_number)
        .all()
    ) if non_axe_event_ids else []
    logger.debug('flight_builder: loaded %d non-axe heats for %d events',
                 len(batched_heats), len(non_axe_event_ids))

    # Batch-load left-handed-springboard flags for all springboard-heat
    # competitors so the optimizer can penalize >1 LH heat per flight
    # (domain rule: only one physical LH dummy on site, so one LH cutter
    # per flight time-slot).  Single .in_() query — no N+1.
    lh_comp_ids: set[int] = set()
    for heat in batched_heats:
        event = event_by_id.get(heat.event_id)
        if event and getattr(event, 'stand_type', None) == 'springboard':
            lh_comp_ids.update(heat.get_competitors())

    lh_flags: dict[int, bool] = {}
    if lh_comp_ids:
        from models.competitor import ProCompetitor
        lh_rows = (
            ProCompetitor.query
            .filter(
                ProCompetitor.id.in_(lh_comp_ids),
                ProCompetitor.is_left_handed_springboard.is_(True),
            )
            .with_entities(ProCompetitor.id)
            .all()
        )
        lh_flags = {row.id: True for row in lh_rows}

    all_heats = []
    for heat in batched_heats:
        event = event_by_id.get(heat.event_id)
        if event:
            comps = set(heat.get_competitors())
            # contains_lh is only meaningful for springboard heats — that is the
            # only event type that physically uses the LH dummy. A LH competitor
            # racing obstacle pole or cookie stack has no bearing on the dummy.
            is_springboard = getattr(event, 'stand_type', None) == 'springboard'
            contains_lh = is_springboard and any(lh_flags.get(cid, False) for cid in comps)
            all_heats.append({
                'heat': heat,
                'event': event,
                'competitors': comps,
                'contains_lh': contains_lh,
            })

    if not all_heats and not partnered_axe_heats:
        return 0

    # Plan exact boundaries once. Ceiling-based slices can create a final
    # empty flight (nine heats in four flights used to yield 3, 3, 3, 0).
    total_non_axe = len(all_heats)
    flight_sizes = _flight_sizes(total_non_axe, num_flights)
    if not flight_sizes and partnered_axe_heats:
        flight_sizes = [0]  # Finals are inserted after the normal heats.
    heats_per_flight = max(flight_sizes, default=DEFAULT_HEATS_PER_FLIGHT)

    # Pre-compute gear-sharing conflict pairs for adjacency penalty.
    gear_conflict_pairs: dict[int, set[int]] = {}
    try:
        from services.gear_sharing import build_gear_conflict_pairs
        gear_conflict_pairs = build_gear_conflict_pairs(tournament)
    except Exception:
        logger.warning('flight_builder: could not load gear conflict pairs', exc_info=True)

    # Build optimized heat order using multi-pass greedy algorithm.
    # Springboard opener and Hot Saw closer bonuses are baked into the scoring.
    ordered_heats = _optimize_heat_order(
        all_heats, heats_per_flight, N_OPTIMIZATION_PASSES,
        gear_conflict_pairs=gear_conflict_pairs, flight_sizes=flight_sizes,
    )
    # College Speed Climb Run 2 arrives after the pro plan. If that plan
    # leaves no gap for Pole 2, try a second plan with the pole clear at
    # the end. Do not trade it for new conflicts elsewhere in the show.
    if not _has_climb_slot(ordered_heats) and Heat.query.join(Event).filter(
        Event.tournament_id == tournament.id, Event.event_type == 'college',
        Event.name == 'Speed Climb', Heat.run_number == 2, Heat.status == 'pending',
    ).first() is not None:
        alternative = _optimize_heat_order(
            all_heats, heats_per_flight, N_OPTIMIZATION_PASSES,
            gear_conflict_pairs=gear_conflict_pairs, flight_sizes=flight_sizes,
            reserve_climb=True,
        )
        if _has_climb_slot(alternative) and not find_stand_conflicts([hd['heat'] for hd in alternative]):
            ordered_heats = alternative
    total_heats = len(ordered_heats)

    # Create flights and assign non-axe heats
    flights_created = 0
    heat_index = 0
    created_flights: list[Flight] = []
    lh_count_per_flight: dict[int, int] = {}  # flight_number -> LH heat count

    for flight_num, flight_size in enumerate(flight_sizes, start=1):
        flight = Flight(
            tournament_id=tournament.id,
            flight_number=flight_num
        )
        db.session.add(flight)
        db.session.flush()
        created_flights.append(flight)

        heats_in_flight = 0
        while heats_in_flight < flight_size and heat_index < total_heats:
            heat_data = ordered_heats[heat_index]
            heat_data['heat'].flight_id = flight.id
            heat_data['heat'].flight_position = heats_in_flight + 1
            if heat_data.get('contains_lh'):
                lh_count_per_flight[flight_num] = lh_count_per_flight.get(flight_num, 0) + 1
            heat_index += 1
            heats_in_flight += 1

        flights_created += 1

    # Post-slice sanity check: if any flight ended up with >1 LH-containing heat,
    # the scoring penalty was dominated by spacing constraints. Log a warning so
    # the admin knows the LH dummy will be over-subscribed in those flights,
    # AND record the warning in _last_lh_flight_warnings so the route handler
    # can surface it to the operator via flash message (Phase 5).
    lh_warnings_for_tournament: list[dict] = []
    for fnum, count in lh_count_per_flight.items():
        if count > 1:
            logger.warning(
                'LH DUMMY CONTENTION: flight %d has %d LH-containing heats. '
                'Only one physical LH springboard dummy exists. '
                'Manual review recommended.',
                fnum, count,
            )
            lh_warnings_for_tournament.append({
                'flight_number': fnum,
                'lh_count': count,
            })
    if lh_warnings_for_tournament:
        _last_lh_flight_warnings[tournament.id] = lh_warnings_for_tournament
    else:
        _last_lh_flight_warnings.pop(tournament.id, None)

    # Insert partnered axe heats with deterministic flight placement.
    _insert_partnered_axe_heats(created_flights, partnered_axe_heats)

    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return flights_created


def _prepare_partnered_axe_show_heats(event: Event | None) -> list[Heat]:
    """
    Return partnered axe heats to place into the show.

    If prelim standings are available, rebuild partnered axe to the top
    PARTNERED_AXE_SHOW_TEAM_COUNT pairs.
    """
    if not event:
        return []

    qualifier_pairs = _get_partnered_axe_qualifier_pairs(event, PARTNERED_AXE_SHOW_TEAM_COUNT)
    if not qualifier_pairs:
        return event.heats.filter_by(run_number=1).order_by(Heat.heat_number).all()

    # Partnered Axe owns its prelim/finals state machine, so its prelim
    # EventResult rows are not enough to distinguish a safe first show build
    # from a final already underway. Once a final score exists, reseeding from
    # prelim standings would discard the live final card and its score state.
    state = _partnered_axe_state(event)
    finalists = state.get('finalists') if isinstance(state, dict) else []
    if (
        (isinstance(state, dict) and state.get('stage') == 'completed')
        or any(pair.get('final_score') is not None for pair in finalists if isinstance(pair, dict))
    ):
        return event.heats.filter_by(run_number=1).order_by(Heat.heat_number).all()

    heat_ids = [h.id for h in Heat.query.filter_by(event_id=event.id).with_entities(Heat.id).all()]
    if heat_ids:
        HeatAssignment.query.filter(HeatAssignment.heat_id.in_(heat_ids)).delete(synchronize_session=False)
    Heat.query.filter_by(event_id=event.id).delete(synchronize_session=False)

    created = []
    for idx, pair in enumerate(qualifier_pairs, start=1):
        comp1 = pair.get('competitor1', {}) or {}
        comp2 = pair.get('competitor2', {}) or {}
        comp_ids = []
        if isinstance(comp1.get('id'), int):
            comp_ids.append(comp1['id'])
        if isinstance(comp2.get('id'), int):
            comp_ids.append(comp2['id'])

        heat = Heat(
            event_id=event.id,
            heat_number=idx,
            run_number=1
        )
        # One roster write per heat, stands included.  Both partners of a
        # qualifier pair share stand 1, which is what the two-line version of
        # this said and what this says.
        heat.set_roster('pro', comp_ids, {cid: 1 for cid in comp_ids})
        db.session.add(heat)
        created.append(heat)

    # The rows went on each heat's `assignments` before it was added, so this
    # flush inserts heats and rows together.  The `sync_assignments` pass that
    # used to follow it had nothing left to copy.
    db.session.flush()
    return created


def _partnered_axe_state(event: Event) -> dict:
    """Return the dedicated Partnered Axe state document, or an empty dict."""
    raw_state = getattr(event, 'event_state', None) or event.payouts
    try:
        state = json.loads(raw_state or '{}')
    except (json.JSONDecodeError, TypeError):
        return {}
    return state if isinstance(state, dict) else {}


def _get_partnered_axe_qualifier_pairs(event: Event, count: int) -> list[dict]:
    """Read prelim standings from partnered axe event state and return top N pairs."""
    state = _partnered_axe_state(event)

    prelim_results = state.get('prelim_results')
    if not isinstance(prelim_results, list):
        prelim_results = []

    if not prelim_results:
        pairs = state.get('pairs', [])
        if isinstance(pairs, list):
            prelim_results = [p for p in pairs if p.get('prelim_score') is not None]
            prelim_results.sort(key=lambda x: x.get('prelim_score', 0), reverse=True)

    valid_pairs = []
    for pair in prelim_results:
        comp1 = pair.get('competitor1', {}) or {}
        comp2 = pair.get('competitor2', {}) or {}
        if not isinstance(comp1.get('id'), int) or not isinstance(comp2.get('id'), int):
            continue
        valid_pairs.append(pair)

    return valid_pairs[:count]


def _insert_partnered_axe_heats(flights: list[Flight], axe_heats: list[Heat]) -> None:
    """
    Assign partnered axe heats across flights in deterministic order.

    Heats are sorted by heat_number (which reflects prelim ranking) and
    distributed in flight order, one per flight when enough flights exist.
    """
    if not flights or not axe_heats:
        return

    sorted_flights = sorted(flights, key=lambda f: f.flight_number)
    sorted_heats = sorted(axe_heats, key=lambda h: h.heat_number)

    # Keep the finals in order even when there are fewer flights than pairs.
    per_flight, extra = divmod(len(sorted_heats), len(sorted_flights))
    remaining = iter(sorted_heats)
    for index, flight in enumerate(sorted_flights):
        for _ in range(per_flight + (index < extra)):
            heat = next(remaining)
            heat.flight_id = flight.id
            heat.flight_position = _next_flight_position(flight.id)


def _next_flight_position(flight_id: int) -> int:
    """Return next 1-based display position within a flight."""
    max_pos = db.session.query(db.func.max(Heat.flight_position)).filter(
        Heat.flight_id == flight_id
    ).scalar()
    return int(max_pos or 0) + 1


class _FlightSlot(NamedTuple):
    block: int
    opener: bool
    closer: bool


def _flight_sizes(total: int, requested: int | None) -> list[int]:
    """Balance a selected count, keeping the default eight-heat slices."""
    if not total:
        return []
    if not requested or requested < 1:
        full, extra = divmod(total, DEFAULT_HEATS_PER_FLIGHT)
        return [DEFAULT_HEATS_PER_FLIGHT] * full + ([extra] if extra else [])
    count = min(int(requested), (total + 1) // 2)
    size, larger = divmod(total, count)
    return [size + (i < larger) for i in range(count)]


def _stand_blocked(stand_type: str | None, last: dict | None, position: int) -> bool:
    return bool(last) and any(
        conflict in last and position - last[conflict] < _STAND_CONFLICT_GAP
        for conflict in _CONFLICTING_STANDS.get(stand_type, ())
    )


def _has_climb_slot(ordered):
    """Is there an insertion point with enough clearance on both sides?"""
    clearance = _STAND_CONFLICT_GAP - 1
    poles = [
        i for i, hd in enumerate(ordered)
        if getattr(hd['event'], 'stand_type', None) == 'obstacle_pole'
    ]
    return (
        not poles or poles[0] >= clearance or len(ordered) - 1 - poles[-1] >= clearance
        or any(b-a-1 >= 2*clearance for a, b in zip(poles, poles[1:]))
    )


def _shared_fields(kinds):
    """Physical fields where every setup conflicts with every other setup."""
    return {
        frozenset({kind, *others} & kinds)
        for kind, others in _CONFLICTING_STANDS.items()
        if kind in kinds and others.intersection(kinds)
        and all(others - {other} <= _CONFLICTING_STANDS[other] for other in others)
    }


def _remaining_reset_shortfall(fields, counts, last, position, choice, remaining):
    """Lower bound on the extra slots needed if this heat runs next.

    A change of setup on the same field needs seven intervening heats
    when the minimum position gap is eight. Reserve those fillers before
    the end of the show, while there are still other events to place.
    """
    shortage = 0
    for field in fields:
        active = [kind for kind in field if counts[kind] > (kind == choice)]
        if not active:
            continue
        required = sum(counts[k] for k in field) - (choice in field)
        required += (len(active) - 1) * (_STAND_CONFLICT_GAP - 1)
        # The first remaining setup can continue immediately if it is still
        # active. Otherwise the remaining changeover must also fit.
        previous = max(
            (position if kind == choice else last.get(kind, -_STAND_CONFLICT_GAP))
            for kind in field if kind not in active
        ) if len(active) < len(field) else -_STAND_CONFLICT_GAP
        required += max(0, previous + _STAND_CONFLICT_GAP - (position + 1))
        shortage += max(0, required - remaining)
    return shortage


def _optimize_heat_order(all_heats: list, heats_per_flight: int = 8,
                         n_passes: int = N_OPTIMIZATION_PASSES,
                         gear_conflict_pairs: dict[int, set[int]] | None = None,
                         flight_sizes: list[int] | None = None,
                         reserve_climb: bool = False) -> list:
    """
    Optimize heat order using a multi-pass greedy algorithm.

    Build from both ends so the last few heats don't always compete for
    the same slots. Recheck each plan in show order after local rest swaps.
    Try extra passes only for outstanding setup, dummy or adjacent starts.

    Within each pass:
    - Only the NEXT unplaced heat from each event is eligible (sequential guarantee).
    - Scoring uses per-event tiered spacing, springboard opener bonus, Hot Saw
      closer bonus, and event recency bonus to encourage flight-block variety.
    - Tie-breaking: prefer the event with the most remaining unplaced heats.

    Args:
        all_heats: List of heat data dicts with 'heat', 'event', 'competitors'
        heats_per_flight: Size of each flight block (used for opener/closer bonuses)
        n_passes: Number of independent greedy passes to run

    Returns:
        Ordered list of heat data dicts
    """
    if not all_heats:
        return []

    from collections import defaultdict

    # Each run finishes in heat order before the next run.
    event_queues: dict[int, list] = defaultdict(list)
    for heat_data in all_heats:
        event_queues[heat_data['heat'].event_id].append(heat_data)
    for eid in event_queues:
        event_queues[eid].sort(
            key=lambda h: (h['heat'].run_number, h['heat'].heat_number)
        )
    event_ids = list(event_queues.keys())

    # Target ceil(event heats / flights) per flight. A shared field can
    # prevent an even distribution. Event queues always stay in sequence.
    total_heats = len(all_heats)
    size = max(1, heats_per_flight)
    if flight_sizes is None:
        flight_sizes = [min(size, total_heats - start) for start in range(0, total_heats, size)]
    slots = [
        _FlightSlot(block, offset == 0, offset == count - 1)
        for block, count in enumerate(flight_sizes) for offset in range(count)
    ]
    target_flights = max(1, len(flight_sizes))
    event_per_flight_cap: dict[int, int] = {
        eid: max(1, math.ceil(len(queue) / target_flights))
        for eid, queue in event_queues.items()
    }

    directions = [(event_queues, slots)]
    ordinary = min(max(1, n_passes), len(event_ids))
    passes = [(i, False) for i in range(ordinary)]
    if n_passes >= N_OPTIMIZATION_PASSES and len(event_ids) > 1:
        directions.append(({eid: queue[::-1] for eid, queue in event_queues.items()}, slots[::-1]))
        # Only reached for a remaining conflict. First try rewarding recovery
        # across the whole heat, then reserve longer field reset windows.
        passes.extend((i, True) for i in range(ordinary))
        passes.extend((i, False) for i in range(ordinary, 2 * _STAND_CONFLICT_GAP))

    starts = Counter(cid for hd in all_heats for cid in hd['competitors'])
    compare_rest = len(directions) > 1 and any(count > 1 for count in starts.values())
    best_ordered = []
    best_quality = None
    left_heats = sum(bool(item.get('contains_lh')) for item in all_heats)
    plans = [
        (backward, queues, layout, favor_rest)
        for backward, (queues, layout) in enumerate(directions)
        for favor_rest in ((False, True) if compare_rest else (False,))
    ]
    for attempt, (turn, favor_recovery) in enumerate(passes):
        for backward, queues, layout, favor_rest in plans:
            offset = (turn * len(directions) + backward) % len(event_ids)
            rotated = event_ids[offset:] + event_ids[:offset]
            candidate = _single_pass_optimize(
                queues, rotated, heats_per_flight,
                gear_conflict_pairs=gear_conflict_pairs,
                event_per_flight_cap=event_per_flight_cap, slots=layout,
                reset_buffer=turn, reserve_climb=reserve_climb,
                pace_fields=turn % 2 == backward, minimize_short_gaps=favor_rest,
                reward_recovery=favor_recovery,
            )
            if backward:
                candidate.reverse()
            candidate = _improve_rest(
                candidate, slots, event_per_flight_cap, gear_conflict_pairs or {}, reserve_climb,
            )
            # Check the actual forward order, including flight breaks.
            # The upcoming event determines the minimum recovery gap.
            conflicts = find_stand_conflicts([hd['heat'] for hd in candidate])
            repeats = sum(
                len(before['competitors'] & after['competitors'])
                for before, after in zip(candidate, candidate[1:])
            )
            left_positions = [i for i, hd in enumerate(candidate) if hd.get('contains_lh')]
            left_blocks = {slots[i].block for i in left_positions}
            missed_blocks = min(left_heats, target_flights) - len(left_blocks)
            dummy_repeats = sum(b == a + 1 for a, b in zip(left_positions, left_positions[1:]))
            score = _score_ordering(
                candidate, heats_per_flight,
                gear_conflict_pairs=gear_conflict_pairs,
                event_per_flight_cap=event_per_flight_cap, slots=slots,
            )
            quality = (
                len(conflicts), reserve_climb and not _has_climb_slot(candidate),
                repeats, missed_blocks, dummy_repeats, -score,
            )
            if best_quality is None or quality < best_quality:
                best_quality, best_ordered = quality, candidate
        if attempt + 1 >= ordinary and not any(best_quality[:-1]):
            break

    return best_ordered


def _improve_rest(ordered, slots, caps, equipment, reserve_climb):
    """Try nearby swaps after the greedy passes, without changing any roster.

    A swap cannot cross another heat of the same event, introduce a shared
    field conflict, or worsen a flight's event cap or left-dummy contention.
    All affected intervals lie within one reset window of either swapped
    position, so the work per heat is bounded even on a large show.
    """
    from functools import lru_cache

    n = len(ordered)
    order = list(range(n))
    events = [item['heat'].event_id for item in ordered]
    kinds = [getattr(item['event'], 'stand_type', None) for item in ordered]
    starts = [item['competitors'] for item in ordered]
    minimum = [_get_spacing(item['event'])[0] for item in ordered]
    left = [bool(item.get('contains_lh')) for item in ordered]
    shared = [
        {other for cid in people for other in equipment.get(cid, ())}
        for people in starts
    ]
    counts = Counter((slots[i].block, events[i]) for i in order)
    left_counts = Counter(slots[i].block for i in order if left[i])
    window = _STAND_CONFLICT_GAP

    @lru_cache(maxsize=8192)
    def cost(a, b, gap):
        if kinds[b] in _CONFLICTING_STANDS.get(kinds[a], ()):
            return None
        repeated = len(starts[a] & starts[b])
        # Back-to-back starts cost most. Shorter rest and immediate equipment
        # handovers are secondary. Prefer some variety when costs are close.
        penalty = 0
        if gap < minimum[b]:
            penalty += repeated * (10 + minimum[b] - gap)
        if gap == 1:
            penalty += repeated * 1000
            penalty += 200 * (left[a] and left[b])
            penalty += 5 * len(shared[a] & starts[b])
            penalty += 2 * (kinds[a] == kinds[b])
        return penalty

    def position_cost(pos, candidate, other):
        penalty = 0
        for k in range(max(0, pos-window+1), min(n, pos+window)):
            if k == pos or k == other:
                continue
            value = (cost(order[k], candidate, pos-k) if k < pos
                     else cost(candidate, order[k], k-pos))
            if value is None:
                return None
            penalty += value
        # Keep the preferred show openers and closers when rest is equivalent.
        if slots[pos].opener and kinds[candidate] == 'springboard':
            penalty -= 3
        if slots[pos].closer and kinds[candidate] == 'hot_saw':
            penalty -= 2
        return penalty

    def allowed(a, b, origin, target):
        if origin == target:
            return True
        eid = events[a]
        if counts[target, eid] >= caps[eid] and counts[origin, eid] <= caps[eid]:
            return False
        if left[a] and not left[b] and left_counts[target] and left_counts[origin] <= 1:
            return False
        return True

    for _ in range(3):
        changed = False
        for i, a in enumerate(order):
            seen = {events[a]}
            best, saving = None, 0
            for j in range(i+1, min(n, i+window)):
                b = order[j]
                if events[b] == events[a]:
                    break
                if events[b] in seen:
                    continue
                seen.add(events[b])
                if reserve_climb and kinds[a] == 'obstacle_pole' and j > n-window:
                    continue
                origin, target = slots[i].block, slots[j].block
                if not allowed(a, b, origin, target) or not allowed(b, a, target, origin):
                    continue
                # A swap can reverse the spacing tier of the two swapped heats.
                after = (position_cost(i, b, j), position_cost(j, a, i), cost(b, a, j-i))
                if None in after:
                    continue
                before = (position_cost(i, a, j), position_cost(j, b, i), cost(a, b, j-i))
                # A safe move may also repair a previously blocked choice.
                # Prefer removing a conflict, then the lowest rest cost.
                improvement = sum(value if value is not None else 100_000 for value in before) - sum(after)
                if origin != target and left[a] != left[b]:
                    source, dest = (origin, target) if left[a] else (target, origin)
                    if left_counts[source] > 1 and not left_counts[dest]:
                        improvement += 200  # Free a second left-dummy request in this flight.
                if improvement > saving:
                    saving, best = improvement, j
            if best is not None:
                b = order[best]
                for item, old, new in [(a, i, best), (b, best, i)]:
                    counts[slots[old].block, events[item]] -= 1
                    counts[slots[new].block, events[item]] += 1
                    left_counts[slots[old].block] -= left[item]
                    left_counts[slots[new].block] += left[item]
                order[i], order[best] = b, a
                changed = True
        if not changed:
            break
    return [ordered[i] for i in order]


def _single_pass_optimize(event_queues: dict, event_id_order: list,
                           heats_per_flight: int,
                           gear_conflict_pairs: dict[int, set[int]] | None = None,
                           event_per_flight_cap: dict[int, int] | None = None,
                           slots: list[_FlightSlot] | None = None,
                           reset_buffer: int = 0, reserve_climb: bool = False,
                           pace_fields: bool = False, minimize_short_gaps: bool = False,
                           reward_recovery: bool = False) -> list:
    """
    Execute a single greedy pass through the event queues.

    At each step, the next unplaced heat from each event is scored and the
    highest-scoring candidate is selected. Tie-breaking prefers the event
    with the most remaining heats (encourages balanced distribution).
    """
    field_counts = Counter(
        getattr(hd['event'], 'stand_type', None)
        for queue in event_queues.values() for hd in queue
    )
    fields = _shared_fields(set(field_counts))
    total = sum(field_counts.values())
    left_blocks = set()

    def required_slots(field):
        active = [kind for kind in field if field_counts[kind]]
        return sum(field_counts[k] for k in active) + max(0, len(active)-1) * (_STAND_CONFLICT_GAP-1)

    initial_work = {field: required_slots(field) for field in fields} if pace_fields else {}
    event_ptrs: dict[int, int] = {eid: 0 for eid in event_id_order}
    ordered: list = []
    competitor_last_heat: dict[int, int] = {}
    stand_type_last_position: dict[str, int] = {}
    # Track which flight block each event last appeared in (for recency bonus).
    event_last_block: dict[int, int] = {}
    # Count of this event's heats already placed in the current flight block,
    # used to enforce the even-distribution cap. Key: (block, event_id).
    event_heats_in_block: dict[tuple[int, int], int] = {}
    # Track (position, event_id) for the last heat of each stand_type so the
    # greedy can penalize CROSS-event same-stand-type adjacency.
    stand_type_last_event: dict[str, tuple[int, int]] = {}

    def recovery_bonus(hd, position):
        # Count progress toward each athlete's target, capped so a long
        # break for one person cannot outweigh the rest of a large heat.
        _, target = _get_spacing(hd['event'])
        return EVENT_FLIGHT_CAP_SCORE_PENALTY * sum(
            min(target, position - competitor_last_heat.get(cid, -target))
            for cid in hd['competitors']
        )

    def short_starts(hd, position):
        minimum, _ = _get_spacing(hd['event'])
        return sum(
            cid in competitor_last_heat and position - competitor_last_heat[cid] < minimum
            for cid in hd['competitors']
        )

    while True:
        candidates = [
            (eid, event_queues[eid][event_ptrs[eid]])
            for eid in event_id_order
            if event_ptrs[eid] < len(event_queues[eid])
        ]
        if not candidates:
            break

        current_position = len(ordered)
        slot = slots[current_position] if slots else None
        # A valid candidate can have a negative score from variety or gear
        # penalties. Filter stand conflicts independently of scoring so that
        # an unavailable stand can only be used when every option conflicts.
        compatible = [
            (eid, hd) for eid, hd in candidates
            if not _stand_blocked(getattr(hd['event'], 'stand_type', None),
                                  stand_type_last_position, current_position)
        ]
        remaining_counts = {
            eid: len(event_queues[eid]) - event_ptrs[eid]
            for eid in event_id_order
        }

        # Among legal choices, first avoid spending the last available
        # changeover slots. Then avoid consecutive starts by the same person.
        pool = compatible or candidates
        shortfall = {
            kind: _remaining_reset_shortfall(
                fields, field_counts, stand_type_last_position, current_position,
                # Later passes reserve extra slots for fields whose
                # reset windows compete for the same filler heats.
                kind, total - current_position - 1 - reset_buffer,
            )
            for kind in {getattr(hd['event'], 'stand_type', None) for _, hd in pool}
        }
        if reserve_climb and field_counts['obstacle_pole']:
            # When the last legal slots approach, schedule the remaining
            # Obstacle Pole heats before using up the available reset time.
            needed = field_counts['obstacle_pole'] + _STAND_CONFLICT_GAP - 1
            if needed + reset_buffer >= total - current_position:
                for kind in shortfall:
                    shortfall[kind] += int(kind != 'obstacle_pole')
        # Alternate the normal scoring with a plan that spreads work on
        # each shared field. A field running behind its share of the show
        # gets a bonus of at most one event-cap penalty. Account for resets
        # as well as races, so the last setup still has room to change over.
        pace = {}
        for field, initial in initial_work.items():
            remaining = required_slots(field)
            expected = initial * (total-current_position) / total
            adjustment = max(-1, min(1, remaining-expected)) * EVENT_FLIGHT_CAP_PENALTY
            for kind in field:
                pace[kind] = adjustment
        previous = ordered[-1]['competitors'] if ordered else set()
        block = slot.block if slot else current_position // max(1, heats_per_flight)
        dummy_used = block in left_blocks or bool(ordered and ordered[-1].get('contains_lh'))
        scored = [
            (
                -shortfall[getattr(hd['event'], 'stand_type', None)],
                -len(hd['competitors'] & previous),
                -int(bool(hd.get('contains_lh')) and dummy_used),
                -short_starts(hd, current_position) if minimize_short_gaps else 0,
                (recovery_bonus(hd, current_position) if reward_recovery else 0)
                + pace.get(getattr(hd['event'], 'stand_type', None), 0)
                + _calculate_heat_score(
                    hd['competitors'],
                    competitor_last_heat,
                    current_position,
                    hd['event'],
                    None,  # Physical candidates were filtered above.
                    heats_per_flight,
                    event_last_block,
                    gear_conflict_pairs=gear_conflict_pairs,
                    previous_heat_comps=ordered[-1]['competitors'] if ordered else set(),
                    event_per_flight_cap=event_per_flight_cap,
                    event_heats_in_block=event_heats_in_block,
                    stand_type_last_event=stand_type_last_event, slot=slot,
                ),
                remaining_counts[eid],   # tie-break: more remaining = preferred
                eid,
                hd,
            )
            for eid, hd in pool
        ]
        *_, best_eid, best_heat_data = max(scored, key=lambda x: x[:-2])

        ordered.append(best_heat_data)
        event_ptrs[best_eid] += 1

        pos = len(ordered) - 1
        for comp_id in best_heat_data['competitors']:
            competitor_last_heat[comp_id] = pos
        stand_type = getattr(best_heat_data['event'], 'stand_type', None)
        field_counts[stand_type] -= 1
        if stand_type:
            stand_type_last_position[stand_type] = pos
        event_id = best_heat_data['heat'].event_id
        if stand_type and event_id is not None:
            stand_type_last_event[stand_type] = (pos, event_id)
        if best_heat_data.get('contains_lh'):
            left_blocks.add(block)
        event_last_block[event_id] = block
        event_heats_in_block[(block, event_id)] = (
            event_heats_in_block.get((block, event_id), 0) + 1
        )

    return ordered


def _score_ordering(ordered: list, heats_per_flight: int,
                    gear_conflict_pairs: dict[int, set[int]] | None = None,
                    event_per_flight_cap: dict[int, int] | None = None,
                    slots: list[_FlightSlot] | None = None) -> float:
    """
    Compute a quality score for a complete heat ordering. Higher is better.

    Used to compare multiple greedy passes and select the best result.
    Rewards adequate competitor spacing, penalizes spacing violations,
    and gives a small bonus for event variety within each flight block.
    """
    if not ordered:
        return 0.0

    competitor_last: dict[int, int] = {}
    event_blocks_seen: dict[tuple, bool] = {}  # (block, event_id) -> seen
    total = 0.0
    can_vary = len({getattr(hd['event'], 'stand_type', None) for hd in ordered}) > 1

    for pos, hd in enumerate(ordered):
        event = hd['event']
        # Avoid long stretches of a single setup. Short pole races can
        # deliberately run in bursts to keep the show moving.
        kind = getattr(event, 'stand_type', None)
        if (can_vary and pos and kind and kind not in {'obstacle_pole', 'speed_climb'}
                and getattr(ordered[pos-1]['event'], 'stand_type', None) == kind):
            total -= _SAME_STAND_TYPE_PENALTY
        min_sp, target_sp = _get_spacing(event)
        block = slots[pos].block if slots else pos // max(heats_per_flight, 1)

        for cid in hd['competitors']:
            if cid in competitor_last:
                spacing = pos - competitor_last[cid]
                if spacing < min_sp:
                    # Penalize each short interval and its size. One repeat
                    # athlete can otherwise disappear in a large team bonus.
                    total -= 200 + (min_sp - spacing) * 50
                elif spacing >= target_sp:
                    total += 20                        # target spacing bonus
                else:
                    total += spacing * 2               # linear partial bonus
            competitor_last[cid] = pos

        # Variety bonus: first time this event appears in this flight block
        block_key = (block, hd['heat'].event_id)
        if block_key not in event_blocks_seen:
            total += 10
            event_blocks_seen[block_key] = True

    # Gear adjacency penalty across the full ordering.
    # Raised from -30 per gear audit 2026-04-07 — must outweigh spacing bonus
    # so back-to-back gear-share heats are an exception, not normal output.
    if gear_conflict_pairs:
        for pos in range(1, len(ordered)):
            prev_comps = ordered[pos - 1]['competitors']
            curr_comps = ordered[pos]['competitors']
            for cid in curr_comps:
                partner_ids = gear_conflict_pairs.get(cid)
                if partner_ids:
                    overlap = partner_ids & prev_comps
                    if overlap:
                        total -= 200 * len(overlap)

    # Left-handed springboard flight constraint: at most one LH-containing
    # heat per flight block.  Only one physical LH dummy on site, so two
    # LH heats in the same flight would need simultaneous use.  Penalty must
    # outweigh typical spacing bonuses across a flight (~20 × 8 = 160 max)
    # so the optimizer always prefers spreading LH heats across flights.
    if heats_per_flight > 0:
        lh_per_block: dict[int, int] = {}
        for pos, hd in enumerate(ordered):
            if hd.get('contains_lh'):
                block = slots[pos].block if slots else pos // heats_per_flight
                lh_per_block[block] = lh_per_block.get(block, 0) + 1
        for count in lh_per_block.values():
            if count > 1:
                total -= 1000 * (count - 1)

    # Per-event per-flight distribution penalty: mirrors the per-step cap
    # used during greedy placement so multi-pass comparison rewards the
    # pass that best spreads each event's heats across flights.
    if event_per_flight_cap and heats_per_flight > 0:
        event_heats_per_block: dict[tuple[int, int], int] = {}
        for pos, hd in enumerate(ordered):
            block = slots[pos].block if slots else pos // heats_per_flight
            eid = hd['heat'].event_id
            event_heats_per_block[(block, eid)] = (
                event_heats_per_block.get((block, eid), 0) + 1
            )
        for (_block, eid), count in event_heats_per_block.items():
            cap = event_per_flight_cap.get(eid)
            if cap is not None and count > cap:
                total -= EVENT_FLIGHT_CAP_SCORE_PENALTY * (count - cap)

    # Same-stand-type CROSS-event adjacency penalty across the full ordering.
    # Mirrors the per-step penalty in _calculate_heat_score. Only penalizes
    # when consecutive same-stand-type heats come from DIFFERENT events
    # (e.g. Men's UH → Women's UH) — intra-event adjacency is handled by
    # competitor spacing and the distribution cap.
    prev_by_stand: dict[str, tuple[int, int]] = {}  # stand_type -> (pos, event_id)
    for pos, hd in enumerate(ordered):
        st = getattr(hd.get('event'), 'stand_type', None)
        if not st:
            continue
        eid = hd['heat'].event_id
        last = prev_by_stand.get(st)
        if last is not None:
            last_pos, last_eid = last
            if last_eid != eid:  # cross-event only
                gap = pos - last_pos
                if gap < _SAME_STAND_TYPE_MIN_GAP:
                    total -= _SAME_STAND_TYPE_PENALTY * (_SAME_STAND_TYPE_MIN_GAP - gap)
        prev_by_stand[st] = (pos, eid)

    return total


def _calculate_heat_score(competitors: set, competitor_last_heat: dict,
                           current_position: int, event: Event,
                           stand_type_last_position: dict | None,
                           heats_per_flight: int = 8,
                           event_last_block: dict | None = None,
                           gear_conflict_pairs: dict[int, set[int]] | None = None,
                           previous_heat_comps: set | None = None,
                           event_per_flight_cap: dict[int, int] | None = None,
                           event_heats_in_block: dict | None = None,
                           stand_type_last_event: dict[str, tuple[int, int]] | None = None,
                           slot: _FlightSlot | None = None) -> float:
    """
    Calculate a score for placing a heat at the current position.

    Higher score = better placement. Components:
    - Stand conflict enforcement (cookie_stack / standing_block mutual exclusion) → -1 if violated
    - Per-event tiered spacing (Tier 1=springboard, Tier 2=saw, Tier 3=others)
    - Rebalanced formula: min_spacing × 5 + avg_spacing × 5
    - Springboard opener bonus: +500 when at the start of a flight block
    - Hot Saw closer bonus: +300 when at the end of a flight block
    - Event recency bonus: +30 when this event hasn't appeared yet in the current block

    Args:
        competitors: Set of competitor IDs in this heat
        competitor_last_heat: Dict of competitor_id -> last heat index
        current_position: Current position in the ordered list
        event: The event this heat belongs to
        stand_type_last_position: Dict of stand_type -> last position (None = disabled)
        heats_per_flight: Flight block size for positional bonuses
        event_last_block: Dict of event_id -> last block number appeared in

    Returns:
        Score (higher is better), or -1 if blocked by stand conflict
    """
    stand_type = getattr(event, 'stand_type', None)

    # Enforce stand type conflicts (events that share physical stands).
    # _CONFLICTING_STANDS is now dict[str, set[str]] so a single stand_type
    # can have multiple physical conflicts (e.g. obstacle_pole shares Pole 2
    # with speed_climb; future events may add more shared-stand pairs).
    if _stand_blocked(stand_type, stand_type_last_position, current_position):
        return -1.0

    min_sp, target_sp = _get_spacing(event)

    if not competitors:
        return 100.0  # Empty heats can go anywhere

    min_spacing = float('inf')
    total_spacing = 0
    competitor_count = 0

    for comp_id in competitors:
        last_heat = competitor_last_heat.get(comp_id)
        if last_heat is not None:
            spacing = current_position - last_heat
            min_spacing = min(min_spacing, spacing)
            total_spacing += spacing
            competitor_count += 1

    # All competitors are new — great placement
    if competitor_count == 0:
        score = 1000.0
    elif min_spacing < min_sp:
        # Below minimum spacing — penalize but don't hard-reject
        penalty = (min_sp - min_spacing) * 100
        score = max(0.0, 50.0 - penalty)
    else:
        avg_spacing = total_spacing / competitor_count
        # Rebalanced formula (#13): equal weight to min and average spacing
        score = min_spacing * 5 + avg_spacing * 5
        if min_spacing >= target_sp:
            score += 50

    # Springboard opener bonus (#5): strongly prefer springboard at the start of every
    # flight block so each flight opens with a springboard cut (crowd favourite).
    if stand_type == 'springboard' and heats_per_flight > 0:
        if (slot.opener if slot else current_position % heats_per_flight == 0):
            score += 500

    # Hot Saw closer bonus (#7): Hot Saw is a dramatic crowd-pleaser — give it a bonus
    # when it would be placed as the last heat of a flight block.
    if stand_type == 'hot_saw' and heats_per_flight > 0:
        if (slot.closer if slot else (current_position + 1) % heats_per_flight == 0):
            score += 300

    # Event recency bonus (#11): encourage variety within each flight block by rewarding
    # placing an event that hasn't appeared yet in the current block.
    if event_last_block is not None and heats_per_flight > 0:
        current_block = slot.block if slot else current_position // heats_per_flight
        event_id = getattr(event, 'id', None)
        if event_id is not None:
            last_block = event_last_block.get(event_id)
            if last_block != current_block:
                score += 30

    # Gear adjacency penalty: penalize placing a heat immediately after one that
    # contains a gear-sharing partner.  This gives equipment time to be moved
    # between stands.  Penalty (-200 per conflict) — does not hard-block, but
    # is large enough to outweigh spacing bonuses.  Raised from -30 per gear
    # audit 2026-04-07 — must outweigh spacing bonus.
    if gear_conflict_pairs and previous_heat_comps:
        for comp_id in competitors:
            partner_ids = gear_conflict_pairs.get(comp_id)
            if partner_ids:
                overlap = partner_ids & previous_heat_comps
                if overlap:
                    score -= 200 * len(overlap)

    # Per-event per-flight distribution cap. Without this, heats whose
    # competitors never appear in any other event all score 1000
    # (first-appearance) and greedily stack into one flight — which is the
    # opposite of the crowd-variety first principle flights exist to serve.
    # Penalty scales with how far over the cap the placement would go and is
    # large enough to override the first-appearance bonus.
    if (event_per_flight_cap is not None and event_heats_in_block is not None
            and heats_per_flight > 0):
        event_id = getattr(event, 'id', None)
        if event_id is not None:
            current_block = slot.block if slot else current_position // heats_per_flight
            cap = event_per_flight_cap.get(event_id)
            if cap is not None:
                already = event_heats_in_block.get((current_block, event_id), 0)
                if already >= cap:
                    score -= EVENT_FLIGHT_CAP_PENALTY * (already - cap + 1)

    # Same-stand-type cross-event adjacency penalty. Back-to-back heats from
    # DIFFERENT events that share a stand_type (Men's UH → Women's UH,
    # Single Buck → Jack & Jill) reuse the same physical stands with no
    # crew-reset or crowd-variety break. Intra-event adjacency (Men's UH H1
    # → H2) is handled by competitor spacing + the distribution cap and is
    # not penalized here.
    # Penalty is smaller than the distribution cap (2000) and first-appearance
    # bonus (1000) so it shifts preference without hard-blocking when the only
    # remaining candidates are same-stand-type.
    if (stand_type and stand_type_last_event is not None):
        last_event_of_stand = stand_type_last_event.get(stand_type)
        if last_event_of_stand is not None:
            last_pos, last_eid = last_event_of_stand
            event_id = getattr(event, 'id', None)
            if event_id is not None and last_eid != event_id:
                gap = current_position - last_pos
                if gap < _SAME_STAND_TYPE_MIN_GAP:
                    score -= _SAME_STAND_TYPE_PENALTY * (_SAME_STAND_TYPE_MIN_GAP - gap)

    return score


def optimize_flight_for_ability(flight: Flight, event: Event):
    """
    Reorder heats within a flight to group by ability.

    For springboard events, competitors flagged springboard_slow_heat=True are
    consolidated into dedicated heats at the back of the flight block so that
    slow cutters do not dilute faster heats.  Heat assignments are rewritten in
    place; competitors and stand assignments are preserved — only which heat a
    competitor appears in changes.

    For non-springboard events the function is a no-op.  Predicted-time-based
    grouping (STRATHMARK) can be layered in here later.

    Args:
        flight: Flight whose heats will be reordered
        event: Event within that flight to optimise
    """
    if event.stand_type != 'springboard':
        return

    from models.competitor import ProCompetitor

    event_heats = (
        flight.heats.filter_by(event_id=event.id)
        .order_by(Heat.flight_position)
        .all()
    )
    if len(event_heats) <= 1:
        return

    max_per_heat = event.max_stands or 4

    # Collect all competitor IDs from these heats with their slow_heat flag.
    all_comp_ids: list[int] = []
    for heat in event_heats:
        all_comp_ids.extend(heat.get_competitors())

    if not all_comp_ids:
        return

    slow_flag: dict[int, bool] = {}
    for comp in ProCompetitor.query.filter(ProCompetitor.id.in_(all_comp_ids)).all():
        slow_flag[comp.id] = bool(getattr(comp, 'springboard_slow_heat', False))

    normal = [cid for cid in all_comp_ids if not slow_flag.get(cid)]
    slow = [cid for cid in all_comp_ids if slow_flag.get(cid)]

    # Rebuild: normal competitors fill the front heats, slow the back heats.
    reordered: list[list[int]] = []
    for i in range(0, len(normal), max_per_heat):
        reordered.append(normal[i:i + max_per_heat])
    for i in range(0, len(slow), max_per_heat):
        reordered.append(slow[i:i + max_per_heat])

    # If nothing changed there is nothing to write.
    flat_before = all_comp_ids
    flat_after = [cid for group in reordered for cid in group]
    if flat_before == flat_after:
        return

    # Write new compositions back to existing heat rows.
    for idx, heat in enumerate(event_heats):
        if idx < len(reordered):
            group = reordered[idx]
        else:
            group = []
        # Stand number is the competitor's position in the reordered group.
        # Written with the roster in one call: these are existing heat rows, so
        # a stand-at-a-time version would rebuild each heat's assignment rows
        # once per competitor and flush between them.
        heat.set_roster(
            'pro', group,
            {comp_id: position
             for position, comp_id in enumerate(group, start=1)},
        )


def insert_axe_throw_finals(tournament: Tournament, top_teams: list):
    """
    Insert Partnered Axe Throw finals into flights.
    One team throws per flight.

    Args:
        tournament: Tournament
        top_teams: List of top 4 team identifiers from prelims
    """
    flights = Flight.query.filter_by(tournament_id=tournament.id).order_by(Flight.flight_number).limit(4).all()

    axe_event = tournament.events.filter_by(name='Partnered Axe Throw', event_type='pro').first()

    if not axe_event or not flights:
        return

    for i, team in enumerate(top_teams[:4]):
        if i < len(flights):
            heat = Heat(
                event_id=axe_event.id,
                heat_number=100 + i,  # High number to indicate finals
                run_number=1,
                flight_id=flights[i].id
            )
            db.session.add(heat)

    db.session.commit()


def get_flight_summary(tournament: Tournament) -> list:
    """
    Get a summary of all flights for display.

    Returns:
        List of flight summaries with event breakdown
    """
    flights = Flight.query.filter_by(tournament_id=tournament.id).order_by(Flight.flight_number).all()

    summaries = []
    for flight in flights:
        heats = flight.heats.all()

        event_counts = {}
        for heat in heats:
            event_name = heat.event.display_name if heat.event else 'Unknown'
            event_counts[event_name] = event_counts.get(event_name, 0) + 1

        summaries.append({
            'flight': flight,
            'heat_count': len(heats),
            'event_counts': event_counts,
            'event_variety': len(event_counts),
            'status': flight.status
        })

    return summaries


def competitor_intervals(ordered_heats):
    """Yield successive Saturday starts using division-safe assignment IDs.

    Positions are zero-based here. Convert to show numbers only for display.
    """
    last = {}
    for position, heat in enumerate(ordered_heats):
        minimum, _ = _get_spacing(heat.event)
        for assignment in heat.assignments:
            previous = last.get(assignment.uid)
            if previous is not None:
                yield assignment, previous, position, minimum
            last[assignment.uid] = position


def validate_competitor_spacing(tournament: Tournament) -> dict:
    """Summarize the same intervals used by the flight audit and Preflight."""
    heats = (
        Heat.query.join(Flight, Heat.flight_id == Flight.id)
        .filter(Flight.tournament_id == tournament.id)
        .order_by(Flight.flight_number, Heat.flight_position, Heat.id)
        .all()
    )
    violations = [
        {
            'competitor_id': assignment.competitor_id,
            'competitor_type': assignment.competitor_type,
            'heat_1': first + 1,
            'heat_2': second + 1,
            'spacing': second - first,
            'required': minimum,
        }
        for assignment, first, second, minimum in competitor_intervals(heats)
        if second - first < minimum
    ]
    return {
        'valid': not violations, 'total_heats': len(heats),
        'violations': violations, 'violation_count': len(violations),
    }


def find_stand_conflicts(ordered_heats: list[Heat]) -> list[dict]:
    """Return physical-stand conflicts in one proposed global heat order.

    ``ordered_heats`` must be in the actual show sequence, spanning every
    flight. The result deliberately identifies the heat pair, rather than only
    the stand types, so a mutation route can distinguish a pre-existing
    unavoidable fallback from a newly introduced conflict.
    """
    last_seen: dict[str, tuple[int, Heat]] = {}
    conflicts: list[dict] = []
    for position, heat in enumerate(ordered_heats):
        stand_type = getattr(heat.event, 'stand_type', None)
        if not stand_type:
            continue
        for conflict_type in _CONFLICTING_STANDS.get(stand_type, ()):
            previous = last_seen.get(conflict_type)
            if previous is None:
                continue
            previous_position, previous_heat = previous
            gap = position - previous_position
            if gap < _STAND_CONFLICT_GAP:
                conflicts.append({
                    'heat_ids': (previous_heat.id, heat.id),
                    'stand_types': (conflict_type, stand_type),
                    'gap': gap,
                })
        last_seen[stand_type] = (position, heat)
    return conflicts


def event_sequence_violations(ordered_heats):
    """Check each event's run and heat numbers across all Saturday flights."""
    previous = {}
    violations = []
    for position, heat in enumerate(ordered_heats):
        key = (heat.run_number, heat.heat_number)
        if heat.event_id in previous:
            last, last_position = previous[heat.event_id]
            if key < last:
                violations.append({
                    'event': heat.event.display_name if heat.event else str(heat.event_id),
                    'heat_number': heat.heat_number,
                    'run_number': heat.run_number,
                    'previous_heat_number': last[1],
                    'previous_run_number': last[0],
                    'global_position': position,
                    'previous_global_position': last_position,
                    'flight': heat.flight.flight_number if heat.flight else None,
                })
        previous[heat.event_id] = (key, position)
    return violations


def build_flight_audit_report(tournament: Tournament) -> dict:
    """
    Build a post-flight-construction audit report.

    Checks:
    1. Sequential heat order within each event (heats must appear in ascending
       heat_number order across the full show).
    2. Competitor spacing violations (actual gap vs tier minimum).
    3. Per-competitor spacing statistics (min, avg, max actual gaps).
    4. Event variety per flight (distinct events per flight block).
    5. Gear sharing adjacency conflicts (gear partners in back-to-back heats).
    6. Physical stand conflicts in the global show order.

    Returns a dict suitable for display in the scheduling UI and for storage
    as a JSON audit record.
    """
    flights = Flight.query.filter_by(tournament_id=tournament.id).order_by(Flight.flight_number).all()
    if not flights:
        return {'error': 'No flights built yet.'}

    # Build global ordered heat list across all flights in display order.
    # Previous: per-flight Heat.query.filter_by(flight_id=...) — N+1 across
    # flight count. Replaced with a single batch query joined by flight_id
    # then grouped in memory; same ordering guaranteed by sorting the
    # batched rows by (flight_number, flight_position).
    flight_ids = [f.id for f in flights]
    flight_lookup = {f.id: f for f in flights}
    batched_heats = (
        Heat.query
        .filter(Heat.flight_id.in_(flight_ids))
        .order_by(Heat.flight_id, Heat.flight_position)
        .all()
    )
    # Sort to flight_number-major order to match the original per-flight loop.
    batched_heats.sort(
        key=lambda h: (
            flight_lookup[h.flight_id].flight_number,
            h.flight_position if h.flight_position is not None else 0,
        )
    )
    # Legacy competitor numbers overlap across divisions. Use the same
    # stable assignment identities used for placing college spillover.
    identities = {
        a.uid: {'competitor_id': a.competitor_id, 'competitor_type': a.competitor_type}
        for heat in batched_heats for a in heat.assignments
    }
    all_heat_data = [
        {
            'heat': heat,
            'event': heat.event,
            'flight_number': flight_lookup[heat.flight_id].flight_number,
            'flight_position': heat.flight_position,
            'competitors': [a.uid for a in heat.assignments],
        } for heat in batched_heats
    ]

    stand_conflicts = find_stand_conflicts(batched_heats)
    sequential_violations = event_sequence_violations(batched_heats)

    # 2 + 3. Competitor spacing audit (#16)
    competitor_spacings = {}
    spacing_violations = []
    for assignment, first, second, minimum in competitor_intervals(batched_heats):
        spacing = second - first
        competitor_spacings.setdefault(assignment.uid, []).append(spacing)
        if spacing < minimum:
            event = batched_heats[second].event
            spacing_violations.append({
                **identities[assignment.uid],
                'position_1': first,
                'position_2': second,
                'spacing': spacing,
                'required': minimum,
                'event': event.display_name if event else '?',
            })

    # Per-competitor stats
    competitor_stats: list[dict] = []
    for cid, spacings in competitor_spacings.items():
        competitor_stats.append({
            **identities[cid],
            'appearances': len(spacings) + 1,
            'min_spacing': min(spacings),
            'avg_spacing': round(sum(spacings) / len(spacings), 1),
            'max_spacing': max(spacings),
        })
    all_spacings = [s for sl in competitor_spacings.values() for s in sl]
    avg_spacing_overall = round(sum(all_spacings) / len(all_spacings), 2) if all_spacings else 0

    # 4. Event variety per flight
    variety_report: list[dict] = []
    for flight in flights:
        flight_heats = [hd for hd in all_heat_data if hd['flight_number'] == flight.flight_number]
        distinct_events = len({hd['heat'].event_id for hd in flight_heats})
        variety_report.append({
            'flight_number': flight.flight_number,
            'heat_count': len(flight_heats),
            'distinct_events': distinct_events,
        })

    # 5. Gear sharing adjacency check (#18) — warn if gear partners appear in back-to-back heats
    gear_adjacency_warnings: list[dict] = []
    for i in range(len(all_heat_data) - 1):
        curr_comps = set(all_heat_data[i]['competitors'])
        next_comps = set(all_heat_data[i + 1]['competitors'])
        overlap = curr_comps & next_comps
        if not overlap:
            continue
        # Same competitor in consecutive heats — not gear sharing but is a spacing issue
        for cid in overlap:
            gear_adjacency_warnings.append({
                **identities[cid],
                'position': i,
                'next_position': i + 1,
                'type': 'back_to_back',
            })

    return {
        'total_heats': len(all_heat_data),
        'total_flights': len(flights),
        'sequential_violations': sequential_violations,
        'passes_sequential': len(sequential_violations) == 0,
        'spacing_violations': spacing_violations,
        'spacing_violation_count': len(spacing_violations),
        'passes_spacing': len(spacing_violations) == 0,
        'avg_competitor_spacing': avg_spacing_overall,
        'competitor_stats': sorted(competitor_stats, key=lambda x: x['min_spacing']),
        'variety_per_flight': variety_report,
        'gear_adjacency_warnings': gear_adjacency_warnings,
        'stand_conflicts': stand_conflicts,
        'passes_stand_conflicts': len(stand_conflicts) == 0,
    }


@serialize_sqlite_schedule_writer
def integrate_college_spillover_into_flights(
    tournament: Tournament,
    college_event_ids: list[int] | None = None,
    commit: bool = False,
    placement_mode: str | None = None,
) -> dict:
    """
    Assign selected college spillover heats into existing Saturday pro flights.

    Day-split events (config.DAY_SPLIT_EVENT_NAMES — Chokerman's Race and Speed
    Climb) contribute Run 2 only, per Missoula rules. Chokerman's Race Run 2
    heats are always placed at the end of the last flight to serve as the show
    climax — no other heats are inserted after them. Speed Climb Run 2 and
    other selected spillover events (Obstacle Pole, Standing Block Speed, etc.)
    are distributed according to `placement_mode`.

    Day-split events are auto-added to the mandatory set — operators do NOT need
    to check them explicitly on the spillover form.

    Args:
        tournament: Tournament to integrate spillover into.
        college_event_ids: Explicitly selected spillover event ids. All events
            in DAY_SPLIT_EVENT_NAMES are auto-added (Chokerman, Speed Climb).
        commit: When True, commit the transaction at the end. Defaults to False
            because historically this function flushed and left the caller to
            commit; preserving that default keeps existing call sites safe.
            Phase 1 async chain passes True at the final step.
        placement_mode: How to distribute non-Chokerman spillover heats across
            Saturday flights. When None (default), read from
            tournament.schedule_config['saturday_college_placement_mode'] so
            existing callers pick up the operator's UI choice automatically.
            - PLACEMENT_MODE_ROUNDROBIN ('roundrobin'): cycle through flights in
              flight_number order.
            - PLACEMENT_MODE_CLUSTER ('cluster'): prefer the earliest flight.
            Both modes evaluate the projected global show order. Competitor
            spacing is ranked first, then placements that add no new physical
            stand-conflict identity, then the mode preference as a deterministic
            fallback.

    Returns:
        Integration counts plus ignored_non_college_event_ids and any
        unavoidable_stand_conflicts introduced by the selected placements.
    """
    lock_tournament_schedule(tournament)

    if placement_mode is None:
        try:
            cfg = tournament.get_schedule_config() or {}
            placement_mode = cfg.get('saturday_college_placement_mode') or PLACEMENT_MODE_ROUNDROBIN
        except Exception:
            placement_mode = PLACEMENT_MODE_ROUNDROBIN
    if placement_mode not in VALID_PLACEMENT_MODES:
        logger.warning(
            'integrate_college_spillover_into_flights: unknown placement_mode %r, '
            'falling back to %r', placement_mode, PLACEMENT_MODE_ROUNDROBIN,
        )
        placement_mode = PLACEMENT_MODE_ROUNDROBIN

    requested_ids = set(int(v) for v in (college_event_ids or []))
    resolved_requested = (
        tournament.events.filter(Event.id.in_(requested_ids)).all()
        if requested_ids else []
    )
    ignored_non_college_event_ids = sorted(
        event.id for event in resolved_requested if event.event_type != 'college'
    )
    selected_events = [
        event for event in resolved_requested
        if event.event_type == 'college'
    ]

    # Auto-add every DAY_SPLIT_EVENT_NAMES event (Chokerman + Speed Climb M/F).
    # Operators never have to tick these on the UI — Run 2 is non-negotiable
    # per Missoula rules and the spec (FlightLogic.md §4.1).
    mandatory_events = tournament.events.filter(
        Event.event_type == 'college',
        Event.name.in_(list(DAY_SPLIT_EVENT_NAMES)),
    ).all()
    events_by_id = {event.id: event for event in selected_events}
    events_by_id.update((event.id, event) for event in mandatory_events)
    events = list(events_by_id.values())

    def _result(message, **values):
        result = {
            'integrated_heats': 0,
            'skipped_completed': 0,
            'events': 0,
            'ignored_non_college_event_ids': ignored_non_college_event_ids,
            'unavoidable_stand_conflicts': [],
            'message': message,
        }
        result.update(values)
        return result

    flights = (
        Flight.query
        .filter_by(tournament_id=tournament.id)
        .order_by(Flight.id)
        .with_for_update()
        .all()
    )
    flights.sort(key=lambda flight: (flight.flight_number, flight.id))
    if not flights:
        return _result('No flights available.')

    for previous_flight, flight in zip(flights, flights[1:]):
        if previous_flight.flight_number == flight.flight_number:
            raise ValueError(
                f'Tournament {tournament.id} has duplicate flight_number '
                f'{flight.flight_number} on flights {previous_flight.id} and '
                f'{flight.id}.'
            )

    last_flight = flights[-1]
    integrated = 0
    skipped_completed = 0
    per_event = 0
    flight_idx = 0
    flight_list_indexes = {flight.id: index for index, flight in enumerate(flights)}
    flight_heats = {flight.id: [] for flight in flights}
    batched_flight_heats = (
        Heat.query
        .filter(Heat.flight_id.in_(list(flight_list_indexes)))
        .all()
    )
    batched_flight_heats.sort(
        key=lambda heat: (
            flight_list_indexes[heat.flight_id],
            heat.flight_position is None,
            heat.flight_position if heat.flight_position is not None else 0,
            heat.id,
        )
    )
    for heat in batched_flight_heats:
        flight_heats[heat.flight_id].append(heat)

    for flight in flights:
        seen_positions = {}
        for heat in flight_heats[flight.id]:
            position = heat.flight_position
            if position is None:
                raise ValueError(
                    f'Flight {flight.flight_number} heat {heat.id} has missing '
                    'flight_position.'
                )
            if position <= 0:
                raise ValueError(
                    f'Flight {flight.flight_number} heat {heat.id} has '
                    f'non-positive flight_position {position}.'
                )
            if position in seen_positions:
                raise ValueError(
                    f'Flight {flight.flight_number} has duplicate '
                    f'flight_position {position} for heats '
                    f'{seen_positions[position]} and {heat.id}.'
                )
            seen_positions[position] = heat.id

    if not events:
        message = 'No selected spillover events.'
        if ignored_non_college_event_ids:
            message += (
                f' Ignored {len(ignored_non_college_event_ids)} selected '
                'non-college event ID(s).'
            )
        return _result(message)

    def _candidate_insert_index(candidate_flight, candidate_heat):
        placed_heats = flight_heats[candidate_flight.id]
        insert_at = len(placed_heats)
        if _is_chokerman_run2_heat(candidate_heat):
            return insert_at
        # A later heat may already be integrated, or tentatively placed
        # first during a backwards search. Never cross it or the closer.
        for index, other in enumerate(placed_heats):
            if candidate_flight is last_flight and _is_chokerman_run2_heat(other):
                return index
            if other.event_id == candidate_heat.event_id and (
                other.run_number, other.heat_number
            ) > (candidate_heat.run_number, candidate_heat.heat_number):
                return index
        return insert_at

    def _projected_order(candidate_flight=None, candidate_heat=None, at=None):
        ordered = []
        for flight in flights:
            placed_heats = flight_heats[flight.id]
            if candidate_flight is flight and candidate_heat is not None:
                insert_at = _candidate_insert_index(flight, candidate_heat) if at is None else at
                ordered.extend(placed_heats[:insert_at])
                ordered.append(candidate_heat)
                ordered.extend(placed_heats[insert_at:])
            else:
                ordered.extend(placed_heats)
        return ordered

    validate_chokerman_closer_invariant(
        tournament,
        flights=flights,
        projected_order=_projected_order(),
    )

    def _conflict_identity(conflict):
        return tuple(conflict['heat_ids'])

    def _spacing_cost(order, added_ids):
        # Use the same next-event threshold as the saved Saturday audit,
        # including starts on either side of a flight boundary.
        consecutive = count = shortfall = 0
        for _, first, second, minimum in competitor_intervals(order):
            gap = second - first
            if gap < minimum and (order[first].id in added_ids or order[second].id in added_ids):
                consecutive += gap == 1
                count += 1
                shortfall += minimum - gap
        return consecutive, count, shortfall

    def _setup_cost(order, existing):
        conflicts = [
            c for c in find_stand_conflicts(order)
            if _conflict_identity(c) not in existing
        ]
        return len(conflicts), sum(_STAND_CONFLICT_GAP - c['gap'] for c in conflicts)

    def _event_order_key(event):
        # Reserve the few gaps on Pole 2 for the mandatory climb. Place
        # the fixed closing block next so optional events can account
        # for those athletes when computing rest.
        priority = {'Speed Climb': 0, "Chokerman's Race": 1}.get(event.name, 2)
        return (priority, event.name, event.gender or '')

    event_heat_groups = []
    for event in sorted(events, key=_event_order_key):
        if event.name in DAY_SPLIT_EVENT_NAMES:
            heats = event.heats.filter_by(run_number=2).order_by(Heat.heat_number).all()
            if not heats:
                raise FlightRebuildSafetyError(
                    f'Mandatory Saturday event {event.display_name} has no '
                    'Run 2 heats. Generate both runs before building flights.'
                )
        else:
            heats = event.heats.order_by(Heat.run_number, Heat.heat_number).all()
        if heats:
            event_heat_groups.append((event, heats))

    unplaced_heats = [
        heat
        for event, heats in event_heat_groups
        for heat in heats
        if heat.status != 'completed' and heat.flight_id is None
    ]
    nonpending_flights = [flight for flight in flights if flight.status != 'pending']
    if unplaced_heats and nonpending_flights:
        blocked = ', '.join(
            f'{flight.flight_number} ({flight.status})'
            for flight in nonpending_flights
        )
        raise FlightRebuildSafetyError(
            'Cannot integrate new spillover because all candidate flights must '
            f'be pending; blocked flight(s): {blocked}.'
        )
    nonpending_flight_heats = [
        heat for heat in batched_flight_heats if heat.status != 'pending'
    ]
    if unplaced_heats and nonpending_flight_heats:
        statuses = ', '.join(
            f'{heat.id} ({heat.status})' for heat in nonpending_flight_heats
        )
        raise FlightRebuildSafetyError(
            'Cannot integrate new spillover because all flighted heats must be '
            f'pending; blocked heat(s): {statuses}.'
        )
    initial_order = _projected_order()
    initial_conflict_ids = {
        _conflict_identity(conflict) for conflict in find_stand_conflicts(initial_order)
    }

    def _choose_flight(heat, cursor, direction):

        if placement_mode == PLACEMENT_MODE_CLUSTER:
            preferred_flights = [
                flight for flight in flights
                if len(flight_heats[flight.id]) < DEFAULT_HEATS_PER_FLIGHT
            ]
            if not preferred_flights:
                minimum_size = min(len(flight_heats[flight.id]) for flight in flights)
                preferred_flights = [
                    flight for flight in flights
                    if len(flight_heats[flight.id]) == minimum_size
                ]
        else:
            preferred_flights = [
                flights[(cursor + direction * offset) % len(flights)]
                for offset in range(len(flights))
            ]

        current_conflict_ids = {
            _conflict_identity(conflict)
            for conflict in find_stand_conflicts(_projected_order())
        }
        candidates = []
        # A later heat must never wrap to a flight before its predecessor.
        # Cluster preference can fill up, so consider every remaining flight
        # for which the event's complete run/heat sequence remains legal.
        fallback = [flight for flight in flights if flight not in preferred_flights]
        for preference, candidate_flight in enumerate(preferred_flights + fallback):
            projected_order = _projected_order(candidate_flight, heat)
            event_keys = [
                (row.run_number, row.heat_number) for row in projected_order
                if row.event_id == heat.event_id
            ]
            if event_keys != sorted(event_keys):
                continue
            rank = (
                _spacing_cost(projected_order, {heat.id}),
                _setup_cost(projected_order, current_conflict_ids),
                preference,
            )
            candidates.append((rank, candidate_flight))

        if not candidates:
            raise FlightRebuildSafetyError(
                f'Cannot place {heat.event.display_name} heat {heat.heat_number} in sequence. '
                'Rebuild pending flights before adding spillover.'
            )
        (rest, setup, _), target = min(candidates, key=lambda item: item[0])
        insert_at = _candidate_insert_index(target, heat)
        # If flight ends leave a field or recovery conflict, try the
        # interior without worsening either one or reversing an event.
        if rest[1] or setup[0]:
            for _, flight in sorted(candidates, key=lambda row: row[0]):
                end = _candidate_insert_index(flight, heat)
                for at in range(end - 1, -1, -1):
                    trial = _projected_order(flight, heat, at)
                    keys = [
                        (row.run_number, row.heat_number) for row in trial
                        if row.event_id == heat.event_id
                    ]
                    if keys != sorted(keys):
                        break
                    if any(_conflict_identity(c) not in current_conflict_ids
                           for c in find_stand_conflicts(trial)):
                        continue
                    spacing = _spacing_cost(trial, {heat.id})
                    if spacing < rest or (setup[0] and spacing == rest):
                        if not spacing[1]:
                            return flight, at
                        rest, setup = spacing, (0, 0)
                        target, insert_at = flight, at
        return target, insert_at

    def _plan_event(pending, direction):
        # Simulate the entire event before changing any persisted positions.
        # An initially safe first heat can otherwise use the last reset
        # window and force every following heat into the wrong setup.
        cursor = flight_idx if direction == 1 else len(flights) - 1
        plan = []
        for heat in pending[::direction]:
            target, at = _choose_flight(heat, cursor, direction)
            flight_heats[target.id].insert(at, heat)
            plan.append((heat, target, at))
            cursor = (flight_list_indexes[target.id] + direction) % len(flights)

        order = _projected_order()
        rest = _spacing_cost(order, {h.id for h in pending})
        setup = _setup_cost(order, initial_conflict_ids)
        for _, target, at in reversed(plan):
            flight_heats[target.id].pop(at)
        return plan, rest, setup

    def _append_to_flight(heat, target, insert_at=None):
        placed_heats = flight_heats[target.id]
        if insert_at is None:
            insert_at = _candidate_insert_index(target, heat)
        if insert_at < len(placed_heats):
            tail = placed_heats[insert_at:]
            tail_positions = [tail_heat.flight_position for tail_heat in tail]

            # Vacate the suffix before shifting it. The database enforces
            # unique (flight_id, flight_position), so an in-place 2 -> 3
            # update can collide with the row still occupying position 3.
            # NULL is a transaction-local staging value on both supported
            # engines and the preflight validation above guarantees these
            # positions were present, positive, and unique before mutation.
            for tail_heat in tail:
                tail_heat.flight_position = None
            db.session.flush()

            heat.flight_id = target.id
            heat.flight_position = tail_positions[0]
            for tail_heat, old_position in zip(tail, tail_positions):
                tail_heat.flight_position = old_position + 1
            placed_heats.insert(insert_at, heat)
        else:
            positions = [placed.flight_position for placed in placed_heats]
            heat.flight_id = target.id
            heat.flight_position = max(positions, default=0) + 1
            placed_heats.append(heat)

    for event, heats in event_heat_groups:
        per_event += 1
        skipped_completed += sum(h.status == 'completed' for h in heats)
        pending = [h for h in heats if h.status != 'completed' and h.flight_id is None]
        if not pending:
            continue
        if event.name == "Chokerman's Race":
            for heat in pending:
                _append_to_flight(heat, last_flight)
        else:
            plan, rest, setup = _plan_event(pending, 1)
            if len(pending) > 1 and (setup[0] or rest[1]):
                alternate, other_rest, other_setup = _plan_event(pending, -1)
                if (other_rest <= rest and other_setup <= setup
                        and (other_setup < setup or other_rest < rest)):
                    plan = alternate
            for heat, target, at in plan:
                _append_to_flight(heat, target, at)
            if placement_mode == PLACEMENT_MODE_ROUNDROBIN:
                flight_idx = (flight_list_indexes[pending[-1].flight_id] + 1) % len(flights)
        integrated += len(pending)

    validate_chokerman_closer_invariant(
        tournament,
        flights=flights,
        projected_order=_projected_order(),
    )
    db.session.flush()
    unavoidable_stand_conflicts = [
        conflict for conflict in find_stand_conflicts(_projected_order())
        if _conflict_identity(conflict) not in initial_conflict_ids
    ]
    if commit:
        db.session.commit()
    message = 'College spillover heats integrated into flights.'
    if skipped_completed:
        message += f' {skipped_completed} completed heat(s) left unchanged.'
    if ignored_non_college_event_ids:
        message += (
            f' Ignored {len(ignored_non_college_event_ids)} selected '
            'non-college event ID(s).'
        )
    if unavoidable_stand_conflicts:
        message += (
            f' {len(unavoidable_stand_conflicts)} unavoidable stand conflict(s) '
            'introduced.'
        )
    return _result(
        message,
        integrated_heats=integrated,
        skipped_completed=skipped_completed,
        events=per_event,
        unavoidable_stand_conflicts=unavoidable_stand_conflicts,
    )


@serialize_sqlite_schedule_writer
def integrate_proam_relay_into_final_flight(tournament: Tournament, commit: bool = True) -> dict:
    """
    Place a single pseudo-Heat representing Pro-Am Relay in the final flight.

    Phase 4 of the flight-fixes plan. Pro-Am Relay has no snake-draft heats —
    state lives in Event.event_state / Event.payouts as a JSON blob managed
    by services.proam_relay.ProAmRelay. This function synthesises a single
    Heat row so heat-sheet rendering can show a "PRO-AM RELAY" card in the
    final flight without inventing new rendering plumbing.

    Ordering: the relay is inserted immediately before an existing college
    Chokerman Run 2 suffix. This keeps reruns safe regardless of whether relay
    placement or college spillover runs first while preserving Chokerman as
    the show climax.

    Idempotent: wipes any existing Heat rows for the relay event before
    inserting a fresh pseudo-heat, so repeated calls don't duplicate.

    Args:
        tournament: Tournament to place the relay into.
        commit: When True (default), commit the transaction. When False,
            flush only — used inside the async-chain atomic sequence.

    Returns:
        dict with:
            placed (bool), heat_id (int | None), flight_id (int | None),
            team_count (int), reason (str, only when placed=False).
    """
    from services.proam_relay import ProAmRelay

    relay_event = Event.query.filter_by(
        tournament_id=tournament.id, name='Pro-Am Relay',
    ).first()
    if not relay_event:
        return {'placed': False, 'reason': 'no_relay_event', 'team_count': 0}

    # ProAmRelay.__init__(self, tournament) — takes Tournament, not Event.
    # State is loaded into self.relay_data during __init__ (no public get_state()).
    relay = ProAmRelay(tournament)
    state = relay.relay_data or {}
    teams = state.get('teams') or []
    status = state.get('status')
    # Post-draw states: drawn → in_progress → completed. All of these mean
    # the lottery has been run and real teams exist — the relay still belongs
    # in the show schedule even after results start landing. Only 'not_drawn'
    # (or missing/empty teams) should skip placement.
    if status not in ('drawn', 'in_progress', 'completed') or not teams:
        return {'placed': False, 'reason': 'not_drawn', 'team_count': 0}

    # Lock the stable parent before any flight or heat row. PostgreSQL keeps
    # this lock through the caller's outer transaction when commit=False.
    lock_tournament_schedule(tournament)
    flights = (
        Flight.query
        .filter_by(tournament_id=tournament.id)
        .order_by(Flight.id)
        .with_for_update()
        .all()
    )
    flights.sort(key=lambda flight: (flight.flight_number, flight.id))
    existing_heats = (
        Heat.query.filter_by(event_id=relay_event.id).order_by(Heat.id).all()
    )
    completed_heat = next((heat for heat in existing_heats if heat.status == 'completed'), None)
    if completed_heat is not None:
        # The pseudo-heat is still a heat-sheet record. Re-integrating
        # spillover after the relay ran must not erase its published position.
        return {
            'placed': True,
            'heat_id': completed_heat.id,
            'flight_id': completed_heat.flight_id,
            'team_count': len(teams),
            'preserved_history': True,
        }

    if not flights:
        return {'placed': False, 'reason': 'no_flights', 'team_count': len(teams)}

    flight_indexes = {
        flight.id: index for index, flight in enumerate(flights)
    }
    flighted_heats = Heat.query.filter(
        Heat.flight_id.in_(list(flight_indexes))
    ).all()
    flighted_heats.sort(
        key=lambda heat: (
            flight_indexes[heat.flight_id],
            heat.flight_position is None,
            heat.flight_position if heat.flight_position is not None else 0,
            heat.id,
        )
    )

    nonpending_flights = [flight for flight in flights if flight.status != 'pending']
    if nonpending_flights:
        blocked = ', '.join(
            f'{flight.flight_number} ({flight.status})'
            for flight in nonpending_flights
        )
        raise FlightRebuildSafetyError(
            'Cannot integrate Pro-Am Relay because all flights must be pending; '
            f'blocked flight(s): {blocked}.'
        )

    nonpending_heats = [heat for heat in flighted_heats if heat.status != 'pending']
    if nonpending_heats:
        blocked = ', '.join(
            f'{heat.id} ({heat.status})' for heat in nonpending_heats
        )
        raise FlightRebuildSafetyError(
            'Cannot integrate Pro-Am Relay because all flighted heats must be '
            f'pending; blocked heat(s): {blocked}.'
        )

    # Ignore existing relay rows while validating the underlying show order.
    # This permits a pending relay left after Chokerman by an older build to be
    # repaired, but still rejects any non-relay heat that breaks the closer.
    projected_without_relay = [
        heat for heat in flighted_heats if heat.event_id != relay_event.id
    ]
    validate_chokerman_closer_invariant(
        tournament,
        flights=flights,
        projected_order=projected_without_relay,
    )

    # Idempotency: wipe any existing pending relay Heat rows and assignments.
    existing_heat_ids = [heat.id for heat in existing_heats]
    if existing_heat_ids:
        HeatAssignment.query.filter(
            HeatAssignment.heat_id.in_(existing_heat_ids),
        ).delete(synchronize_session='fetch')
        Heat.query.filter(Heat.id.in_(existing_heat_ids)).delete(
            synchronize_session='fetch',
        )
        db.session.flush()

    last_flight = flights[-1]
    final_flight_heats = [
        heat for heat in projected_without_relay
        if heat.flight_id == last_flight.id
    ]
    insert_index = next(
        (
            index for index, existing_heat in enumerate(final_flight_heats)
            if _is_chokerman_run2_heat(existing_heat)
        ),
        len(final_flight_heats),
    )

    # Clear occupied slots before shifting the suffix. The database enforces
    # unique (flight_id, flight_position), so an in-place 3 -> 4 update can
    # collide with the row still occupying position 4. NULL is intentionally
    # allowed as a transaction-local staging value on both supported engines.
    for placed_heat in final_flight_heats:
        placed_heat.flight_position = None
    db.session.flush()

    heat = Heat(
        event_id=relay_event.id,
        heat_number=1,
        run_number=1,
        flight_id=last_flight.id,
        status='pending',
    )
    # An empty roster, written the same way every other roster in this module
    # is written. Nothing to resolve, so the type argument never reaches a
    # query; it is passed because set_roster's signature asks for it and
    # guessing would be worse than reading it off the event.
    heat.set_roster(relay_event.event_type, [], {})
    db.session.add(heat)

    resequenced_final_flight = list(final_flight_heats)
    resequenced_final_flight.insert(insert_index, heat)
    for position, placed_heat in enumerate(resequenced_final_flight, start=1):
        placed_heat.flight_position = position

    projected_order = [
        placed_heat for placed_heat in projected_without_relay
        if placed_heat.flight_id != last_flight.id
    ]
    projected_order.extend(resequenced_final_flight)
    validate_chokerman_closer_invariant(
        tournament,
        flights=flights,
        projected_order=projected_order,
    )

    if commit:
        db.session.commit()
    else:
        db.session.flush()

    return {
        'placed': True,
        'heat_id': heat.id,
        'flight_id': last_flight.id,
        'team_count': len(teams),
    }


# ---------------------------------------------------------------------------
# FlightBuilder class — thin, testable wrapper around the module functions (#12)
# ---------------------------------------------------------------------------

class FlightBuilder:
    """Object-oriented façade for flight building operations.

    Wraps the module-level functions so callers can:
    - Inject a tournament once and call individual steps cleanly.
    - Subclass or mock for unit testing without touching the DB.

    Example::

        fb = FlightBuilder(tournament)
        fb.build(num_flights=5)
        result = fb.integrate_spillover([101, 102])
    """

    def __init__(self, tournament: Tournament):
        self.tournament = tournament

    def build(self, num_flights: int = None) -> int:
        """Build pro flights. Returns number of flights created."""
        logger.info('FlightBuilder.build tournament_id=%s num_flights=%s',
                    self.tournament.id, num_flights)
        return build_pro_flights(self.tournament, num_flights=num_flights)

    def integrate_spillover(self, saturday_college_event_ids: list[int]) -> dict:
        """Integrate college spillover heats into existing Saturday flights."""
        logger.info('FlightBuilder.integrate_spillover tournament_id=%s events=%s',
                    self.tournament.id, saturday_college_event_ids)
        return integrate_college_spillover_into_flights(
            self.tournament, saturday_college_event_ids
        )

    def spacing(self, event) -> tuple[int, int]:
        """Return (min_spacing, target_spacing) for the given event's stand type."""
        return _get_spacing(event)

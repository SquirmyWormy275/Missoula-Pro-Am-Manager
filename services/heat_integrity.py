"""Read-only field checks for saved heats, including edits and legacy imports."""
from collections import Counter, defaultdict

import config
from services.gear_sharing import event_gear_conflicts, heat_gear_conflicts, normalize_person_name
from services.heat_generator import (
    LH_SPRINGBOARD_STAND,
    _get_partner_name_for_event,
    _is_stock_saw,
    heat_stand_capacity,
)
from services.saw_block_assignment import BLOCK_A, BLOCK_B
from services.schedule_builder import get_friday_ordered_heats, get_saturday_ordered_heats


def _hand_blocks(tournament):
    """Compute expected blocks independently of the saved stand numbers."""
    result = {}
    for ordered in (get_friday_ordered_heats, get_saturday_ordered_heats):
        saw_heats = (h for h in ordered(tournament) if h.event.stand_type == 'saw_hand')
        for i, heat in enumerate(saw_heats):
            result[heat.id] = (BLOCK_A, BLOCK_B)[i % 2]
    return result


def _stand_problem(heat, by_id, blocks):
    event = heat.event
    kind = event.stand_type
    is_stock = _is_stock_saw(event)
    if not is_stock and kind not in {
        'saw_hand', 'hot_saw', 'springboard', 'speed_climb', 'obstacle_pole', 'chokerman',
        'underhand', 'standing_block', 'cookie_stack',
    }:
        return None
    ids = heat.get_competitors()
    stands = heat.get_stand_assignments()
    if len(stands) != len(ids):
        return 'An entrant has no assigned stand.'
    counts = Counter(stands.values())
    if any(n != (2 if event.is_partnered else 1) for n in counts.values()):
        return 'Each stand needs exactly one entrant or one complete pair.'
    if len(counts) > heat_stand_capacity(event):
        return 'The heat exceeds the available stand count.'
    if is_stock:
        if not set(counts).issubset(config.STOCK_SAW_STANDS):
            return 'Use Stock Saw stands 1 and 2.'
    elif kind == 'saw_hand':
        block = blocks.get(heat.id)
        if block and not set(counts).issubset(block):
            return f'This hand-saw heat belongs on stands {block[0]}–{block[-1]}.'
        if not any(set(counts).issubset(group) for group in (BLOCK_A, BLOCK_B)):
            return 'The heat mixes the two hand-saw blocks.'
        if event.is_partnered:
            for cid in ids:
                mate = next(c for c in ids if c != cid and stands[str(c)] == stands[str(cid)])
                if cid not in by_id or mate not in by_id or normalize_person_name(
                    _get_partner_name_for_event(by_id[cid], event)
                ) != normalize_person_name(by_id[mate].name):
                    return 'Check the confirmed pair on this saw stand.'
    else:
        if any(n < 1 or n > heat_stand_capacity(event) for n in counts):
            return 'A stand is outside the configured range.'
        if kind == 'springboard' and any(
            getattr(by_id.get(cid), 'is_left_handed_springboard', False)
            and stands[str(cid)] != LH_SPRINGBOARD_STAND for cid in ids
        ):
            return 'A left-handed cutter needs the stand 4 dummy.'
    return None


def saved_heat_problems(tournament, saved_heats, divisions):
    """Validate unfinished heats without changing standings or completed history."""
    by_event = defaultdict(list)
    for heat in saved_heats:
        by_event[heat.event_id].append(heat)
    problems = []
    blocks = None
    for events, roster in divisions:
        by_id = {p.id: p for p in roster}
        for event in events:
            heats = by_event.get(event.id, [])
            if not heats or event.scoring_type == 'bracket' or event.has_prelims:
                continue
            if blocks is None and event.stand_type == 'saw_hand':
                blocks = _hand_blocks(tournament)
            conflicts = event_gear_conflicts(event, roster, events)
            # Before either run starts, the same athletes must appear in
            # matching heats. A later scratch can legitimately change Run 2
            # while Run 1 remains a permanent record.
            compare_runs = event.requires_dual_runs and all(h.status == 'pending' for h in heats)
            run_heats = {(h.run_number, h.heat_number): h for h in heats} if compare_runs else {}
            first_run = {}
            next_solo = {}
            for heat in heats:
                if heat.run_number == 1 and event.requires_dual_runs:
                    first_run.update(heat.get_stand_assignments())
                ids = heat.get_competitors()
                solo_mismatch = False
                if _is_stock_saw(event) and len(ids) == 1:
                    first, second = config.STOCK_SAW_STANDS
                    expected = next_solo.get(heat.run_number, first)
                    actual = heat.get_stand_assignments().get(str(ids[0]))
                    solo_mismatch = actual != expected
                    # A legacy solo still used a turn in that run's rotation.
                    historical = heat.status == 'completed' and actual in (first, second)
                    last = actual if historical else expected
                    next_solo[heat.run_number] = second if last == first else first
                if heat.status == 'completed' or not ids:
                    continue
                reason = _stand_problem(heat, by_id, blocks)
                if not reason and solo_mismatch:
                    reason = 'Alternate the solo Stock Saw heats between stands 1 and 2.'

                if not reason and compare_runs:
                    other = run_heats.get((3 - heat.run_number, heat.heat_number))
                    if other is None or set(other.get_competitors()) != set(ids):
                        reason = 'Both pending runs need the same entrants in each matching heat.'
                if not reason and event.requires_dual_runs and heat.run_number == 2 and any(
                    first_run.get(cid) == stand for cid, stand in heat.get_stand_assignments().items()
                ):
                    reason = 'A competitor repeats the same course on both runs.'
                shared = next(heat_gear_conflicts(heat, conflicts), None)
                if shared:
                    left, right = shared
                    reason = f'{by_id[left].name} and {by_id[right].name} share equipment.'
                if reason:
                    problems.append({
                        'event_id': event.id, 'heat_id': heat.id,
                        'detail': f'{event.display_name}, run {heat.run_number}, heat {heat.heat_number}. {reason}',
                    })
    return problems

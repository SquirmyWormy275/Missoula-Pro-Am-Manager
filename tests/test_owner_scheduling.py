"""Examples from Alex's event and gear notes, checked against saved rosters.

The assertions describe the field, independently of the application's stand
configuration. Run on SQLite or use PROAM_UNIT_PG=1 with the test database.
"""
from collections import Counter
from uuid import uuid4

import pytest

from models import Flight, Heat
from models.pro_event_rank import ProEventRank
from models.user import User
from services.heat_generator import generate_event_heats
from services.saw_block_assignment import assign_saw_blocks
from services.schedule_generation import generate_tournament_schedule_artifacts
from tests.test_heat_gen_integration import (
    _all_heats_for_event,
    _make_college,
    _make_event,
    _make_pro,
    _make_team,
    _make_tournament,
)


@pytest.fixture
def admin_user(db_session):
    # Successful edit routes commit the session, including this test judge.
    judge = User(username=f'field_{uuid4().hex}', role='admin')
    judge.set_password('synthetic-test-password')
    db_session.add(judge)
    db_session.flush()
    return judge


def _field(session, *, division='pro', name='Single Buck', stand='saw_hand',
           count=8, capacity=8, ranked=None, left=(), slow=(), gear=None):
    tournament = _make_tournament(session)
    event = _make_event(session, tournament, name, division, stand_type=stand, max_stands=capacity)
    team = _make_team(session, tournament) if division == 'college' else None
    entrants = []
    for number in range(1, count + 1):
        options = dict(name=f'Cutter {number:02d}', event_ids=[event.id])
        if gear and number in gear:
            options['gear_sharing'] = {str(event.id): gear[number]}
        if team:
            person = _make_college(session, tournament, team, **options)
        else:
            person = _make_pro(
                session, tournament, **options, is_left_handed=number in left,
                slow_heat=number in slow,
            )
        if ranked:
            # Reverse registration order so an accidental id sort fails.
            session.add(ProEventRank(
                tournament_id=tournament.id, competitor_id=person.id,
                event_category=ranked, rank=count + 1 - number,
            ))
        entrants.append(person)
    session.flush()
    generate_event_heats(event)
    assign_saw_blocks(tournament, commit=False)
    session.commit()
    session.expire_all()
    return tournament, event, entrants, _all_heats_for_event(event.id)


def _rosters(heats):
    return [(h.get_competitors(), h.get_stand_assignments()) for h in heats]


def _post_move(client, event, source, target, person, *, drag=False):
    prefix = f'/scheduling/{event.tournament_id}'
    if drag:
        return client.post(
            f'{prefix}/heats/{source.id}/drag-move',
            json={'competitor_ids': [person.id], 'target_heat_id': target.id},
        )
    return client.post(
        f'{prefix}/event/{event.id}/move-competitor',
        data={'competitor_id': person.id, 'from_heat_id': source.id, 'to_heat_id': target.id},
    )


@pytest.mark.parametrize('division', ['college', 'pro'])
@pytest.mark.parametrize('count,capacity,expected', [
    (5, 2, [[1, 2], [1, 2], [1]]),
    (4, 8, [[1, 2], [1, 2]]),
    (5, 1, [[1], [2], [1], [2], [1]]),
])
def test_stock_saw_uses_owner_stands(db_session, division, count, capacity, expected):
    _, _, people, heats = _field(
        db_session, division=division, name='Stock Saw', stand='stock_saw',
        count=count, capacity=capacity,
    )
    assert [sorted(h.get_stand_assignments().values()) for h in heats] == expected
    assert Counter(c for h in heats for c in h.get_competitors()) == Counter(p.id for p in people)


@pytest.mark.parametrize('name,stand,category,capacity,size', [
    ('Springboard', 'springboard', 'springboard', 4, 4),
    ('Pro 1-Board', 'springboard', 'pro_1board', 4, 4),
    ('3-Board Jigger', 'springboard', '3board_jigger', 4, 4),
    ('Underhand', 'underhand', 'underhand', 5, 5),
    ('Standing Block', 'standing_block', 'standing_block', 5, 5),
    ('Single Buck', 'saw_hand', 'singlebuck', 8, 4),
    ('Obstacle Pole', 'obstacle_pole', 'obstacle_pole', 2, 2),
])
def test_ranks_group_nearby_abilities_without_manual_slow_flags(
        db_session, name, stand, category, capacity, size):
    _, _, people, heats = _field(
        db_session, name=name, stand=stand, count=size * 3, capacity=capacity, ranked=category,
    )
    ranks = {p.id: rank for rank, p in enumerate(reversed(people), 1)}
    assert [sorted(ranks[c] for c in h.get_competitors()) for h in heats] == [
        list(range(start, start + size)) for start in range(1, size * 3 + 1, size)
    ]


def test_jack_and_jill_uses_its_own_ranks_and_keeps_saw_partners_together(db_session):
    tournament = _make_tournament(db_session)
    event = _make_event(
        db_session, tournament, 'Jack & Jill Sawing', gender=None, stand_type='saw_hand',
        max_stands=8, is_partnered=True, partner_gender_requirement='mixed',
    )
    pairs = []
    for i in range(8):
        names = (f'Jack {i}', f'Jill {i}')
        pair = []
        for j, gender in enumerate(('M', 'F')):
            person = _make_pro(
                db_session, tournament, names[j], gender=gender, event_ids=[event.id],
                partners={str(event.id): names[1-j]},
            )
            pair.append(person.id)
            for category, rank in [('doublebuck', i+1), ('jack_jill', 8-i)]:
                db_session.add(ProEventRank(
                    tournament_id=tournament.id, competitor_id=person.id,
                    event_category=category, rank=rank,
                ))
        pairs.append(pair)
    db_session.flush()
    generate_event_heats(event)
    assign_saw_blocks(tournament, commit=False)
    heats = _all_heats_for_event(event.id)
    assert len(heats) == 2
    for i, heat in enumerate(heats):
        group = pairs[4:] if i == 0 else pairs[:4]
        seats = heat.get_stand_assignments()
        assert set(heat.get_competitors()) == {cid for pair in group for cid in pair}
        assert set(seats.values()) == set(range(4*i+1, 4*i+5))
        assert all(seats[str(a)] == seats[str(b)] for a, b in group)


def test_slow_heat_respects_shared_gear_and_only_one_left_dummy(db_session):
    _, _, people, heats = _field(
        db_session, name='Springboard', stand='springboard', count=12, capacity=4,
        ranked='springboard', slow=(1, 2, 3, 4), left=(1, 2, 7),
        gear={3: 'Cutter 04'},
    )
    assert Counter(c for h in heats for c in h.get_competitors()) == Counter(p.id for p in people)
    left = {people[i-1].id for i in (1, 2, 7)}
    for h in heats:
        ids = set(h.get_competitors())
        assert len(ids & left) <= 1
        assert not {people[2].id, people[3].id} <= ids
        assert all(h.get_stand_assignments()[str(cid)] == 4 for cid in ids & left)
    assert {p.id for p in people[:4]} <= {cid for h in heats[-2:] for cid in h.get_competitors()}


@pytest.mark.parametrize('division', ['college', 'pro'])
@pytest.mark.parametrize('drag', [False, True])
def test_edit_cannot_reunite_saw_sharers(db_session, auth_client, division, drag):
    _, event, people, heats = _field(
        db_session, division=division, count=4, gear={1: 'Cutter 02'},
    )
    assert len(heats) == 2
    source, target = [next(h for h in heats if p.id in h.get_competitors()) for p in people[:2]]
    assert source != target
    before = _rosters(heats)
    response = _post_move(auth_client, event, source, target, people[0], drag=drag)
    if drag:
        assert response.status_code == 409
        assert response.json['code'] == 'gear_conflict'
    else:
        assert response.status_code == 302
    db_session.expire_all()
    assert _rosters(heats) == before


@pytest.mark.parametrize('drag', [False, True])
def test_four_active_saw_stands_are_full(db_session, auth_client, drag):
    _, event, people, heats = _field(db_session, division='college')
    before = _rosters(heats)
    response = _post_move(auth_client, event, *heats, people[0], drag=drag)
    if drag:
        assert response.status_code == 409
        assert response.json['code'] == 'target_full'
    db_session.expire_all()
    assert _rosters(heats) == before


def test_manual_move_keeps_second_saw_block(db_session, auth_client):
    _, event, people, heats = _field(db_session, division='college', count=6)
    response = _post_move(auth_client, event, *heats, people[0])
    assert response.status_code == 302
    db_session.expire_all()
    assert people[0].id in heats[1].get_competitors()
    assert sorted(heats[1].get_stand_assignments().values()) == [5, 6, 7, 8]


@pytest.mark.parametrize('drag', [False, True])
def test_edits_cannot_double_book_the_left_dummy(db_session, auth_client, drag):
    _, event, people, heats = _field(
        db_session, name='Springboard', stand='springboard', capacity=4, count=6, left=(1, 2),
    )
    before = _rosters(heats)
    response = _post_move(auth_client, event, *heats, people[0], drag=drag)
    if drag:
        assert response.status_code == 409
    db_session.expire_all()
    assert _rosters(heats) == before


@pytest.mark.parametrize('division', ['college', 'pro'])
@pytest.mark.parametrize('conflict', [False, True])
def test_late_add_respects_gear_and_active_saw_block(db_session, auth_client, division, conflict):
    tournament, event, people, heats = _field(db_session, division=division, count=6)
    target = heats[1]
    resident = next(p for p in people if p.id in target.get_competitors())
    opts = dict(name='Late entrant', event_ids=[event.id],
                gear_sharing={str(event.id): resident.name} if conflict else {})
    if division == 'pro':
        late = _make_pro(db_session, tournament, **opts)
    else:
        late = _make_college(db_session, tournament, resident.team, **opts)
    db_session.commit()
    before = _rosters(heats)
    response = auth_client.post(
        f'/scheduling/{tournament.id}/event/{event.id}/add-to-heat',
        data={'heat_id': target.id, 'competitor_id': late.id},
    )
    assert response.status_code == 302
    db_session.expire_all()
    if conflict:
        assert _rosters(heats) == before
    else:
        assert late.id in target.get_competitors()
        assert sorted(target.get_stand_assignments().values()) == [5, 6, 7, 8]


def test_empty_destination_in_dual_run_still_switches_course(db_session, auth_client):
    t = _make_tournament(db_session)
    team = _make_team(db_session, t)
    e = _make_event(db_session, t, 'Obstacle Pole', event_type='college',
                    stand_type='obstacle_pole', max_stands=2, requires_dual_runs=True)
    p = _make_college(db_session, t, team, 'Test Runner', event_ids=[e.id])
    generate_event_heats(e)
    for run in (1, 2):
        db_session.add(Heat(event_id=e.id, heat_number=2, run_number=run))
    db_session.commit()
    runs = [_all_heats_for_event(e.id, number) for number in (1, 2)]
    response = _post_move(auth_client, e, *runs[0], p)
    assert response.status_code == 302
    db_session.expire_all()
    assert [run[1].get_stand_assignments()[str(p.id)] for run in runs] == [1, 2]


@pytest.mark.parametrize('count,flights', [(1, 4), (9, 4), (10, 4), (17, 5)])
def test_uneven_flight_sizing_has_no_empty_flights(db_session, count, flights):
    t = _make_tournament(db_session)
    e = _make_event(db_session, t, 'Underhand', stand_type='underhand', max_stands=1)
    for i in range(count):
        _make_pro(db_session, t, f'Starter {i:02d}', event_ids=[e.id])
    db_session.commit()
    generate_tournament_schedule_artifacts(t.id, flight_sizing={
        'flight_sizing_mode': 'count', 'num_flights': flights,
    })
    actual = Flight.query.filter_by(tournament_id=t.id).order_by(Flight.flight_number).all()
    blocks = [f.get_heats_ordered() for f in actual]
    assert [h.heat_number for block in blocks for h in block] == list(range(1, count+1))
    assert len(blocks) == min(flights, max(1, (count+1)//2))
    assert all(blocks)


@pytest.mark.parametrize('name', ['Underhand Hard Hit', 'Standing Block Hard Hit'])
def test_hard_hit_setup_rewards_fewest_cuts_then_fastest_time(db_session, name):
    import config
    from routes.scheduling.events import _upsert_event
    from services.scoring_engine import calculate_positions

    t = _make_tournament(db_session)
    team = _make_team(db_session, t)
    setup = next(row for row in config.COLLEGE_CLOSED_EVENTS if row['name'] == name)
    e = _upsert_event(t, setup, 'college', 'M', False)
    db_session.flush()
    people = [
        _make_college(db_session, t, team, f'Cutter {i}', event_ids=[e.id]) for i in range(3)
    ]
    generate_event_heats(e)
    rows = [e.results.filter_by(competitor_id=p.id).one() for p in people]
    for row, hits, time in zip(rows, (9, 14, 9), (41.0, 22.0, 39.0)):
        row.status, row.result_value, row.tiebreak_value = 'completed', hits, time
    db_session.flush()
    calculate_positions(e)
    db_session.flush()
    assert [row.final_position for row in rows] == [2, 3, 1]
    assert [row.points_awarded for row in rows] == [7, 5, 10]


def test_setup_does_not_reinterpret_historical_hard_hit_results(db_session):
    import config
    from routes.scheduling.events import _upsert_event

    t = _make_tournament(db_session)
    team = _make_team(db_session, t)
    setup = next(row for row in config.COLLEGE_CLOSED_EVENTS if row['name'] == 'Underhand Hard Hit')
    e = _upsert_event(t, setup, 'college', 'M', False)
    db_session.flush()
    c = _make_college(db_session, t, team, 'Prior result', event_ids=[e.id])
    generate_event_heats(e)
    row = e.results.filter_by(competitor_id=c.id).one()
    e.scoring_order = 'highest_wins'
    row.status, row.result_value, row.final_position = 'completed', 14, 1
    db_session.flush()
    _upsert_event(t, setup, 'college', 'M', False)
    assert (e.scoring_order, row.result_value, row.final_position) == ('highest_wins', 14, 1)


@pytest.mark.parametrize('division,stand,name', [
    ('pro', 'hot_saw', 'Hot Saw'),
    ('pro', 'cookie_stack', 'Cookie Stack'),
    ('pro', 'obstacle_pole', 'Obstacle Pole'),
    ('pro', 'saw_hand', 'Single Buck'),
    ('college', 'saw_hand', 'Single Buck'),
    ('college', 'underhand', 'Underhand Speed'),
])
@pytest.mark.parametrize('gear', [
    {2: 'Cutter 01', 3: 'Cutter 01'},
    {1: 'partners:Cutter 02|Cutter 03'},
    {1: 'group:Saw-A', 2: 'group:saw-a', 3: 'group:Saw-A'},
])
def test_three_users_of_one_item_need_three_distinct_heats(
        db_session, division, stand, name, gear):
    _, _, people, heats = _field(
        db_session, division=division, name=name, stand=stand, count=4,
        capacity=2 if stand == 'obstacle_pole' else 4, gear=gear,
    )
    sharing = {p.id for p in people[:3]}
    assert Counter(c for h in heats for c in h.get_competitors()) == Counter(p.id for p in people)
    assert all(len(sharing.intersection(h.get_competitors())) <= 1 for h in heats)


def test_two_different_school_saws_can_run_together(db_session):
    _, _, people, heats = _field(
        db_session, division='college', count=4,
        gear={1: 'group:red', 2: 'group:red', 3: 'group:blue', 4: 'group:blue'},
    )
    assert len(heats) == 2
    for heat in heats:
        assert len(heat.get_competitors()) == 2
        assert len({people[0].id, people[1].id}.intersection(heat.get_competitors())) == 1


@pytest.mark.parametrize('division', ['college', 'pro'])
@pytest.mark.parametrize('failure', [True, False])
def test_event_reorder_moves_stands_in_the_same_transaction(
        db_session, auth_client, monkeypatch, division, failure):
    from services import saw_block_assignment

    t, first, people, initial = _field(db_session, division=division, count=1)
    other = _make_event(db_session, t, 'Second hand saw', division, stand_type='saw_hand')
    if division == 'pro':
        _make_pro(db_session, t, 'New entrant', event_ids=[other.id])
    else:
        _make_college(db_session, t, people[0].team, 'New entrant', event_ids=[other.id])
    generate_event_heats(other)
    day = 'friday' if division == 'college' else 'saturday'
    key = f'{day}_event_order'
    t.set_schedule_config({key: [first.id, other.id]})
    assign_saw_blocks(t, commit=False)
    db_session.commit()
    both = initial + _all_heats_for_event(other.id)
    before = _rosters(both)
    assert [list(h.get_stand_assignments().values()) for h in both] == [[1], [5]]

    if failure:
        def fail(*args, **kwargs):
            raise RuntimeError('forced stand reassignment failure')
        monkeypatch.setattr(saw_block_assignment, 'assign_saw_blocks', fail)

    response = auth_client.post(
        f'/scheduling/{t.id}/events/reorder-{day}', json={'event_ids': [other.id, first.id]},
    )
    db_session.expire_all()
    if failure:
        assert response.status_code == 409
        assert t.get_schedule_config()[key] == [first.id, other.id]
        assert _rosters(both) == before
    else:
        assert response.status_code == 200
        assert t.get_schedule_config()[key] == [other.id, first.id]
        assert [list(h.get_stand_assignments().values()) for h in both] == [[5], [1]]


@pytest.mark.parametrize('bulk', [True, False])
def test_flight_order_failure_preserves_positions_and_stands(
        db_session, auth_client, monkeypatch, bulk):
    from services import saw_block_assignment

    t, e, _, heats = _field(db_session, count=1)
    other = _make_event(db_session, t, 'Second hand saw', stand_type='saw_hand')
    _make_pro(db_session, t, 'Second entrant', event_ids=[other.id])
    generate_event_heats(other)
    heats += _all_heats_for_event(other.id)
    flight = Flight(tournament_id=t.id, flight_number=1, status='pending')
    db_session.add(flight)
    db_session.flush()
    for i, heat in enumerate(heats, 1):
        heat.flight_id, heat.flight_position = flight.id, i
    assign_saw_blocks(t, commit=False)
    db_session.commit()
    before = _rosters(heats)
    ordered_ids = [h.id for h in heats]
    assert flight.get_heats_ordered()[0].event_id == e.id

    def fail(*args, **kwargs):
        raise RuntimeError('forced stand reassignment failure')
    monkeypatch.setattr(saw_block_assignment, 'assign_saw_blocks', fail)
    payload = dict(flight_id=flight.id, expected_heat_ids=ordered_ids, heat_ids=ordered_ids[::-1])
    path = 'bulk-reorder' if bulk else f'{flight.id}/reorder'
    response = auth_client.post(
        f'/scheduling/{t.id}/flights/{path}', json={'flights': [payload]} if bulk else payload,
    )
    db_session.expire_all()
    assert response.status_code == 409
    assert response.get_json()['code'] == 'stand_conflict'
    assert [h.id for h in flight.get_heats_ordered()] == ordered_ids
    assert _rosters(heats) == before


def test_gear_report_finds_two_borrowers_and_sync_uses_correct_block(db_session):
    import json

    from services.gear_sharing import build_gear_report, fix_heat_gear_conflicts

    t, e, people, heats = _field(db_session, count=6)
    by_id = {person.id: person for person in people}
    first, second = [by_id[cid] for cid in heats[0].get_competitors()[:2]]
    owner = _make_pro(db_session, t, 'Saw lender', event_ids=[])
    for borrower in (first, second):
        borrower.gear_sharing = json.dumps({str(e.id): owner.name})
    db_session.flush()
    assert build_gear_report(t)['stats']['conflicts'] == 1
    assert fix_heat_gear_conflicts(t) == {'fixed': 1, 'failed': []}
    db_session.commit()
    db_session.expire_all()
    assert build_gear_report(t)['stats']['conflicts'] == 0
    assert sorted(heats[1].get_stand_assignments().values()) == [5, 6, 7, 8]
    assert all(len({first.id, second.id}.intersection(h.get_competitors())) == 1 for h in heats)


@pytest.mark.parametrize('own_saw', [False, True])
def test_gear_sync_moves_a_whole_double_buck_pair(db_session, own_saw):
    import json

    from services.gear_sharing import build_gear_report, fix_heat_gear_conflicts

    t = _make_tournament(db_session)
    e = _make_event(
        db_session, t, 'Double Buck', stand_type='saw_hand', is_partnered=True,
        max_stands=2, partner_gender_requirement='same',
    )
    by_id = {}
    for i in range(3):
        for j in (0, 1):
            p = _make_pro(
                db_session, t, f'Sawyer {i}-{j}', event_ids=[e.id],
                partners={str(e.id): f'Sawyer {i}-{1-j}'},
            )
            by_id[p.id] = p
    generate_event_heats(e)
    assign_saw_blocks(t, commit=False)
    heats = _all_heats_for_event(e.id)
    assert len(heats) == 2
    units = []
    for h in heats:
        mapping = h.get_stand_assignments()
        for stand in sorted(set(mapping.values())):
            units.append({int(k) for k, v in mapping.items() if v == stand})
    assert all(len(pair) == 2 for pair in units)
    left, right = [min(pair) for pair in units[:2]]
    by_id[left].gear_sharing = json.dumps({str(e.id): by_id[right].name})
    e.max_stands = 4
    if own_saw:
        for cid in units[-1]:
            by_id[cid].gear_sharing = json.dumps({str(e.id): 'group:their-own-saw'})
    db_session.flush()
    assert build_gear_report(t)['stats']['conflicts'] == 1
    assert fix_heat_gear_conflicts(t) == {'fixed': 1, 'failed': []}
    db_session.commit()
    db_session.expire_all()
    assert build_gear_report(t)['stats']['conflicts'] == 0
    assert Counter(cid for h in heats for cid in h.get_competitors()) == Counter(by_id.keys())
    for pair in units:
        in_heat = [h for h in heats if pair.issubset(h.get_competitors())]
        assert len(in_heat) == 1
        assert len({in_heat[0].get_stand_assignments()[str(c)] for c in pair}) == 1
    assert all(len(set(h.get_competitors()) & {left, right}) == 1 for h in heats)


@pytest.mark.parametrize('division', ['college', 'pro'])
@pytest.mark.parametrize('undo', [False, True])
def test_stand_failure_rolls_back_scratch_or_undo(
        db_session, admin_user, monkeypatch, division, undo):
    from services import heat_generator
    from services.scratch_cascade import (
        ScratchCascadeConflict,
        compute_scratch_effects,
        execute_cascade,
        reverse_cascade,
    )
    t, _, people, heats = _field(
        db_session, division=division, name='Stock Saw', stand='stock_saw', count=4, capacity=2,
    )
    person = people[0]
    effects = compute_scratch_effects(person, t)
    if undo:
        result = execute_cascade(person, effects, admin_user.id, t)
        db_session.commit()
        assert person.status == 'scratched'
    before = _rosters(heats)

    def fail(*args, **kwargs):
        raise ValueError('forced stand failure')
    monkeypatch.setattr(heat_generator, 'rebalance_stock_saw_solo_stands', fail)
    with pytest.raises((ValueError, ScratchCascadeConflict)):
        if undo:
            reverse_cascade(
                person.id, admin_user.id, t, competitor_type=division,
                expected_undo_token=result['undo_token'],
            )
        else:
            execute_cascade(person, effects, admin_user.id, t)
    db_session.expire_all()
    assert person.status == ('scratched' if undo else 'active')
    assert _rosters(heats) == before


@pytest.mark.parametrize('problem', ['legacy_stock', 'duplicate', 'missing', 'left', 'mixed', 'stale', 'gear'])
def test_preflight_reports_bad_pending_stands_without_touching_history(db_session, problem):
    import json

    from services.preflight import build_preflight_report

    kwargs = {}
    if problem in ('legacy_stock', 'duplicate'):
        kwargs = dict(name='Stock Saw', stand='stock_saw', capacity=2)
    if problem == 'left':
        kwargs = dict(name='Springboard', stand='springboard', left=(1,), capacity=4)
    t, _, people, heats = _field(db_session, count=4, **kwargs)
    heat = heats[0]
    ids = heat.get_competitors()
    if problem == 'gear':
        roster = {p.id: p for p in people}
        roster[ids[0]].gear_sharing = json.dumps({str(heat.event_id): roster[ids[1]].name})
    else:
        stands = heat.get_stand_assignments()
        if problem == 'legacy_stock':
            stands = {str(cid): 7+i for i, cid in enumerate(ids)}
        if problem == 'duplicate':
            stands = {str(cid): 1 for cid in ids}
        if problem == 'missing':
            stands.pop(str(ids[0]))
        if problem == 'left':
            stands = {key: {1: 4, 4: 1}.get(n, n) for key, n in stands.items()}
        if problem == 'mixed':
            stands[str(ids[0])] = 5
        if problem == 'stale':
            stands = {key: n+4 for key, n in stands.items()}
        heat.set_roster('pro', ids, stands)
    db_session.flush()
    before = _rosters(heats)
    report = build_preflight_report(t)
    assert not report['pre_generation_blocking']
    assert 'invalid_heat_layout' in {issue['code'] for issue in report['post_generation_blocking']}
    heat.status = 'completed'
    db_session.flush()
    assert not build_preflight_report(t)['post_generation_blocking']
    assert _rosters(heats) == before


def test_corrupted_stands_roll_back_the_full_build(db_session, monkeypatch):
    from services import saw_block_assignment
    from services.schedule_generation import ScheduleReadinessError

    t, event, _, heats = _field(db_session, count=6)
    before = _rosters(heats)
    original = saw_block_assignment.assign_saw_blocks

    def corrupt(tournament, **kwargs):
        result = original(tournament, **kwargs)
        h = _all_heats_for_event(event.id)[0]
        h.set_roster('pro', h.get_competitors(), {str(c): 1 for c in h.get_competitors()})
        db_session.flush()
        return result

    monkeypatch.setattr(saw_block_assignment, 'assign_saw_blocks', corrupt)
    with pytest.raises(ScheduleReadinessError):
        generate_tournament_schedule_artifacts(t.id)
    db_session.expire_all()
    assert _rosters(_all_heats_for_event(event.id)) == before
    assert Flight.query.filter_by(tournament_id=t.id).count() == 0


@pytest.mark.parametrize('division', ['college', 'pro'])
def test_stock_saw_judge_sheet_displays_stands_one_and_two(db_session, auth_client, division):
    import re
    t, _, _, _ = _field(
        db_session, division=division, name='Stock Saw', stand='stock_saw', capacity=2, count=5,
    )
    response = auth_client.get(f'/scheduling/{t.id}/heat-sheets')
    assert response.status_code == 200
    seats = re.findall(r'<td class="td-stand stand-\d+">(\d+)</td>', response.get_data(as_text=True))
    # The template emits a separate screen grid and a CSS print grid.
    assert len(seats) == 10
    assert Counter(seats[:5]) == Counter(seats[5:]) == {'1': 3, '2': 2}


@pytest.mark.parametrize('name,stand', [
    ('Speed Climb', 'speed_climb'), ("Chokerman's Race", 'chokerman'), ('Obstacle Pole', 'obstacle_pole'),
])
@pytest.mark.parametrize('capacity', [1, 2, 8])
def test_college_dual_course_switch_or_block_when_one_course_configured(
        db_session, name, stand, capacity):
    t = _make_tournament(db_session)
    team = _make_team(db_session, t)
    event = _make_event(
        db_session, t, name, 'college', stand_type=stand, max_stands=capacity, requires_dual_runs=True,
    )
    for i in range(5):
        _make_college(db_session, t, team, f'Runner {i}', event_ids=[event.id])
    if capacity == 1:
        with pytest.raises(ValueError, match='two courses'):
            generate_event_heats(event)
        assert _all_heats_for_event(event.id) == []
        return
    generate_event_heats(event)
    one, two = [[h.get_stand_assignments() for h in _all_heats_for_event(event.id, n)] for n in (1, 2)]
    assert len(one) == len(two) == 3
    assert two == [{cid: 3-course for cid, course in heat.items()} for heat in one]


def test_entered_rankings_flow_through_the_judges_screen_to_heats(db_session, auth_client):
    t = _make_tournament(db_session)
    event = _make_event(db_session, t, 'Springboard', stand_type='springboard', max_stands=4)
    people = [_make_pro(db_session, t, f'Sawyer {i:02d}', event_ids=[event.id]) for i in range(12)]
    db_session.commit()
    sequence = [people[i].id for i in (6, 1, 8, 9, 2, 4, 10, 7, 0, 3, 11, 5)]
    response = auth_client.post(
        f'/scheduling/{t.id}/pro/ability-rankings',
        data={'order_springboard_M': ','.join(map(str, sequence))},
    )
    assert response.status_code == 302
    response = auth_client.post(f'/scheduling/{t.id}/event/{event.id}/generate-heats')
    assert response.status_code == 302
    db_session.expire_all()
    assert [set(h.get_competitors()) for h in _all_heats_for_event(event.id)] == [
        set(sequence[start:start+4]) for start in (0, 4, 8)
    ]


def test_audit_distinguishes_college_and_pro_ids(db_session):
    from services.flight_builder import build_flight_audit_report, validate_competitor_spacing
    from tests.test_flight_builder_integration import _make_flight, _make_heat, _place_heat

    t = _make_tournament(db_session)
    pro = _make_event(db_session, t, 'Underhand')
    college = _make_event(db_session, t, 'Underhand Speed', 'college')
    f = _make_flight(db_session, t, 1)
    a = _place_heat(_make_heat(db_session, pro, 1, [900001]), f, 1)
    b = _place_heat(_make_heat(db_session, college, 1, [900001]), f, 2)
    db_session.flush()
    assert a.assignments[0].uid != b.assignments[0].uid
    report = build_flight_audit_report(t)
    assert report['spacing_violations'] == []
    assert report['gear_adjacency_warnings'] == []
    assert validate_competitor_spacing(t)['valid']


@pytest.mark.parametrize('mode', ['roundrobin', 'cluster'])
def test_spillover_cannot_wrap_later_heats_to_an_earlier_flight(db_session, mode):
    from services.flight_builder import integrate_college_spillover_into_flights
    from tests.test_flight_builder_integration import _make_flight

    t = _make_tournament(db_session)
    event = _make_event(db_session, t, 'Underhand Speed', 'college', max_stands=1)
    team = _make_team(db_session, t)
    for i in range(7):
        _make_college(db_session, t, team, f'New competitor {i}', event_ids=[event.id])
    generate_event_heats(event)
    flights = [_make_flight(db_session, t, number) for number in range(1, 4)]
    integrate_college_spillover_into_flights(t, college_event_ids=[event.id], placement_mode=mode)
    db_session.flush()
    assert [h.heat_number for f in flights for h in f.get_heats_ordered()] == list(range(1, 8))


def test_preflight_catches_an_inverted_final_sequence(db_session):
    from services.preflight import build_preflight_report
    from tests.test_flight_builder_integration import _make_flight, _place_heat

    t, _, _, heats = _field(db_session)
    flight = _make_flight(db_session, t, 1)
    for n, h in enumerate(reversed(heats), 1):
        _place_heat(h, flight, n)
    db_session.flush()
    assign_saw_blocks(t, commit=False)
    report = build_preflight_report(t)
    assert 'invalid_event_sequence' in {item['code'] for item in report['post_generation_blocking']}


def test_judge_sheet_names_the_climbing_poles(db_session, auth_client):
    t = _make_tournament(db_session)
    event = _make_event(
        db_session, t, 'Speed Climb', 'college', stand_type='speed_climb',
        max_stands=2, requires_dual_runs=True,
    )
    team = _make_team(db_session, t)
    _make_college(db_session, t, team, 'One climber', event_ids=[event.id])
    generate_event_heats(event)
    db_session.commit()
    page = auth_client.get(f'/scheduling/{t.id}/heat-sheets').get_data(as_text=True)
    assert page.count('>Pole 2</td>') == page.count('>Pole 4</td>') == 2


def test_cross_flight_setup_conflict_is_visible_on_the_sheet(db_session, auth_client):
    from tests.test_flight_builder_integration import _make_flight, _place_heat

    t, _, _, heats = _field(db_session, count=1)
    hot = _make_event(db_session, t, 'Hot Saw', stand_type='hot_saw')
    _make_pro(db_session, t, 'Power cutter', event_ids=[hot.id])
    generate_event_heats(hot)
    for pos, h in enumerate(heats + _all_heats_for_event(hot.id), 1):
        _place_heat(h, _make_flight(db_session, t, pos), 1)
    db_session.commit()
    page = auth_client.get(f'/scheduling/{t.id}/heat-sheets').get_data(as_text=True)
    assert 'stand conflict' in page.lower()
    assert 'Allow 8.' in page


def test_stock_hand_and_hot_saw_have_time_to_reset_when_enough_other_heats_exist(db_session):
    t = _make_tournament(db_session)
    expected = {}
    for name, stand, count in [
        ('Stock Saw', 'stock_saw', 4), ('Single Buck', 'saw_hand', 4),
        ('Hot Saw', 'hot_saw', 4), ('Underhand', 'underhand', 8),
        ('Obstacle Pole', 'obstacle_pole', 8),
    ]:
        event = _make_event(db_session, t, name, stand_type=stand, max_stands=1)
        expected[event.id] = count
        for i in range(count):
            _make_pro(db_session, t, f'{name} {i}', event_ids=[event.id])
    db_session.commit()
    generate_tournament_schedule_artifacts(t.id, flight_sizing={
        'flight_sizing_mode': 'count', 'num_flights': 4,
    })
    flights = Flight.query.filter_by(tournament_id=t.id).order_by(Flight.flight_number).all()
    ordered = [h for f in flights for h in f.get_heats_ordered()]
    assert Counter(h.event_id for h in ordered) == expected
    assert len(flights) == 4
    for eid, count in expected.items():
        assert [h.heat_number for h in ordered if h.event_id == eid] == list(range(1, count+1))
    saw_types = {'stock_saw', 'hot_saw', 'saw_hand'}
    for pos, heat in enumerate(ordered):
        if heat.event.stand_type in saw_types:
            other = saw_types - {heat.event.stand_type}
            assert not any(h.event.stand_type in other for h in ordered[pos+1:pos+8])


@pytest.mark.parametrize('flight_count,expected', [(2, [2, 2]), (3, [2, 1, 1]), (5, [1, 1, 1, 1, 0])])
def test_partnered_axe_finals_stay_in_sequence_with_fewer_flights(
        db_session, flight_count, expected):
    from services.flight_builder import _insert_partnered_axe_heats
    from tests.test_flight_builder_integration import _make_flight

    t = _make_tournament(db_session)
    event = _make_event(
        db_session, t, 'Partnered Axe Throw', stand_type='axe_throw', gender=None,
        is_partnered=True, scoring_type='score',
    )
    flights = [_make_flight(db_session, t, i+1) for i in range(flight_count)]
    heats = []
    for i in range(4):
        pair = [_make_pro(db_session, t, f'Finalist {i}-{j}', event_ids=[event.id]) for j in range(2)]
        h = Heat(event_id=event.id, heat_number=i+1, run_number=1)
        db_session.add(h)
        db_session.flush()
        h.set_roster('pro', [p.id for p in pair], {str(p.id): 1 for p in pair})
        heats.append(h)
    db_session.flush()
    _insert_partnered_axe_heats(flights, list(reversed(heats)))
    db_session.flush()
    saved = [f.get_heats_ordered() for f in flights]
    assert list(map(len, saved)) == expected
    assert [h.heat_number for flight in saved for h in flight] == [1, 2, 3, 4]


def test_spillover_uses_an_interior_slot_when_both_flight_ends_need_the_same_pole(db_session):
    from services.flight_builder import (
        find_stand_conflicts,
        integrate_college_spillover_into_flights,
    )
    from tests.test_flight_builder_integration import _make_flight, _make_heat, _place_heat

    t = _make_tournament(db_session)
    neutral = _make_event(db_session, t, 'Underhand', stand_type='underhand')
    pole = _make_event(db_session, t, 'Obstacle Pole', stand_type='obstacle_pole')
    climb = _make_event(
        db_session, t, 'Speed Climb', 'college', stand_type='speed_climb', requires_dual_runs=True,
    )
    flights = [_make_flight(db_session, t, n) for n in (1, 2)]
    for i, flight in enumerate(flights, 1):
        for j in range(9):
            h = _make_heat(db_session, neutral, i*10+j, [])
            _place_heat(h, flight, j+1)
        _place_heat(_make_heat(db_session, pole, i, []), flight, 10)
    added = _make_heat(db_session, climb, 1, [], run_number=2)
    db_session.flush()
    integrate_college_spillover_into_flights(t, college_event_ids=[])
    db_session.flush()
    ordered = [h for flight in flights for h in flight.get_heats_ordered()]
    assert len(ordered) == 21 and added in ordered
    assert find_stand_conflicts(ordered) == []


@pytest.mark.parametrize('division', ['college', 'pro'])
def test_named_sharers_connected_through_other_borrowers_use_separate_heats(db_session, division):
    _, _, people, heats = _field(
        db_session, division=division, count=4,
        gear={1: 'Cutter 02', 2: 'Cutter 03', 3: 'Cutter 04'},
    )
    assert [len(h.get_competitors()) for h in heats] == [1, 1, 1, 1]
    assert {h.get_competitors()[0] for h in heats} == {person.id for person in people}


@pytest.mark.parametrize('division', ['college', 'pro'])
def test_saved_stock_saw_solos_must_alternate_after_a_historical_heat(db_session, division):
    from services.heat_generator import rebalance_stock_saw_solo_stands
    from services.preflight import build_preflight_report

    t, event, _, heats = _field(
        db_session, division=division, name='Stock Saw', stand='stock_saw', count=4, capacity=1,
    )
    heats[0].status = 'completed'
    for h, stand in zip(heats, [7, 2, 2, 2]):
        ids = h.get_competitors()
        h.set_roster(division, ids, {str(ids[0]): stand})
    db_session.flush()
    issues = build_preflight_report(t)['post_generation_blocking']
    assert 'invalid_heat_layout' in {issue['code'] for issue in issues}
    assert rebalance_stock_saw_solo_stands(event) == 1
    db_session.flush()
    assert [list(h.get_stand_assignments().values()) for h in heats] == [[7], [2], [1], [2]]
    assert not build_preflight_report(t)['post_generation_blocking']


@pytest.mark.parametrize('gap,code,severity', [
    (1, 'consecutive_starts', 'medium'), (2, 'short_rest', 'low'),
])
def test_preflight_warns_of_short_rest_across_flights(db_session, auth_client, gap, code, severity):
    from services.preflight import build_preflight_report
    from tests.test_flight_builder_integration import _make_flight, _place_heat

    t = _make_tournament(db_session)
    events = [_make_event(db_session, t, name, stand_type=kind)
              for name, kind in [('Underhand', 'underhand'), ('Standing Block', 'standing_block')]]
    person = _make_pro(db_session, t, 'Two starts', event_ids=[e.id for e in events])
    heat_ids = []
    for number, event in enumerate(events, 1):
        generate_event_heats(event)
        heat, = _all_heats_for_event(event.id)
        flight = _make_flight(db_session, t, number)
        _place_heat(heat, flight, 1)
        heat_ids.append(heat.id)
        if number == 1 and gap == 2:
            neutral = _make_event(db_session, t, 'Stock Saw', stand_type='stock_saw', max_stands=2)
            _make_pro(db_session, t, 'Independent cutter', event_ids=[neutral.id])
            generate_event_heats(neutral)
            _place_heat(_all_heats_for_event(neutral.id)[0], flight, 2)
    db_session.flush()
    report = build_preflight_report(t)
    assert not report['post_generation_blocking']
    warning, = [item for item in report['issues'] if item['code'] == code]
    assert warning['severity'] == severity
    start, = warning['starts']
    assert start['heat_ids'] == heat_ids
    assert start['competitor_id'] == person.id
    assert start['competitor_type'] == 'pro'
    db_session.commit()
    response = auth_client.get(f'/scheduling/{t.id}/preflight')
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    for text in ['Two starts', 'Flight 1, slot 1', 'Flight 2, slot 1', f'Gap {gap}, target 4']:
        assert text in html


def test_mandatory_climb_has_reset_space_when_obstacle_pole_dominates(db_session):
    from services.flight_builder import find_stand_conflicts

    t = _make_tournament(db_session)
    for name, stand, count in [('Obstacle Pole', 'obstacle_pole', 10), ('Underhand', 'underhand', 8)]:
        e = _make_event(db_session, t, name, stand_type=stand, max_stands=1)
        for i in range(count):
            _make_pro(db_session, t, f'{name} {i}', event_ids=[e.id])
    climb = _make_event(
        db_session, t, 'Speed Climb', 'college', stand_type='speed_climb',
        requires_dual_runs=True, max_stands=2,
    )
    team = _make_team(db_session, t)
    for i in range(4):
        _make_college(db_session, t, team, f'Climber {i}', event_ids=[climb.id])
    db_session.commit()
    generate_tournament_schedule_artifacts(t.id, flight_sizing={
        'flight_sizing_mode': 'count', 'num_flights': 3,
    })
    flights = Flight.query.filter_by(tournament_id=t.id).order_by(Flight.flight_number).all()
    ordered = [heat for f in flights for heat in f.get_heats_ordered()]
    assert len(ordered) == 20
    assert [h.run_number for h in ordered if h.event_id == climb.id] == [2, 2]
    assert not find_stand_conflicts(ordered)


def test_optional_spillover_allows_rest_before_the_fixed_closer(db_session):
    from services.flight_builder import integrate_college_spillover_into_flights
    from tests.test_flight_builder_integration import _make_flight, _make_heat, _place_heat

    t = _make_tournament(db_session)
    neutral = _make_event(db_session, t, 'Underhand', stand_type='underhand')
    climb = _make_event(
        db_session, t, 'Speed Climb', 'college', stand_type='speed_climb', requires_dual_runs=True,
    )
    closer = _make_event(
        db_session, t, "Chokerman's Race", 'college', stand_type='chokerman', requires_dual_runs=True,
    )
    optional = _make_event(db_session, t, 'Underhand Speed', 'college', stand_type='underhand')
    team = _make_team(db_session, t)
    person = _make_college(db_session, t, team, 'Closer', event_ids=[closer.id, optional.id])
    flights = [_make_flight(db_session, t, n) for n in (1, 2)]
    for i, flight in enumerate(flights):
        for j in range(8):
            _place_heat(_make_heat(db_session, neutral, i*8+j+1, []), flight, j+1)
    _make_heat(db_session, climb, 1, [], run_number=2)
    finish = _make_heat(db_session, closer, 1, [person.id], run_number=2)
    start = _make_heat(db_session, optional, 1, [person.id])
    db_session.flush()
    integrate_college_spillover_into_flights(t, college_event_ids=[optional.id])
    db_session.flush()
    ordered = [heat for flight in flights for heat in flight.get_heats_ordered()]
    assert ordered[-1] == finish
    assert ordered.index(finish) - ordered.index(start) >= 4


def test_pro_show_shares_changeover_time_across_three_different_fields():
    from types import SimpleNamespace

    from services.flight_builder import _optimize_heat_order

    heats = []
    counts = {
        'stock_saw': 5, 'saw_hand': 1, 'hot_saw': 8, 'obstacle_pole': 1,
        'speed_climb': 9, 'standing_block': 6, 'cookie_stack': 4, 'underhand': 8,
    }
    for eid, (kind, count) in enumerate(counts.items(), 1):
        event = SimpleNamespace(stand_type=kind, id=eid, name=kind)
        for i in range(count):
            heat = SimpleNamespace(event_id=eid, event=event, id=len(heats)+1, heat_number=i+1, run_number=1)
            heats.append(dict(heat=heat, event=event, competitors={heat.id}))
    order = _optimize_heat_order(heats)
    types = [item['event'].stand_type for item in order]
    assert Counter(types) == counts
    for field in [{'stock_saw', 'saw_hand', 'hot_saw'}, {'speed_climb', 'obstacle_pole'},
                  {'standing_block', 'cookie_stack'}]:
        for i, kind in enumerate(types):
            if kind in field:
                assert not set(types[i+1:i+8]).intersection(field - {kind})


@pytest.mark.parametrize('problem', ['missing_runner', 'same_course', 'different_opponent'])
def test_judge_catches_a_damaged_second_run_in_saved_heats(db_session, problem):
    from services.preflight import build_preflight_report

    t = _make_tournament(db_session)
    team = _make_team(db_session, t)
    event = _make_event(
        db_session, t, 'Obstacle Pole', 'college', stand_type='obstacle_pole',
        max_stands=2, requires_dual_runs=True,
    )
    for i in range(4):
        _make_college(db_session, t, team, f'Runner {i}', event_ids=[event.id])
    generate_event_heats(event)
    a, b = _all_heats_for_event(event.id, 2)
    assert not build_preflight_report(t)['post_generation_blocking']
    ids = a.get_competitors()
    stands = a.get_stand_assignments()
    if problem == 'missing_runner':
        stands.pop(str(ids.pop()))
    elif problem == 'same_course':
        stands = {cid: 3 - number for cid, number in stands.items()}
    else:
        other_ids = b.get_competitors()
        other_stands = b.get_stand_assignments()
        runner, other = ids.pop(), other_ids.pop()
        ids.append(other)
        other_ids.append(runner)
        stands[str(other)] = stands.pop(str(runner))
        other_stands[str(runner)] = other_stands.pop(str(other))
        b.set_roster('college', other_ids, other_stands)
    a.set_roster('college', ids, stands)
    db_session.flush()
    issues = build_preflight_report(t)['post_generation_blocking']
    assert 'invalid_heat_layout' in {item['code'] for item in issues}


def test_friday_feature_uses_the_real_division_on_screen_and_paper(db_session, auth_client):
    import re

    t, event, _, _ = _field(
        db_session, name='Pro 1-Board', stand='springboard', count=4, capacity=4,
    )
    t.set_schedule_config({'friday_pro_event_ids': [event.id]})
    db_session.commit()
    response = auth_client.get(f'/scheduling/{t.id}/heat-sheets')
    assert response.status_code == 200
    badges = re.findall(
        r'<span class="event-type-badge (\w+)">\s*(\w+)\s*</span>', response.get_data(as_text=True),
    )
    assert badges == [('pro', 'PRO'), ('pro', 'PRO')]


@pytest.mark.parametrize('method', ['name', 'number', 'text', 'qualified'])
def test_college_cap_respects_open_events_and_distinct_confirmed_entries(db_session, method):
    from services.heat_generator import HeatGenerationSafetyError
    from services.preflight import build_preflight_report
    from services.schedule_generation import ScheduleReadinessError
    from services.validation import CollegeCompetitorValidator

    t = _make_tournament(db_session)
    team = _make_team(db_session, t)
    events = [
        _make_event(db_session, t, name, 'college', stand_type=kind, max_stands=capacity)
        for name, kind, capacity in [
            ('Stock Saw', 'stock_saw', 2), ('Underhand Speed', 'underhand', 5),
            ('Standing Block Speed', 'standing_block', 5), ('Single Buck', 'saw_hand', 8),
            ('Underhand Hard Hit', 'underhand', 5), ('Standing Block Hard Hit', 'standing_block', 5),
            ('Axe Throw', 'axe_throw', 1),
        ]
    ]
    events[-1].is_open = True
    # A bare event name must only count once when both genders compete.
    _make_event(db_session, t, 'Underhand Speed', 'college', gender='F', stand_type='underhand')
    entries = [dict(name=e.name, number=e.id, text=str(e.id), qualified=e.display_name)[method]
               for e in events]
    person = _make_college(db_session, t, team, 'Six entries', event_ids=entries + [events[1].name])
    db_session.flush()
    assert person.closed_event_count == 6
    assert CollegeCompetitorValidator.validate(person).is_valid
    assert not build_preflight_report(t)['pre_generation_blocking']
    generate_event_heats(events[0])
    db_session.commit()
    before = _rosters(_all_heats_for_event(events[0].id))

    # The owner can count a normally open, list-only event against the cap.
    events[-1].is_open = False
    db_session.commit()
    assert person.closed_event_count == 7
    assert 'TOO_MANY_CLOSED_EVENTS' in {
        error.code for error in CollegeCompetitorValidator.validate_all(t.id).errors
    }
    assert 'college_closed_event_limit' in {
        issue['code'] for issue in build_preflight_report(t)['pre_generation_blocking']
    }
    with pytest.raises(HeatGenerationSafetyError, match='limit'):
        generate_event_heats(events[0])
    db_session.rollback()
    with pytest.raises(ScheduleReadinessError, match='college_closed_event_limit'):
        generate_tournament_schedule_artifacts(t.id)
    assert _rosters(_all_heats_for_event(events[0].id)) == before


def test_late_college_add_cannot_bypass_the_closed_event_limit(db_session, auth_client):
    t, event, people, heats = _field(db_session, division='college', count=1)
    extra = [_make_event(db_session, t, f'Closed event {i}', 'college') for i in range(6)]
    late = _make_college(
        db_session, t, people[0].team, 'Seventh entry', event_ids=[event.id] + [e.id for e in extra],
    )
    db_session.commit()
    original = _rosters(heats)
    response = auth_client.post(
        f'/scheduling/{t.id}/event/{event.id}/add-to-heat',
        data={'heat_id': heats[0].id, 'competitor_id': late.id},
    )
    assert response.status_code == 302
    db_session.expire_all()
    assert _rosters(heats) == original
    assert event.results.filter_by(competitor_id=late.id).count() == 0


def test_pending_gear_declarations_cannot_replace_a_saved_layout(db_session, auth_client):
    from services.heat_generator import HeatGenerationSafetyError, plan_target_stands
    from services.schedule_generation import ScheduleReadinessError

    t, e, people, heats = _field(db_session, count=5)
    affected = people[0]
    affected.gear_sharing_details = 'Yes'
    db_session.commit()
    before = _rosters(heats)
    with pytest.raises(ScheduleReadinessError, match='gear_missing_details'):
        generate_tournament_schedule_artifacts(t.id)
    with pytest.raises(HeatGenerationSafetyError, match='gear declaration'):
        generate_event_heats(e)
    target = next(h for h in heats if affected.id not in h.get_competitors())
    assert len(target.get_competitors()) < 4
    with pytest.raises(HeatGenerationSafetyError, match='missing gear'):
        plan_target_stands(e, target, [affected.id])
    assert _rosters(_all_heats_for_event(e.id)) == before

    # A stale browser tab must never clear newly recorded loan notes.
    affected.gear_sharing_details = 'SHARING Single Buck with Cutter 02'
    db_session.commit()
    response = auth_client.post(f'/registration/{t.id}/pro/gear-sharing/update', data={
        'competitor_id': affected.id, 'review_action': 'no_missing_loan',
    })
    assert response.status_code == 302
    db_session.refresh(affected)
    assert affected.gear_sharing_details == 'SHARING Single Buck with Cutter 02'


def test_stock_saw_does_not_require_a_personal_saw_declaration(db_session):
    t, e, people, _ = _field(db_session, name='Stock Saw', stand='stock_saw', count=4)
    people[0].gear_sharing_details = 'SHARING'
    db_session.commit()
    generate_event_heats(e)
    assert [set(h.get_stand_assignments().values()) for h in _all_heats_for_event(e.id)] == [{1, 2}] * 2
    assert people[0].gear_sharing_details == 'SHARING'


@pytest.mark.parametrize('division', ['college', 'pro'])
def test_named_borrower_of_a_group_members_saw_cannot_race_the_group(db_session, division):
    from services.gear_sharing import build_gear_report, complete_one_sided_pairs

    t, e, people, heats = _field(db_session, division=division, count=6, gear={
        1: 'group:red', 2: 'group:red', 3: 'Cutter 01', 4: 'Cutter 03',
        5: 'group:blue', 6: 'group:blue',
    })
    red = {c.id for c in people[:4]}
    blue = {c.id for c in people[4:]}
    assert len(heats) == 4
    for h in heats:
        assert len(red.intersection(h.get_competitors())) == 1
        assert len(blue.intersection(h.get_competitors())) <= 1
    if division == 'pro':
        complete_one_sided_pairs(t)
        db_session.flush()
        assert people[0].get_gear_sharing()[str(e.id)] == 'group:red'
        report = build_gear_report(t)
        assert not report['pro_unresolved']
        assert not report['pro_conflicts']


def test_gear_report_accepts_two_pairs_sharing_one_named_item(db_session):
    from services.gear_sharing import build_gear_report, create_gear_group

    tournament = _make_tournament(db_session)
    event = _make_event(db_session, tournament, 'Double Buck', 'pro',
                        stand_type='saw_hand', is_partnered=True, max_stands=8)
    people = [_make_pro(db_session, tournament, f'Cutter {i}', event_ids=[event.id]) for i in range(4)]
    create_gear_group(people, str(event.id), 'one-saw')
    db_session.flush()
    report = build_gear_report(tournament)
    assert report['stats']['unresolved'] == 0
    assert not report['group_warnings']
    assert report['stats']['groups'] == 1


def test_named_gear_loan_requires_a_unique_active_lender(db_session, auth_client):
    from services.gear_sharing import build_gear_report, complete_one_sided_pairs
    from services.heat_generator import HeatGenerationSafetyError
    from services.preflight import build_preflight_report

    t, e, people, heats = _field(db_session, count=4)
    first, second, borrower, _ = people
    first.name = 'Alex Dee'
    second.name = 'Alex D-ee'
    borrower.set_gear_sharing(str(e.id), first.name)
    db_session.commit()
    original = _rosters(heats)
    complete_one_sided_pairs(t)
    assert not first.get_gear_sharing() and not second.get_gear_sharing()
    assert build_gear_report(t)['stats']['unresolved'] == 1
    assert 'gear_unknown_partner_names' in {
        i['code'] for i in build_preflight_report(t)['pre_generation_blocking']
    }
    with pytest.raises(HeatGenerationSafetyError, match='gear declaration'):
        generate_event_heats(e)
    db_session.rollback()
    manager = f'/registration/{t.id}/pro/gear-sharing'
    response = auth_client.post(manager + '/update-ajax', data={
        'competitor_id': borrower.id, 'event_key': str(e.id), 'partner_name': first.name,
    })
    assert response.status_code == 400
    assert 'group' in response.json['error'].lower()
    assert _rosters(_all_heats_for_event(e.id)) == original
    assert not first.get_gear_sharing() and not second.get_gear_sharing()
    # The operator can select the right people by ID even when names collide.
    assert auth_client.post(manager + '/group-create', data={
        'competitor_ids': [first.id, borrower.id], 'event_key': str(e.id), 'group_name': 'saw',
    }).status_code == 302
    assert not build_preflight_report(t)['pre_generation_blocking']
    generate_event_heats(e)
    assert not second.get_gear_sharing()
    assert not any({first.id, borrower.id} <= set(h.get_competitors()) for h in e.heats.all())


def test_crosscut_declarations_do_not_apply_to_hot_saw(db_session):
    from services.gear_sharing import event_matches_gear_key

    tournament = _make_tournament(db_session)
    for label, kind in [('Stock Saw', 'stock_saw'), ('Hot Saw', 'hot_saw')]:
        event = _make_event(db_session, tournament, label, 'pro', stand_type=kind)
        assert not event_matches_gear_key(event, 'category:crosscut')


@pytest.mark.parametrize('action', ['update', 'update-ajax', 'remove'])
def test_correcting_a_loan_clears_only_its_old_reciprocal(db_session, auth_client, action):
    t, e, people, _ = _field(db_session, count=4)
    lender, borrower, other, replacement = people
    path = f'/registration/{t.id}/pro/gear-sharing/'
    key = str(e.id)
    for user in (borrower, other):
        assert auth_client.post(path + 'update', data={
            'competitor_id': user.id, 'event_key': key, 'partner_name': lender.name,
        }).status_code == 302
    datum = {'competitor_id': borrower.id, 'event_key': key}
    if action != 'remove':
        datum['partner_name'] = replacement.name
    response = auth_client.post(path + action, data=datum)
    assert response.status_code == (200 if action == 'update-ajax' else 302)
    db_session.expire_all()
    assert lender.get_gear_sharing() == {key: other.name}
    assert other.get_gear_sharing() == {key: lender.name}
    if action == 'remove':
        assert not borrower.get_gear_sharing() and not replacement.get_gear_sharing()
    else:
        assert borrower.get_gear_sharing() == {key: replacement.name}
        assert replacement.get_gear_sharing() == {key: borrower.name}


def test_partial_group_cannot_silently_clear_a_pending_answer(db_session, auth_client):
    from services.gear_sharing import build_gear_report

    t, e, people, _ = _field(db_session, count=3)
    owner, borrower, third = people
    borrower.gear_sharing_details = 'SHARING'
    third.status = 'scratched'
    db_session.commit()
    response = auth_client.post(f'/registration/{t.id}/pro/gear-sharing/group-create', data={
        'competitor_ids': [owner.id, borrower.id, third.id], 'event_key': e.id, 'group_name': 'one-saw',
    })
    assert response.status_code == 302
    db_session.expire_all()
    assert build_gear_report(t)['missing_details'] == [borrower]
    assert not any(p.get_gear_sharing() for p in people)


def test_builder_can_avoid_a_consecutive_start_across_two_short_flights():
    """A forward-only choice can trap cutter 6 at the flight boundary."""
    from types import SimpleNamespace

    from services.flight_builder import _optimize_heat_order

    rosters = {
        'underhand': [(1, 6)],
        'springboard': [(4, 6)],
        'saw_hand': [(4, 3), (5, 2), (7, 6)],
        'standing_block': [(7, 5), (1, 3), (4, 6)],
    }
    entries = []
    for eid, (kind, pairs) in enumerate(rosters.items(), 1):
        event = SimpleNamespace(id=eid, name=kind, stand_type=kind)
        for number, entrants in enumerate(pairs, 1):
            heat = SimpleNamespace(id=len(entries)+1, event=event, event_id=eid, run_number=1, heat_number=number)
            entries.append(dict(heat=heat, event=event, competitors=set(entrants), contains_lh=kind == 'springboard'))
    order = _optimize_heat_order(entries, heats_per_flight=4, flight_sizes=[4, 4])
    assert sorted(r['heat'].id for r in order) == list(range(1, 9))
    assert all(a['competitors'].isdisjoint(b['competitors']) for a, b in zip(order, order[1:]))
    for kind, expected in rosters.items():
        showed = [r['heat'].heat_number for r in order if r['event'].stand_type == kind]
        assert showed == list(range(1, len(expected)+1))
    # Only six sequences meet the recovery and order rules. None has three
    # events in both flights. Each can meet the two-heats-per-event target.
    for flight in [order[:4], order[4:]]:
        assert max(Counter(r['event'].id for r in flight).values()) <= 2


@pytest.mark.parametrize('second_flight,neutral,expected', [
    (False, True, True), (True, False, True), (True, True, False),
])
def test_saved_left_dummy_warning_survives_manual_flight_changes(
        db_session, second_flight, neutral, expected):
    from services.preflight import build_preflight_report
    from tests.test_flight_builder_integration import _make_flight, _place_heat

    t, _, _, heats = _field(db_session, count=2, capacity=4, left=(1, 2),
                             name='Springboard', stand='springboard')
    first = _make_flight(db_session, t, 1)
    last = _make_flight(db_session, t, 2) if second_flight else first
    _place_heat(heats[0], first, 1)
    if neutral:
        filler = _make_event(db_session, t, 'Underhand', stand_type='underhand')
        _make_pro(db_session, t, 'Extra cutter', event_ids=[filler.id])
        generate_event_heats(filler)
        _place_heat(_all_heats_for_event(filler.id)[0], first, 2)
    _place_heat(heats[1], last, 1 if second_flight else 3)
    db_session.commit()
    db_session.expire_all()
    report = build_preflight_report(t)
    assert not report['post_generation_blocking']
    rows = [issue for issue in report['issues'] if issue['code'] == 'left_dummy_turnaround']
    assert len(rows) == int(expected)
    if expected:
        assert rows[0]['heat_ids'] == [h.id for h in heats]
        assert 'Flight 1, slot 1' in rows[0]['detail']


@pytest.mark.parametrize('mode', ['roundrobin', 'cluster'])
def test_plan_the_whole_college_event_before_reserving_the_last_safe_stand_slot(db_session, mode):
    """Heat 2 needs an earlier slot than the greedy placement of Heat 1 leaves free."""
    from services.flight_builder import (
        find_stand_conflicts,
        integrate_college_spillover_into_flights,
    )
    from tests.test_flight_builder_integration import _make_flight, _make_heat, _place_heat

    t = _make_tournament(db_session)
    neutral = _make_event(db_session, t, 'Underhand', stand_type='underhand')
    cookie = _make_event(db_session, t, 'Cookie Stack', stand_type='cookie_stack')
    previous = _make_event(db_session, t, 'Another college event', 'college', stand_type='underhand')
    speed = _make_event(db_session, t, 'Standing Block Speed', 'college', stand_type='standing_block')
    team = _make_team(db_session, t)
    athlete = _make_college(db_session, t, team, 'Second heat', event_ids=[previous.id, speed.id])
    a, b = [_make_flight(db_session, t, i) for i in (1, 2)]
    for i in range(1, 10):
        _place_heat(_make_heat(db_session, neutral, i, []), a, i)
    last = _make_heat(db_session, previous, 1, [athlete.id])
    _place_heat(last, a, 10)
    for i in range(1, 11):
        event = cookie if i == 8 else neutral
        _place_heat(_make_heat(db_session, event, 1 if i == 8 else i + 9, []), b, i)
    first = _make_heat(db_session, speed, 1, [])
    second = _make_heat(db_session, speed, 2, [athlete.id])
    db_session.flush()
    original = [f.get_heats_ordered() for f in (a, b)]
    result = integrate_college_spillover_into_flights(t, [speed.id], placement_mode=mode)
    db_session.flush()
    current = [f.get_heats_ordered() for f in (a, b)]
    order = current[0] + current[1]
    assert [[h for h in group if h.event_id != speed.id] for group in current] == original
    assert order.index(first) < order.index(second)
    assert abs(order.index(last) - order.index(second)) >= 4
    assert result['unavoidable_stand_conflicts'] == find_stand_conflicts(order) == []
    assert all(len({h.flight_position for h in group}) == len(group) for group in current)

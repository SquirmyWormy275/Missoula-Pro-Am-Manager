"""Gear loans continue to matter after a correction, a scratch, or a partner edit."""
from uuid import uuid4

import pytest

from models.user import User
from services.gear_sharing import (
    auto_populate_partners_from_gear,
    cleanup_scratched_gear_entries,
    gear_partner_names,
)
from services.heat_generator import generate_event_heats
from services.preflight import build_preflight_report
from tests.conftest import (
    make_college_competitor,
    make_event,
    make_event_result,
    make_pro_competitor,
    make_team,
    make_tournament,
)


@pytest.fixture
def admin_user(db_session):
    judge = User(username=f'gear_{uuid4().hex}', role='admin')
    judge.set_password('synthetic-gear-password')
    db_session.add(judge)
    db_session.flush()
    return judge


def _saw_users(session, division):
    t = make_tournament(session)
    e = make_event(session, t, 'Single Buck', event_type=division, stand_type='saw_hand', max_stands=8)
    team = make_team(session, t) if division == 'college' else None
    users = []
    for name in ['Lender', 'First borrower', 'Second borrower', 'Other cutter']:
        if team:
            person = make_college_competitor(session, t, team, name, events=[e.id])
        else:
            person = make_pro_competitor(session, t, name, events=[e.id])
        users.append(person)
    return t, e, users


@pytest.mark.parametrize('division', ['pro', 'college'])
@pytest.mark.parametrize('same_key', [True, False])
def test_scratched_lender_does_not_put_two_remaining_borrowers_on_one_saw(
        db_session, division, same_key):
    t, e, (owner, first, second, other) = _saw_users(db_session, division)
    first.set_gear_sharing(e.id, owner.name)
    second.set_gear_sharing(str(e.id) if same_key else 'category:crosscut', owner.name)
    owner.status = 'scratched'
    db_session.flush()
    result = cleanup_scratched_gear_entries(t, competitor_type=division)
    assert result['cleaned'] == 2
    assert cleanup_scratched_gear_entries(t, competitor_type=division)['cleaned'] == 0
    assert not build_preflight_report(t)['pre_generation_blocking']
    generate_event_heats(e)
    rosters = [set(h.get_competitors()) for h in e.heats.all()]
    assert len(rosters) == 2
    assert set.union(*rosters) == {first.id, second.id, other.id}
    assert all(len({first.id, second.id}.intersection(ids)) == 1 for ids in rosters)


def test_college_loan_edit_preserves_other_borrowers_and_detaches_the_old_lender(
        db_session, auth_client):
    t, e, (owner, first, second, other) = _saw_users(db_session, 'college')
    db_session.commit()
    path = f'/registration/{t.id}/college/gear-sharing/'
    key = str(e.id)
    for borrower, route in [(first, 'update'), (second, 'update-ajax')]:
        response = auth_client.post(path + route, data={
            'competitor_id': borrower.id, 'event_key': key, 'partner_name': owner.name,
        })
        assert response.status_code == (302 if route == 'update' else 200)
    db_session.expire_all()
    assert set(gear_partner_names(owner.get_gear_sharing()[key])) == {first.name, second.name}
    assert auth_client.post(path + 'update-ajax', data={
        'competitor_id': first.id, 'event_key': key, 'partner_name': other.name,
    }).json['ok']
    db_session.expire_all()
    assert owner.get_gear_sharing() == {key: second.name}
    assert other.get_gear_sharing() == {key: first.name}
    assert auth_client.post(path + 'remove', data={
        'competitor_id': second.id, 'event_key': key,
    }).status_code == 302
    db_session.expire_all()
    assert not owner.get_gear_sharing() and not second.get_gear_sharing()
    assert first.get_gear_sharing() == {key: other.name}


def test_college_judge_can_distinguish_two_saws_at_one_school(db_session, auth_client):
    t, e, people = _saw_users(db_session, 'college')
    pro = make_pro_competitor(db_session, t, 'Lender')
    db_session.commit()
    path = f'/registration/{t.id}/college/gear-sharing/group-create'
    html = auth_client.get(f'/registration/{t.id}/pro/gear-sharing').get_data(as_text=True)
    assert f'action="{path}"' in html
    assert 'Create College Gear Group' in html
    for name, members in [('UM-A-red', people[:2]), ('UM-A-blue', people[2:])]:
        response = auth_client.post(path, data={
            'event_key': e.id, 'competitor_ids': [c.id for c in members], 'group_name': name,
        })
        assert response.status_code == 302
    db_session.expire_all()
    assert not pro.get_gear_sharing()
    assert not build_preflight_report(t)['pre_generation_blocking']
    generate_event_heats(e)
    rosters = [set(h.get_competitors()) for h in e.heats.all()]
    assert len(rosters) == 2
    assert all(len(ids) == 2 and len(ids.intersection({c.id for c in people[:2]})) == 1 for ids in rosters)


@pytest.mark.parametrize('declaration', ['loan', 'one-sided', 'confirmed', 'inbound', 'scored', 'wrong_gender'])
def test_only_reciprocal_using_confirmations_can_supply_a_missing_pair(db_session, declaration):
    t = make_tournament(db_session)
    e = make_event(db_session, t, 'Double Buck', stand_type='saw_hand', is_partnered=True)
    e.partner_gender_requirement = 'same'
    a, b, other = [make_pro_competitor(db_session, t, name, events=[e.id])
                   for name in ['Partner A', 'Partner B', 'Another athlete']]
    key = str(e.id)
    prefix = '' if declaration == 'loan' else 'using:'
    a.set_gear_sharing(key, prefix + b.name)
    if declaration != 'one-sided':
        b.set_gear_sharing(key, prefix + a.name)
    if declaration == 'inbound':
        other.set_partner(key, a.name)
    if declaration == 'wrong_gender':
        b.gender = 'F'
    result = make_event_result(db_session, e, a, status='completed' if declaration == 'scored' else 'pending')
    db_session.flush()
    summary = auto_populate_partners_from_gear(t)
    if declaration == 'confirmed':
        assert summary['updated'] == 2
        assert (a.get_partners()[key], b.get_partners()[key]) == (b.name, a.name)
        assert result.partner_name == b.name
        assert auto_populate_partners_from_gear(t)['updated'] == 0
    else:
        assert summary['updated'] == 0
        assert not a.get_partners() and not b.get_partners()
        assert result.partner_name is None


def test_manager_and_print_show_group_members_and_unresolved_athletes(db_session, auth_client):
    from services.gear_sharing import build_gear_report, create_gear_group
    from tests.conftest import make_heat

    t, e, (owner, first, second, unsure) = _saw_users(db_session, 'pro')
    create_gear_group([owner, first, second], str(e.id), 'Hand-1')
    unsure.gear_sharing_details = 'SHARING'
    hot_saw = make_event(db_session, t, 'Hot Saw', stand_type='hot_saw', max_stands=4)
    owner.set_gear_sharing(hot_saw.id, second.name)
    second.set_gear_sharing(hot_saw.id, owner.name)
    make_heat(db_session, e, competitors=[first.id, second.id],
              stand_assignments={str(first.id): 1, str(second.id): 2})
    db_session.commit()
    assert build_gear_report(t)['stats']['conflicts'] == 1
    for suffix in ['', '/print']:
        response = auth_client.get(f'/registration/{t.id}/pro/gear-sharing' + suffix)
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        for text in ['Hand-1', e.display_name, first.name, second.name, unsure.name, 'Hot Saw']:
            assert text in html
        if suffix:
            assert '<h2>Crosscut / Handsaw Groups' not in html  # Only the Hot Saw loan is name-based.
            assert 'Confirm Missing Gear Declarations' in html
            assert 'Single Buck' in html and 'Heat 1' in html


def test_manager_separates_partner_confirmations_from_shared_equipment(db_session):
    from services.gear_sharing import build_gear_report

    t = make_tournament(db_session)
    e = make_event(db_session, t, 'Double Buck', stand_type='saw_hand', is_partnered=True)
    a, b = [make_pro_competitor(db_session, t, name, events=[e.id]) for name in ['Saw A', 'Saw B']]
    a.set_gear_sharing(e.id, 'using:' + b.name)
    b.set_gear_sharing(e.id, 'using:' + a.name)
    report = build_gear_report(t)
    assert not report['pro_groups'] and not report['pro_conflicts']
    assert report['stats']['groups'] == 0
    assert len(report['confirmations']) == 1


def test_college_manager_warns_about_new_conflicts_in_existing_heats(db_session, auth_client):
    from tests.conftest import make_heat

    t, e, (owner, first, second, _) = _saw_users(db_session, 'college')
    make_heat(db_session, e, competitors=[first.id, second.id],
              stand_assignments={str(first.id): 1, str(second.id): 2})
    first.set_gear_sharing(e.id, owner.name)
    second.set_gear_sharing(e.id, owner.name)
    db_session.commit()
    for suffix in ['', '/print']:
        html = auth_client.get(f'/registration/{t.id}/pro/gear-sharing' + suffix).get_data(as_text=True)
        assert 'College heat conflicts' in html
        assert 'Heat 1' in html and first.name in html and second.name in html


@pytest.mark.parametrize('operation', ['sync', 'complete', 'remove'])
def test_gear_sync_cannot_confirm_a_team_for_the_other_athlete(db_session, operation):
    from services.gear_sharing import (
        build_gear_report,
        complete_one_sided_pairs,
        gear_roster_by_name,
        sync_all_gear_for_competitor,
    )
    t = make_tournament(db_session)
    e = make_event(db_session, t, 'Double Buck', stand_type='saw_hand', is_partnered=True)
    a, b = [make_pro_competitor(db_session, t, name, events=[e.id]) for name in ['Partner A', 'Partner B']]
    key = str(e.id)
    a.set_gear_sharing(key, 'using:' + b.name)
    if operation == 'sync':
        sync_all_gear_for_competitor(a, gear_roster_by_name([a, b]))
    elif operation == 'complete':
        complete_one_sided_pairs(t)
    else:
        sync_all_gear_for_competitor(b, gear_roster_by_name([a, b]), old_gear={key: 'using:' + a.name})
    assert b.get_gear_sharing() == {}
    assert a.get_gear_sharing() == {key: 'using:' + b.name}
    assert auto_populate_partners_from_gear(t)['updated'] == 0
    report = build_gear_report(t)
    assert len(report['confirmations']) == 1 and not report['confirmations'][0]['reciprocal']


@pytest.mark.parametrize('operation', ['sync', 'complete', 'edit'])
def test_loan_to_a_rival_preserves_separate_partner_confirmations(db_session, operation):
    from services.gear_sharing import (
        build_gear_report,
        complete_one_sided_pairs,
        event_gear_conflicts,
        gear_roster_by_name,
        sync_all_gear_for_competitor,
        sync_gear_bidirectional,
    )
    t = make_tournament(db_session)
    e = make_event(db_session, t, 'Double Buck', stand_type='saw_hand', is_partnered=True)
    people = [make_pro_competitor(db_session, t, name, events=[e.id])
              for name in ['Partner A', 'Partner B', 'Rival']]
    a, b, rival = people
    key = str(e.id)
    a.set_gear_sharing(key, 'using:' + b.name)
    b.set_gear_sharing(key, 'using:' + a.name)
    rival.set_gear_sharing(key, a.name)
    if operation == 'sync':
        sync_all_gear_for_competitor(rival, gear_roster_by_name(people))
    elif operation == 'complete':
        complete_one_sided_pairs(t)
    else:
        sync_gear_bidirectional(rival, a, key)
    assert a.get_gear_sharing() == {key: 'using:' + b.name}
    assert b.get_gear_sharing() == {key: 'using:' + a.name}
    assert event_gear_conflicts(e, people, [e]) == {a.id: {rival.id}, rival.id: {a.id}}
    assert auto_populate_partners_from_gear(t)['updated'] == 2
    report = build_gear_report(t)
    assert len(report['confirmations']) == 1 and report['confirmations'][0]['reciprocal']
    assert [g['member_count'] for g in report['pro_groups']] == [2]


def test_different_equipment_never_confirms_an_unrelated_loan(db_session):
    from services.gear_sharing import build_gear_report

    t = make_tournament(db_session)
    hot = make_event(db_session, t, 'Hot Saw', stand_type='hot_saw')
    cookie = make_event(db_session, t, 'Cookie Stack', stand_type='cookie_stack')
    a, b = [make_pro_competitor(db_session, t, name, events=[hot.id, cookie.id])
            for name in ['Saw A', 'Saw B']]
    a.set_gear_sharing(hot.id, b.name)
    b.set_gear_sharing(cookie.id, a.name)
    report = build_gear_report(t)
    assert len(report['pro_groups']) == report['stats']['unconfirmed'] == 2
    assert all(group['has_unconfirmed'] for group in report['pro_groups'])


@pytest.mark.parametrize('family, category', [
    ('obstacle_pole', 'category:op_saw'),
    ('cookie_stack', 'category:cookie_stack'),
    ('speed_climb', 'category:climbing'),
])
def test_report_groups_an_event_and_its_category_together(db_session, family, category):
    from services.gear_sharing import build_gear_report

    t = make_tournament(db_session)
    event = make_event(db_session, t, 'Field event', stand_type=family)
    a, b, c = [make_pro_competitor(db_session, t, name, events=[event.id])
               for name in ['First', 'Second', 'Third']]
    a.set_gear_sharing(event.id, b.name)
    c.set_gear_sharing(category, b.name)
    report = build_gear_report(t)
    assert [g['member_count'] for g in report['pro_groups']] == [3]


@pytest.mark.parametrize('division', ['pro', 'college'])
@pytest.mark.parametrize('operation', ['update', 'update-ajax', 'remove'])
def test_one_name_correction_preserves_the_other_borrowers(
        db_session, auth_client, division, operation):
    from services.gear_sharing import event_gear_conflicts

    t, event, people = _saw_users(db_session, division)
    owner, first, second, other = people
    key = 'Single Buck'  # Existing records can use an event's name.
    owner.set_gear_sharing(key, 'partners:' + first.name + '|Misspelled')
    first.set_gear_sharing(key, owner.name)
    db_session.commit()
    manager = f'/registration/{t.id}/{division}/gear-sharing/'
    response = auth_client.post(manager + operation, data={
        'competitor_id': owner.id, 'event_key': key,
        'original_partner': 'Misspelled', 'partner_name': second.name,
    })
    assert response.status_code == (200 if operation == 'update-ajax' else 302)
    db_session.expire_all()
    expected = {first.name} if operation == 'remove' else {first.name, second.name}
    assert set(gear_partner_names(owner.get_gear_sharing()[key])) == expected
    assert first.get_gear_sharing() == {key: owner.name}
    assert other.get_gear_sharing() == {}
    if operation != 'remove':
        assert second.get_gear_sharing() == {key: owner.name}
        assert second.id in event_gear_conflicts(event, people, [event])[first.id]
        stale = auth_client.post(manager + 'update-ajax', data={
            'competitor_id': owner.id, 'event_key': key,
            'original_partner': 'Misspelled', 'partner_name': other.name,
        })
        assert stale.status_code == 400
        assert set(gear_partner_names(owner.get_gear_sharing()[key])) == expected


@pytest.mark.parametrize('suffix', ['update', 'update-ajax'])
def test_correcting_a_partner_name_preserves_using(db_session, auth_client, suffix):
    t = make_tournament(db_session)
    event = make_event(db_session, t, 'Double Buck', stand_type='saw_hand', is_partnered=True)
    a, b = [make_pro_competitor(db_session, t, name, events=[event.id]) for name in ['Saw A', 'Saw B']]
    key = str(event.id)
    a.set_gear_sharing(key, 'using:Misspelled')
    db_session.commit()
    result = auth_client.post(f'/registration/{t.id}/pro/gear-sharing/' + suffix, data={
        'competitor_id': a.id, 'event_key': key,
        'original_partner': 'Misspelled', 'partner_name': b.name,
    })
    assert result.status_code == (200 if suffix == 'update-ajax' else 302)
    db_session.expire_all()
    assert a.get_gear_sharing() == {key: 'using:' + b.name}
    assert not b.get_gear_sharing()
    assert auto_populate_partners_from_gear(t)['updated'] == 0


@pytest.mark.parametrize('division', ['pro', 'college'])
@pytest.mark.parametrize('source', ['other-event', 'non-racing-lender', 'group'])
def test_cleaning_unentered_events_cannot_remove_a_shared_saw_in_use(
        db_session, division, source):
    from services.gear_sharing import cleanup_non_enrolled_gear_entries

    t, single, (owner, first, second, other) = _saw_users(db_session, division)
    double = make_event(db_session, t, 'Double Buck', event_type=division,
                        stand_type='saw_hand', is_partnered=True)
    if source == 'group':
        first.set_gear_sharing(double.id, 'group:one saw')
        second.set_gear_sharing(double.id, 'group:one saw')
    elif source == 'other-event':
        first.set_gear_sharing(double.id, second.name)
    else:
        owner.events_entered = '[]'
        owner.set_gear_sharing(single.id, f'partners:{first.name}|{second.name}')
    other.set_gear_sharing(double.id, 'using:' + first.name)
    db_session.flush()
    before = (first.get_gear_sharing(), second.get_gear_sharing(), owner.get_gear_sharing())
    result = cleanup_non_enrolled_gear_entries(t)
    assert result['cleaned'] == 1 and other.get_gear_sharing() == {}
    assert (first.get_gear_sharing(), second.get_gear_sharing(), owner.get_gear_sharing()) == before
    assert 'gear_non_enrolled_event' not in {i['code'] for i in build_preflight_report(t)['issues']}
    generate_event_heats(single)
    assert all(not {first.id, second.id} <= set(heat.get_competitors()) for heat in single.heats)

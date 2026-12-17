"""Authenticated, CSRF-protected rehearsal through the operator HTTP forms."""
import io
from html.parser import HTMLParser

import openpyxl
import pytest

from models import EventResult, User
from services.gear_sharing import gear_partner_names
from tests.conftest import make_event, make_tournament


class _FormInputs(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.values = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and attrs.get('name') and (
            attrs.get('type') == 'hidden'
            or (attrs.get('type') == 'checkbox' and 'checked' in attrs)
        ):
            self.values[attrs['name']] = attrs.get('value', 'on')


def _inputs(response):
    assert response.status_code == 200
    assert response.mimetype == 'text/html'
    return _FormInputs(response.get_data(as_text=True)).values


class _OperatorBrowser:
    """Give each HTTP request fresh Flask globals, as a deployed request has."""
    def __init__(self, app, session):
        self.app = app
        self.session = session
        self.client = app.test_client()

    def get(self, *args, **kwargs):
        kwargs['headers'] = {'Accept': 'text/html', **kwargs.get('headers', {})}
        with self.app.app_context():
            response = self.client.get(*args, **kwargs)
        self.session.expire_all()
        return response

    def post(self, *args, **kwargs):
        kwargs['headers'] = {'Accept': 'text/html', **kwargs.get('headers', {})}
        with self.app.app_context():
            response = self.client.post(*args, **kwargs)
        self.session.expire_all()
        return response


def _logged_in_judge(app, db_session, tmp_path, monkeypatch, tournament):
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', True)
    monkeypatch.setitem(app.config, 'WTF_CSRF_CHECK_DEFAULT', True)
    monkeypatch.setitem(app.config, 'UPLOAD_FOLDER', str(tmp_path))
    user = User(username=f'rehearsal_admin_{tournament.id}', role='admin')
    user.set_password('synthetic-rehearsal-password')
    db_session.add(user)
    db_session.commit()
    client = _OperatorBrowser(app, db_session)
    csrf = _inputs(client.get('/auth/login'))['csrf_token']
    login = client.post('/auth/login', data={
        'csrf_token': csrf, 'username': user.username, 'password': 'synthetic-rehearsal-password',
    })
    assert login.status_code == 302
    return client


def test_import_gear_generate_scratch_score_and_finalize(app, db_session, tmp_path, monkeypatch):
    # The rehearsal ends at local finalization; external synchronization has
    # its own pinned-contract verification and must not receive synthetic data.
    monkeypatch.setattr('routes.scoring._push_strathmark_results', lambda *args: None)
    tournament = make_tournament(db_session, '[REHEARSAL] Operator workflow')
    underhand = make_event(db_session, tournament, 'Underhand', gender='M', max_stands=4)
    springboard = make_event(db_session, tournament, 'Springboard',
                            stand_type='springboard', max_stands=4)
    climb = make_event(db_session, tournament, 'Pole Climb',
                      stand_type='speed_climb', max_stands=2, requires_dual_runs=True)
    client = _logged_in_judge(app, db_session, tmp_path, monkeypatch, tournament)

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    headers = ['Full Name', 'Gender', 'Email Address', "Men's Underhand",
               'Springboard (L)', 'Springboard (R)', 'Speed Climb', 'Are you sharing gear?',
               "If yes, provide your gear sharing partner's name and the events you are sharing..."]
    sheet.append(headers)
    names = ['Rehearsal Owner', 'Rehearsal First', 'Rehearsal Second', 'Rehearsal Newcomer']
    # The original four all declare the same item by the end of the edit.
    # A fifth entrant with independent gear makes a legal multi-cutter heat.
    names.append('Rehearsal Independent')
    for index, name in enumerate(names):
        sheet.append([name, 'Male', f'rehearsal-{index}@example.invalid', 'Yes',
                      'Yes' if index == 1 else 'No', 'No' if index == 1 else 'Yes',
                      'Yes', 'Yes' if index == 0 else 'No',
                      'SHARING Underhand with Rehearsal First and Rehearsal Second' if index == 0 else ''])
    upload = io.BytesIO()
    workbook.save(upload)
    upload.seek(0)
    import_url = f'/import/{tournament.id}/pro-entries'
    csrf = _inputs(client.get(import_url))['csrf_token']
    response = client.post(import_url, data={'csrf_token': csrf, 'file': (upload, 'rehearsal.xlsx')})
    assert response.status_code == 302
    review = client.get(response.location)
    assert all(name in review.get_data(as_text=True) for name in names)
    response = client.post(import_url + '/confirm', data={'csrf_token': _inputs(review)['csrf_token']})
    assert response.status_code == 302
    roster = {comp.name: comp for comp in tournament.pro_competitors.all()}
    assert set(roster) == set(names)
    assert EventResult.query.filter_by(event_id=underhand.id).count() == 5
    owner, first, second, newcomer = (roster[name] for name in names[:4])
    assert first.is_left_handed_springboard is True
    assert set(gear_partner_names(owner.get_gear_sharing()[str(underhand.id)])) == {first.name, second.name}

    response = client.post(f'/registration/{tournament.id}/pro/gear-sharing/update-ajax', data={
        'csrf_token': csrf, 'competitor_id': newcomer.id,
        'event_key': str(underhand.id), 'partner_name': owner.name,
    })
    assert response.status_code == 200 and response.get_json()['ok']
    assert set(gear_partner_names(owner.get_gear_sharing()[str(underhand.id)])) == {
        first.name, second.name, newcomer.name,
    }

    for event in (underhand, springboard, climb):
        response = client.post(
            f'/scheduling/{tournament.id}/event/{event.id}/generate-heats', data={'csrf_token': csrf},
        )
        assert response.status_code == 302
        assert event.heats.count() > 0
    sharing = {owner.id, first.id, second.id, newcomer.id}
    assert all(len(sharing.intersection(heat.get_competitors())) <= 1 for heat in underhand.heats.all())
    for heat in springboard.heats.all():
        if first.id in heat.get_competitors():
            assert heat.get_stand_for_competitor(first.id) == 4
    climb_stands = {comp.id: {} for comp in roster.values()}
    for heat in climb.heats.all():
        for comp_id in heat.get_competitors():
            climb_stands[comp_id][heat.run_number] = heat.get_stand_for_competitor(comp_id)
    assert all(stands[1] != stands[2] for stands in climb_stands.values())

    preview = client.get(
        f'/scoring/{tournament.id}/competitor/{second.id}/scratch-preview?competitor_type=pro',
    )
    scratch_fields = _inputs(preview)
    response = client.post(
        f'/scoring/{tournament.id}/competitor/{second.id}/scratch-confirm', data=scratch_fields,
    )
    assert response.status_code == 302
    db_session.expire_all()
    with client.client.session_transaction() as browser_session:
        messages = browser_session.get('_flashes', [])
    assert second.status == 'scratched', (response.location, messages)
    cleaned = client.post(
        f'/registration/{tournament.id}/pro/gear-sharing/cleanup-scratched',
        data={'csrf_token': scratch_fields['csrf_token']},
    )
    assert cleaned.status_code == 302
    assert set(gear_partner_names(owner.get_gear_sharing()[str(underhand.id)])) == {first.name, newcomer.name}
    assert all(second.id not in heat.get_competitors()
               for event in (underhand, springboard, climb) for heat in event.heats.all())

    async_headers = {'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'}

    def save(heat, values):
        url = f'/scoring/{tournament.id}/heat/{heat.id}/enter'
        fields = _inputs(client.get(url))
        assert fields['request_id'] and fields['heat_identity'] and fields['scoring_state_digest']
        return client.post(url, data={**fields, **values}, headers=async_headers)

    multi_heat = next(heat for heat in underhand.heats.all() if len(heat.get_competitors()) > 1)
    comp_id = roster['Rehearsal Independent'].id
    assert comp_id in multi_heat.get_competitors()
    saved = save(multi_heat, {f't1_run1_{comp_id}': '10', f't2_run1_{comp_id}': '10'})
    assert saved.status_code == 200 and saved.get_json()['category'] == 'warning'
    assert multi_heat.status != 'completed' and not underhand.is_finalized
    refused = client.post(f'/scoring/{tournament.id}/event/{underhand.id}/finalize',
                          data={'csrf_token': csrf}, headers=async_headers)
    assert refused.status_code == 409 and refused.get_json()['ok'] is False

    for event in (underhand, springboard, climb):
        for heat in event.heats.all():
            if not heat.get_competitors():
                assert heat.status == 'completed'
                continue
            values = {}
            run = 'run2' if heat.run_number == 2 else 'run1'
            for competitor_id in heat.get_competitors():
                if event.id == underhand.id and competitor_id == newcomer.id:
                    values.update({f'status_{competitor_id}': 'dnf',
                                   f'reason_{competitor_id}': 'Synthetic non-finish'})
                else:
                    values.update({f't1_{run}_{competitor_id}': '12', f't2_{run}_{competitor_id}': '12'})
            saved = save(heat, values)
            assert saved.status_code == 200 and saved.get_json()['ok']
            assert heat.status == 'completed'
        assert event.is_finalized
        results_page = client.get(f'/scoring/{tournament.id}/event/{event.id}/results')
        assert results_page.status_code == 200
        assert 'Rehearsal Owner' in results_page.get_data(as_text=True)
        finalized = client.post(f'/scoring/{tournament.id}/event/{event.id}/finalize',
                                data={'csrf_token': csrf}, headers=async_headers)
        assert finalized.status_code == 200 and finalized.get_json()['ok']
    non_finish = EventResult.query.filter_by(event_id=underhand.id, competitor_id=newcomer.id).one()
    assert non_finish.status == 'dnf' and non_finish.result_value is None
    from scripts.audit_tournament_workflows import audit_session
    assert audit_session(db_session)['findings'] == []


@pytest.mark.parametrize('resolution', ['owner', 'group', 'no_additional_loan'])
def test_missing_gear_answer_survives_upload_and_needs_a_judge(
        app, db_session, tmp_path, monkeypatch, resolution):
    """An inferred reciprocal alone cannot explain the entrant's Yes answer."""
    from services.gear_sharing import build_gear_report
    from services.heat_generator import HeatGenerationSafetyError, generate_event_heats
    from services.preflight import build_preflight_report
    from services.schedule_generation import (
        ScheduleReadinessError,
        generate_tournament_schedule_artifacts,
    )

    tournament = make_tournament(db_session, '[REHEARSAL] Gear review')
    event = make_event(db_session, tournament, 'Cookie Stack', stand_type='cookie_stack', max_stands=5)
    judge = _logged_in_judge(app, db_session, tmp_path, monkeypatch, tournament)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(['Full Name', 'Gender', 'Email Address', 'Cookie Stack', 'Are you sharing gear?',
                  "If yes, provide your gear sharing partner's name and the events you are sharing..."])
    for i, (name, answer, notes) in enumerate([
        ('Cedar Owner', 'Yes', 'SHARING Cookie Saw with Pine Borrower'),
        ('Pine Borrower', 'Yes', ''),
        ('Oak Independent', 'No', ''),
    ]):
        sheet.append([name, 'Male', f'gear-{i}@example.invalid', 'Yes', answer, notes])
    upload = io.BytesIO()
    workbook.save(upload)
    workbook.close()
    upload.seek(0)
    url = f'/import/{tournament.id}/pro-entries'
    csrf = _inputs(judge.get(url))['csrf_token']
    response = judge.post(url, data={'csrf_token': csrf, 'file': (upload, 'gear.xlsx')})
    review = judge.get(response.location)
    assert 'Missing gear details' in review.get_data(as_text=True)
    assert judge.post(url + '/confirm', data={'csrf_token': csrf}).status_code == 302
    people = {c.name: c for c in tournament.pro_competitors.all()}
    owner, borrower = people['Cedar Owner'], people['Pine Borrower']
    key = str(event.id)
    assert borrower.get_gear_sharing()[key] == owner.name
    manager = f'/registration/{tournament.id}/pro/gear-sharing'
    assert judge.post(manager + '/parse', data={'csrf_token': csrf}).status_code == 302
    assert build_gear_report(tournament)['missing_details'] == [borrower]
    blockers = build_preflight_report(tournament)['pre_generation_blocking']
    assert [(i['code'], i['competitor_ids']) for i in blockers] == [('gear_missing_details', [borrower.id])]
    with pytest.raises(ScheduleReadinessError, match='gear_missing_details'):
        generate_tournament_schedule_artifacts(tournament.id)
    with pytest.raises(HeatGenerationSafetyError, match='Pine Borrower'):
        generate_event_heats(event)
    # End this direct service call before handing the tournament lock to
    # another database connection, just as Flask would at request teardown.
    db_session.rollback()
    build = f'/scheduling/{tournament.id}/event/{event.id}/generate-heats'
    assert judge.post(build, data={'csrf_token': csrf}).status_code == 302
    assert event.heats.count() == 0
    html = judge.get(manager).get_data(as_text=True)
    assert 'Confirm missing gear declarations' in html
    assert 'Confirm no additional loan' in html
    action = '/update'
    form = {'csrf_token': csrf, 'competitor_id': borrower.id}
    if resolution == 'group':
        action = '/group-create'
        form.update(group_name='cookie-1', event_key=key, competitor_ids=[owner.id, borrower.id])
    elif resolution == 'owner':
        form.update(event_key=key, partner_name=owner.name)
    else:
        form.update(review_action='no_missing_loan')
    assert judge.post(manager + action, data=form).status_code == 302
    assert not build_preflight_report(tournament)['pre_generation_blocking']
    assert not build_gear_report(tournament)['missing_details']
    assert owner.gear_sharing_details == 'SHARING Cookie Saw with Pine Borrower'
    assert borrower.get_gear_sharing()[key] == ('group:cookie-1' if resolution == 'group' else owner.name)
    assert judge.post(build, data={'csrf_token': csrf}).status_code == 302
    heats = [set(h.get_competitors()) for h in event.heats.all()]
    assert len(heats) == 2
    assert set.union(*heats) == {c.id for c in people.values()}
    assert all(not {owner.id, borrower.id} <= heat for heat in heats)

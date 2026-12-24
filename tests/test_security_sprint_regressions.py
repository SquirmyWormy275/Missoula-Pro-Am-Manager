"""Regression tests for security, RBAC, tenant-scoping, CSRF, and CORS fixes."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from database import db
from models import Event, Heat, Tournament, User
from models.competitor import ProCompetitor
from models.wood_config import WoodConfig
from tests.test_security_cloud_regressions import _login_as
from tests.test_security_cloud_regressions import security_app as security_app  # noqa: F401


def _create_user(app, username: str, role: str, password: str = 'long-test-password', tournament_id=None) -> int:
    with app.app_context():
        user = User(username=username, role=role, tournament_id=tournament_id)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        return user.id


def _create_other_tournament(app, name: str = 'Other Secret Tournament', year: int = 2028) -> int:
    with app.app_context():
        other = Tournament(name=name, year=year, status='setup')
        db.session.add(other)
        db.session.commit()
        return other.id


# ---------------------------------------------------------------------------
# 1. Open redirect protection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'evil_referrer',
    ['https://evil.example/phish', '//evil.example/phish', '/\\evil.example/', 'https://['],
)
def test_scoring_csrf_error_cannot_redirect_off_origin(security_app, evil_referrer):
    app = security_app
    with app.app_context():
        event = Event(
            tournament_id=app.config['TID'],
            name='Underhand',
            event_type='pro',
            scoring_type='time',
            gender='M',
        )
        db.session.add(event)
        db.session.flush()
        heat = Heat(event_id=event.id, heat_number=1, run_number=1, status='pending')
        db.session.add(heat)
        db.session.commit()
        heat_id = heat.id

    client = _login_as(app, app.config['ADMIN_ID'])
    app.config.update(WTF_CSRF_ENABLED=True, WTF_CSRF_CHECK_DEFAULT=True)
    path = f'/scoring/{app.config["TID"]}/heat/{heat_id}/enter'
    resp = client.post(path, headers={'Referer': evil_referrer}, follow_redirects=False)
    assert resp.status_code == 302
    assert resp.location == path


@pytest.mark.parametrize(
    'evil_referrer',
    ['https://evil.example/phish', '//evil.example/phish', '/\\evil.example/'],
)
def test_demo_routes_cannot_redirect_off_origin(security_app, evil_referrer):
    app = security_app
    client = _login_as(app, app.config['ADMIN_ID'])

    # Clear when no demo exists hits the early redirect path
    resp_clear = client.post('/demo/clear', headers={'Referer': evil_referrer}, follow_redirects=False)
    assert resp_clear.status_code == 302
    assert resp_clear.location == '/judge'

    # Generate when a demo already exists hits the duplicate-demo redirect path
    with app.app_context():
        demo = Tournament(name='[DEMO] Existing', year=2026)
        db.session.add(demo)
        db.session.commit()

    resp_gen = client.post('/demo/generate', headers={'Referer': evil_referrer}, follow_redirects=False)
    assert resp_gen.status_code == 302
    assert resp_gen.location == '/judge'


@pytest.mark.parametrize(
    'evil_referrer',
    ['https://evil.example/phish', '//evil.example/phish', '/\\evil.example/'],
)
def test_recompute_saw_blocks_cannot_redirect_off_origin(security_app, evil_referrer):
    app = security_app
    client = _login_as(app, app.config['ADMIN_ID'])
    tid = app.config['TID']
    resp = client.post(
        f'/scheduling/{tid}/heats/recompute-saw-blocks',
        headers={'Referer': evil_referrer},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.location == f'/scheduling/{tid}/events'


# ---------------------------------------------------------------------------
# 2. Scorer & registrar default login redirect (no 403 Forbidden)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('role', ['scorer', 'registrar'])
@pytest.mark.parametrize('scoped', [False, True])
def test_scorer_and_registrar_login_lands_on_accessible_page(security_app, role, scoped):
    app = security_app
    tid = app.config['TID']
    username = f'login-{role}-{scoped}'
    _create_user(app, username, role, password='valid-password-123', tournament_id=tid if scoped else None)

    client = app.test_client()
    resp = client.post(
        '/auth/login',
        data={'username': username, 'password': 'valid-password-123'},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    if role == 'scorer':
        assert resp.location == f'/scheduling/{tid}/events'
    else:
        assert resp.location == f'/registration/{tid}/college'

    landed = client.get(resp.location)
    assert landed.status_code == 200


@pytest.mark.parametrize('role', ['scorer', 'registrar'])
def test_scorer_and_registrar_login_without_tournaments_falls_back_to_portal(security_app, role):
    app = security_app
    with app.app_context():
        ProCompetitor.query.delete()
        from models import Team
        Team.query.delete()
        Tournament.query.delete()
        db.session.commit()

    username = f'notourney-{role}'
    _create_user(app, username, role, password='valid-password-123')
    client = app.test_client()
    resp = client.post(
        '/auth/login',
        data={'username': username, 'password': 'valid-password-123'},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.location == '/portal/'
    assert client.get(resp.location).status_code == 200


# ---------------------------------------------------------------------------
# 3. CSRF exemption on scoring.repair_points
# ---------------------------------------------------------------------------


def test_repair_points_is_csrf_exempt_when_csrf_enabled(security_app):
    app = security_app
    app.config.update(WTF_CSRF_ENABLED=True, WTF_CSRF_CHECK_DEFAULT=True)
    client = _login_as(app, app.config['ADMIN_ID'])
    resp = client.post(f'/scoring/admin/repair-points/{app.config["TID"]}')
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload['ok'] is True


# ---------------------------------------------------------------------------
# 4. Tournament-scoping enforcement
# ---------------------------------------------------------------------------


def test_judge_dashboard_filters_to_scoped_tournament(security_app):
    app = security_app
    other_id = _create_other_tournament(app, name='Unrelated Rival Show', year=2029)
    scoped_judge_id = _create_user(app, 'scoped-judge-dash', 'judge', tournament_id=app.config['TID'])
    client = _login_as(app, scoped_judge_id)

    resp = client.get('/judge')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'Security tournament' in html
    assert 'Unrelated Rival Show' not in html
    assert f'/tournament/{other_id}' not in html


def test_new_tournament_rejects_scoped_account(security_app):
    app = security_app
    scoped_judge_id = _create_user(app, 'scoped-judge-new', 'judge', tournament_id=app.config['TID'])
    client = _login_as(app, scoped_judge_id)

    assert client.get('/tournament/new').status_code == 403
    assert client.post('/tournament/new', data={'name': 'Injected', 'year': '2030'}).status_code == 403
    with app.app_context():
        assert Tournament.query.filter_by(name='Injected').first() is None

    # Unscoped admin retains access
    admin_client = _login_as(app, app.config['ADMIN_ID'])
    assert admin_client.get('/tournament/new').status_code == 200


def test_woodboss_history_and_copy_from_enforce_scope(security_app):
    app = security_app
    other_id = _create_other_tournament(app, name='Other Wood Show', year=2029)
    with app.app_context():
        db.session.add(
            WoodConfig(
                tournament_id=other_id,
                config_key='log_general',
                species='Cottonwood',
                size_value=14.0,
                size_unit='in',
            )
        )
        db.session.commit()

    scoped_judge_id = _create_user(app, 'scoped-judge-wood', 'judge', tournament_id=app.config['TID'])
    client = _login_as(app, scoped_judge_id)

    # /woodboss/history only shows assigned tournament
    hist = client.get('/woodboss/history')
    assert hist.status_code == 200
    hist_html = hist.get_data(as_text=True)
    assert 'Security tournament' in hist_html
    assert 'Other Wood Show' not in hist_html

    # /woodboss/<tid>/config dropdown does not leak other tournament
    cfg = client.get(f'/woodboss/{app.config["TID"]}/config')
    assert cfg.status_code == 200
    assert 'Other Wood Show' not in cfg.get_data(as_text=True)

    # /woodboss/<tid>/config/copy-from rejects cross-tournament source_tid
    copy_resp = client.post(
        f'/woodboss/{app.config["TID"]}/config/copy-from',
        data={'source_tid': str(other_id)},
    )
    assert copy_resp.status_code == 403
    with app.app_context():
        assert WoodConfig.query.filter_by(tournament_id=app.config['TID']).count() == 0


def test_demo_routes_reject_scoped_account(security_app):
    app = security_app
    scoped_admin_id = _create_user(app, 'scoped-admin-demo', 'admin', tournament_id=app.config['TID'])
    client = _login_as(app, scoped_admin_id)

    assert client.post('/demo/generate').status_code == 403
    assert client.post('/demo/clear').status_code == 403


def test_demo_generate_and_clear_work_without_sys_path_mutation(security_app):
    import sys

    app = security_app
    admin_client = _login_as(app, app.config['ADMIN_ID'])
    sys_path_before = list(sys.path)

    gen_resp = admin_client.post('/demo/generate', follow_redirects=False)
    assert gen_resp.status_code == 302
    assert list(sys.path) == sys_path_before
    with app.app_context():
        assert Tournament.query.filter(Tournament.name.like('[DEMO] %')).count() == 1

    clear_resp = admin_client.post('/demo/clear', follow_redirects=False)
    assert clear_resp.status_code == 302
    with app.app_context():
        assert Tournament.query.filter(Tournament.name.like('[DEMO] %')).count() == 0


def test_headshots_enforce_tournament_scope(security_app, tmp_path):
    app = security_app
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    headshots_dir = tmp_path / 'headshots'
    headshots_dir.mkdir(parents=True, exist_ok=True)
    (headshots_dir / 'own.png').write_bytes(b'\x89PNG\r\n\x1a\nown')
    (headshots_dir / 'other.png').write_bytes(b'\x89PNG\r\n\x1a\nother')
    (headshots_dir / 'orphan.png').write_bytes(b'\x89PNG\r\n\x1a\norphan')

    other_id = _create_other_tournament(app, name='Other Headshot Show', year=2029)
    with app.app_context():
        own_comp = db.session.get(ProCompetitor, app.config['CID'])
        own_comp.headshot_filename = 'own.png'
        other_comp = ProCompetitor(
            tournament_id=other_id,
            name='Other Pro',
            gender='M',
            headshot_filename='other.png',
        )
        db.session.add(other_comp)
        db.session.commit()

    scoped_reg_id = _create_user(app, 'scoped-reg-hs', 'registrar', tournament_id=app.config['TID'])
    scoped_client = _login_as(app, scoped_reg_id)

    assert scoped_client.get('/registration/headshots/own.png').status_code == 200
    assert scoped_client.get('/registration/headshots/other.png').status_code == 403
    assert scoped_client.get('/registration/headshots/orphan.png').status_code == 404
    assert scoped_client.get('/registration/headshots/missing.png').status_code == 404

    # Unscoped admin can still view both
    admin_client = _login_as(app, app.config['ADMIN_ID'])
    assert admin_client.get('/registration/headshots/own.png').status_code == 200
    assert admin_client.get('/registration/headshots/other.png').status_code == 200


# ---------------------------------------------------------------------------
# 5. Raw exception leak prevention in repair_points
# ---------------------------------------------------------------------------


def test_repair_points_does_not_leak_raw_exception(security_app):
    app = security_app
    client = _login_as(app, app.config['ADMIN_ID'])
    with patch(
        'services.scoring_engine._rebuild_individual_points',
        side_effect=RuntimeError('sensitive-internal-sql-details'),
    ):
        resp = client.post(f'/scoring/admin/repair-points/{app.config["TID"]}')

    assert resp.status_code == 500
    payload = resp.get_json()
    assert payload == {'ok': False, 'message': 'Repair failed due to an internal error.'}
    assert 'sensitive-internal-sql-details' not in resp.get_data(as_text=True)


# ---------------------------------------------------------------------------
# 6. CORS headers on both /api/public/* and /api/v1/public/*
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('prefix', ['/api', '/api/v1'])
def test_public_api_cors_headers_consistent_across_versions(security_app, prefix):
    app = security_app
    resp = app.test_client().get(f'{prefix}/public/tournaments/{app.config["TID"]}/standings')
    assert resp.status_code == 200
    assert resp.headers.get('Access-Control-Allow-Origin') == '*'
    assert resp.headers.get('Access-Control-Allow-Methods') == 'GET, OPTIONS'
    assert resp.headers.get('Access-Control-Allow-Headers') == 'Content-Type'


# ---------------------------------------------------------------------------
# 7. Auth gate on /health/diag and /strathmark/status
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('path', ['/health/diag', '/strathmark/status'])
def test_diagnostic_and_strathmark_routes_require_judge_auth(security_app, path):
    app = security_app
    anon = app.test_client()
    assert anon.get(path).status_code == 302

    admin_client = _login_as(app, app.config['ADMIN_ID'])
    assert admin_client.get(path).status_code == 200

"""The shadow drill assigns its real judge only to its synthetic tournament."""

import json

import pytest

from database import db
from models import ShadowSettlementOutbox, Tournament, User
from recovery_drills.shadow import seed_shadow
from recovery_drills.worker import seed
from tests.db_test_utils import create_test_app, drop_test_db


@pytest.fixture()
def app():
    application, db_handle = create_test_app(use_migrations=True)
    try:
        yield application
    finally:
        with application.app_context():
            db.session.remove()
            db.engine.dispose()
        drop_test_db(db_handle)


def test_shadow_seed_uses_exact_tournament_authority(app, monkeypatch, tmp_path):
    monkeypatch.setitem(app.config, 'TESTING', False)
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', True)
    original = seed(app)
    with app.app_context():
        before = {u.id: (u.role, u.tournament_id) for u in db.session.query(User)}
        actor = db.session.get(User, 1)
        assert actor.can_access_tournament(original['tournament'])
        assert not actor.can_access_tournament(original['other_tournament'])

    seed_shadow(app, {'private': str(tmp_path)})

    with app.app_context():
        tournament = db.session.query(Tournament).filter_by(
            name='[SYNTHETIC RECOVERY] Shadow').one()
        actor = db.session.get(User, 1)
        assert actor.role == User.ROLE_JUDGE
        assert actor.can_access_tournament(tournament.id)
        assert not actor.can_access_tournament(original['tournament'])
        assert not actor.can_access_tournament(original['other_tournament'])
        assert {u.id: (u.role, u.tournament_id) for u in db.session.query(User) if u.id != 1} == {
            key: value for key, value in before.items() if key != 1}
        result = json.loads((tmp_path / 'shadow-fixture.json').read_text())
        outbox = db.session.get(ShadowSettlementOutbox, result['outbox_id'])
        assert outbox is not None
        assert result['actor'] == actor.shadow_actor_id
        assert json.loads(outbox.payload_json) == result['payload']


@pytest.mark.parametrize(('field', 'value'), [
    ('username', 'not-the-synthetic-judge'),
    ('role', User.ROLE_ADMIN),
    ('is_active_user', False),
    ('tournament_id', None),
])
def test_shadow_seed_refuses_an_unexpected_actor(app, tmp_path, field, value):
    seed(app)
    with app.app_context():
        actor = db.session.get(User, 1)
        setattr(actor, field, value)
        db.session.commit()
        before = [(t.id, t.name) for t in db.session.query(Tournament)]
        scope = actor.tournament_id
    with pytest.raises(ValueError, match='assigned synthetic lab judge'):
        seed_shadow(app, {'private': str(tmp_path)})
    with app.app_context():
        assert [(t.id, t.name) for t in db.session.query(Tournament)] == before
        assert db.session.get(User, 1).tournament_id == scope
    assert not (tmp_path / 'shadow-fixture.json').exists()

"""Admin scoring cache repair route."""
from __future__ import annotations

import logging

from flask import jsonify
from flask_login import current_user

import routes.scoring as _scoring_pkg
import services.scoring_engine as engine
from database import db
from models import Tournament
from models.competitor import CollegeCompetitor
from models.team import Team
from routes.scoring import scoring_bp
from routes.scoring.helpers import _current_user_id
from services.audit import log_action
from services.cache_invalidation import invalidate_tournament_caches
from services.flight_builder import serialize_sqlite_schedule_writer

logger = logging.getLogger(__name__)


@scoring_bp.route('/admin/repair-points/<int:tournament_id>', methods=['POST'])
@serialize_sqlite_schedule_writer
def repair_points(tournament_id: int):
    """Rebuild every individual_points and team total_points cache from EventResult.

    Admin role required (not just judge). Returns JSON and logs an audit entry.
    """
    if not (
        current_user
        and current_user.is_authenticated
        and getattr(current_user, 'role', None) == 'admin'
    ):
        return jsonify({'ok': False, 'message': 'Admin role required.'}), 403

    tournament = db.get_or_404(Tournament, tournament_id)
    tournament = _scoring_pkg.lock_tournament_schedule(tournament)

    competitors = CollegeCompetitor.query.filter_by(tournament_id=tournament_id).all()
    competitor_ids = [c.id for c in competitors]
    teams = Team.query.filter_by(tournament_id=tournament_id).all()

    try:
        with db.session.begin_nested():
            engine._rebuild_individual_points(competitor_ids)
            for team in teams:
                team.recalculate_points()
        db.session.commit()
    except Exception:
        db.session.rollback()
        logger.exception('repair_points failed for tournament %s', tournament_id)
        return jsonify({'ok': False, 'message': 'Repair failed due to an internal error.'}), 500

    invalidate_tournament_caches(tournament_id)
    log_action('points_cache_rebuilt', 'tournament', tournament_id, {
        'competitors_rebuilt': len(competitor_ids),
        'teams_rebuilt': len(teams),
        'judge_user_id': _current_user_id(),
    })

    return jsonify({
        'ok': True,
        'tournament_id': tournament_id,
        'tournament_name': tournament.name,
        'competitors_rebuilt': len(competitor_ids),
        'teams_rebuilt': len(teams),
        'message': (
            f'Rebuilt {len(competitor_ids)} competitor(s) and '
            f'{len(teams)} team(s) for {tournament.name}.'
        ),
    })

"""Heat result entry, heat edit locking, and 30-second undo routes."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from flask import (
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import or_

import config
import routes.scoring as _scoring_pkg
from database import db
from models import Event, EventResult, Heat, Tournament
from routes.api import write_limit
from routes.scoring import scoring_bp
from routes.scoring.helpers import (
    _competitor_lookup,
    _current_user_can_score_tournament,
    _current_user_id,
    _existing_results,
    _heat_for_tournament_or_404,
    _is_async,
    _json_error,
    _normalized_heat_competitor_ids,
)
from routes.scoring.offline_replay import (
    _offline_context,
    _offline_final_html_sha256,
    _offline_schedule_snapshot,
)
from services.cache_invalidation import invalidate_tournament_caches
from services.flight_builder import serialize_sqlite_schedule_writer
from services.scoring_workflow import (
    heat_scoring_state_digest,
    heat_submission_identity,
)
from services.time_utils import utc_now_naive

logger = logging.getLogger(__name__)


def _acquire_heat_edit_lock(heat: Heat, user_id: int) -> tuple[Heat, bool]:
    """Atomically acquire an available heat lock without an ORM version race."""
    if heat.is_locked():
        return heat, heat.locked_by_user_id == user_id

    heat_id = heat.id
    now = utc_now_naive()
    expired_before = now - timedelta(seconds=config.HEAT_LOCK_TTL_SECONDS)
    updated = (
        Heat.query.filter(Heat.id == heat_id)
        .filter(
            or_(
                Heat.locked_by_user_id.is_(None),
                Heat.locked_at.is_(None),
                Heat.locked_at <= expired_before,
            )
        )
        .update(
            {
                Heat.locked_by_user_id: user_id,
                Heat.locked_at: now,
                Heat.version_id: Heat.version_id + 1,
            },
            synchronize_session=False,
        )
    )
    db.session.commit()
    db.session.expire_all()
    current_heat = db.session.get(Heat, heat_id, populate_existing=True)
    if current_heat is None:
        abort(404)
    return current_heat, bool(updated) or (
        current_heat.is_locked()
        and current_heat.locked_by_user_id == user_id
    )


def _save_heat_results_submission(
    tournament_id: int, heat: Heat, event: Event,
) -> dict[str, Any]:
    """Route-level shim wrapping services.scoring_workflow.save_heat_results_submission."""
    posted_tournament_id = request.form.get('tournament_id', type=int)
    posted_heat_id = request.form.get('heat_id', type=int)
    posted_role = str(request.form.get('issuer_role') or '').strip()
    if (
        (posted_tournament_id is not None and posted_tournament_id != tournament_id)
        or (posted_heat_id is not None and posted_heat_id != heat.id)
        or (posted_role and posted_role != getattr(current_user, 'role', None))
    ):
        return {
            'ok': False,
            'category': 'error',
            'message': 'This queued score is bound to another user role, tournament, or heat.',
            'error_code': 'authorization_denied',
            'redirect_url': url_for(
                'scoring.enter_heat_results',
                tournament_id=tournament_id,
                heat_id=heat.id,
            ),
            'status_code': 403,
        }
    outcome = _scoring_pkg.save_heat_results_submission(
        tournament_id=tournament_id,
        heat=heat,
        event=event,
        form_data=request.form,
        judge_user_id=_current_user_id(),
    )
    redirect_kind = outcome.pop('redirect_kind')
    redirect_event_id = outcome.pop('redirect_event_id')
    redirect_heat_id = outcome.pop('redirect_heat_id')
    if redirect_kind == 'mark_assignment':
        outcome['redirect_url'] = url_for(
            'scheduling.assign_marks',
            tournament_id=tournament_id,
            event_id=redirect_event_id,
        )
    elif redirect_kind == 'heat_entry':
        outcome['redirect_url'] = url_for(
            'scoring.enter_heat_results',
            tournament_id=tournament_id,
            heat_id=redirect_heat_id,
        )
    else:
        outcome['redirect_url'] = url_for(
            'scoring.event_results',
            tournament_id=tournament_id,
            event_id=redirect_event_id,
        )
    if outcome.get('undo_token'):
        session[f'undo_heat_{heat.id}'] = outcome.pop('undo_token')
    return outcome


@scoring_bp.route('/<int:tournament_id>/heat/<int:heat_id>/enter', methods=['GET', 'POST'])
@login_required
@write_limit('60 per minute')
def enter_heat_results(tournament_id: int, heat_id: int):
    if not _current_user_can_score_tournament(tournament_id):
        if _is_async():
            return _json_error(
                'authorization_denied',
                'Your current account cannot score this tournament.',
                403,
            )
        abort(403)
    tournament = db.get_or_404(Tournament, tournament_id)
    heat = _heat_for_tournament_or_404(tournament_id, heat_id)
    event = heat.event

    if request.method == 'POST':
        outcome = _scoring_pkg._save_heat_results_submission(
            tournament_id=tournament_id, heat=heat, event=event,
        )
        if _is_async():
            payload: dict[str, Any] = {
                k: outcome[k] for k in (
                    'ok',
                    'message',
                    'redirect_url',
                    'category',
                    'undo_heat_id',
                    'receipt',
                    'receipt_replayed',
                ) if k in outcome
            }
            if outcome.get('error_code'):
                payload['error'] = {
                    'code': outcome['error_code'],
                    'message': outcome['message'],
                }
            return jsonify(payload), outcome['status_code']
        flash(outcome['message'], outcome['category'])
        redirect_url = outcome['redirect_url']
        if outcome.get('undo_heat_id'):
            redirect_url += f'?undo_heat={outcome["undo_heat_id"]}'
        return redirect(redirect_url)

    schedule_fingerprint, _schedule_heats = _offline_schedule_snapshot(tournament_id)
    preparing_offline = request.args.get('offline_prepare') == '1'
    if preparing_offline and request.args.get('prepared_schedule') != schedule_fingerprint:
        return Response(
            'Schedule changed while the offline package was being prepared.',
            status=409,
            mimetype='text/plain',
        )

    user_id = _current_user_id()
    lock_owner = None
    lock_blocked = False
    if user_id and not preparing_offline:
        heat, lock_acquired = _acquire_heat_edit_lock(heat, user_id)
        if not lock_acquired:
            lock_blocked = True
            from models.user import User
            locker = db.session.get(User, heat.locked_by_user_id)
            lock_owner = locker.username if locker else f'User #{heat.locked_by_user_id}'

    competitor_ids = _normalized_heat_competitor_ids(heat)
    comp_lookup = _competitor_lookup(event, competitor_ids)
    result_lookup = _existing_results(event, competitor_ids)

    run1_results: dict[int, float | None] = {}
    if event.requires_dual_runs and heat.run_number == 2:
        run1_heat = Heat.query.filter_by(
            event_id=event.id, heat_number=heat.heat_number, run_number=1,
        ).first()
        if run1_heat:
            r1_results = _existing_results(event, competitor_ids)
            run1_results = {
                cid: r.run1_value
                for cid, r in r1_results.items()
                if r.run1_value is not None
            }

    competitors = []
    for comp_id in competitor_ids:
        comp = comp_lookup.get(comp_id)
        result = result_lookup.get(comp_id)
        if comp:
            competitors.append({
                'id': comp_id,
                'name': comp.display_name,
                'stand': heat.get_stand_for_competitor(comp_id),
                'headshot': getattr(comp, 'headshot_filename', None),
                'existing_result': result.result_value if result else None,
                'existing_run1': result.run1_value if result else None,
                'existing_run2': result.run2_value if result else None,
                'existing_run3': result.run3_value if result else None,
                'existing_tiebreak': result.tiebreak_value if result else None,
                'existing_t1_run1': float(result.t1_run1) if result and result.t1_run1 is not None else None,
                'existing_t2_run1': float(result.t2_run1) if result and result.t2_run1 is not None else None,
                'existing_t1_run2': float(result.t1_run2) if result and result.t1_run2 is not None else None,
                'existing_t2_run2': float(result.t2_run2) if result and result.t2_run2 is not None else None,
                'existing_status': result.status if result else 'completed',
                'existing_status_reason': result.status_reason if result else None,
                'run1_context': run1_results.get(comp_id),
            })

    next_heat = (
        Heat.query.filter_by(event_id=event.id, status='pending')
        .filter(Heat.id != heat.id)
        .order_by(Heat.heat_number, Heat.run_number)
        .first()
    )
    next_heat_url = (
        url_for('scoring.enter_heat_results', tournament_id=tournament_id, heat_id=next_heat.id)
        if next_heat else None
    )

    offline_context = _offline_context(tournament_id, schedule_fingerprint)
    rendered = render_template(
        'scoring/enter_heat.html',
        tournament=tournament,
        heat=heat,
        event=event,
        competitors=competitors,
        heat_version=heat.version_id,
        score_request_id=str(uuid4()),
        heat_identity=heat_submission_identity(heat),
        scoring_state_digest=heat_scoring_state_digest(
            heat, event, result_lookup.values(),
        ),
        offline_context=offline_context,
        next_heat_url=next_heat_url,
        lock_blocked=lock_blocked,
        lock_owner=lock_owner,
    )
    response = current_app.make_response(rendered)
    if preparing_offline:
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-ProAm-Offline-Build'] = offline_context['application_build']
        response.headers['X-ProAm-Offline-Schedule'] = offline_context['schedule_fingerprint']
        response.headers['X-ProAm-Offline-Tournament'] = str(tournament_id)
        response.headers['X-ProAm-Offline-Issuer'] = str(offline_context['issuer_user_id'])
        response.headers['X-ProAm-Offline-Role'] = offline_context['issuer_role']
        response.headers['X-ProAm-Offline-Content-SHA256'] = _offline_final_html_sha256(response)
    return response


@scoring_bp.route('/<int:tournament_id>/heat/<int:heat_id>/release-lock', methods=['POST'])
@login_required
def release_heat_lock(tournament_id: int, heat_id: int):
    heat = _heat_for_tournament_or_404(tournament_id, heat_id)
    user_id = _current_user_id()
    if user_id:
        heat.release_lock(user_id)
        db.session.commit()
    if _is_async():
        return jsonify({'ok': True})
    return redirect(url_for(
        'scoring.event_results', tournament_id=tournament_id, event_id=heat.event_id,
    ))


@scoring_bp.route('/<int:tournament_id>/heat/<int:heat_id>/undo', methods=['POST'])
@login_required
@serialize_sqlite_schedule_writer
def undo_heat_save(tournament_id: int, heat_id: int):
    """Revert a heat to pending and delete its EventResult rows (within 30-second window)."""
    _scoring_pkg.lock_tournament_schedule(tournament_id)
    token = session.get(f'undo_heat_{heat_id}')
    if not token:
        if _is_async():
            return jsonify({'ok': False, 'message': 'Undo window has expired.'}), 400
        flash('Undo window has expired.', 'warning')
        return redirect(url_for(
            'scoring.event_results',
            tournament_id=tournament_id,
            event_id=request.form.get('event_id', 0),
        ))

    saved_at_str = token['saved_at'].split('.')[0].rstrip('Z')
    try:
        saved_at = datetime.fromisoformat(saved_at_str).replace(tzinfo=timezone.utc)
    except ValueError:
        saved_at = datetime.now(timezone.utc)
    if (datetime.now(timezone.utc) - saved_at).total_seconds() > 30:
        session.pop(f'undo_heat_{heat_id}', None)
        if _is_async():
            return jsonify({'ok': False, 'message': 'Undo window (30 s) has expired.'}), 400
        flash('Undo window (30 s) has expired.', 'warning')
        return redirect(url_for(
            'scoring.event_results', tournament_id=tournament_id, event_id=token['event_id'],
        ))

    heat = _heat_for_tournament_or_404(tournament_id, heat_id)
    event = heat.event
    expected_heat_version = token.get('heat_version')
    expected_result_versions = token.get('result_versions')
    if expected_heat_version != heat.version_id or not isinstance(expected_result_versions, dict):
        session.pop(f'undo_heat_{heat_id}', None)
        msg = 'Heat changed after this save. Reload before making another correction.'
        if _is_async():
            return jsonify({'ok': False, 'message': msg}), 409
        flash(msg, 'warning')
        return redirect(url_for(
            'scoring.event_results', tournament_id=tournament_id, event_id=event.id,
        ))

    expected_result_ids = {int(result_id) for result_id in expected_result_versions}
    current_results = (
        EventResult.query.filter(EventResult.id.in_(expected_result_ids)).all()
        if expected_result_ids else []
    )
    if (
        len(current_results) != len(expected_result_ids)
        or any(
            result.version_id != expected_result_versions.get(str(result.id))
            for result in current_results
        )
    ):
        session.pop(f'undo_heat_{heat_id}', None)
        msg = 'Scores changed after this save. Reload before making another correction.'
        if _is_async():
            return jsonify({'ok': False, 'message': msg}), 409
        flash(msg, 'warning')
        return redirect(url_for(
            'scoring.event_results', tournament_id=tournament_id, event_id=event.id,
        ))

    competitor_ids = _normalized_heat_competitor_ids(heat)

    try:
        with db.session.begin_nested():
            if event.requires_dual_runs:
                for result in current_results:
                    if heat.run_number == 1:
                        result.run1_value = None
                        result.t1_run1 = None
                        result.t2_run1 = None
                    else:
                        result.run2_value = None
                        result.t1_run2 = None
                        result.t2_run2 = None
                    result.calculate_best_run(event.scoring_order)
                    if result.run1_value is None and result.run2_value is None:
                        db.session.delete(result)
            else:
                for result in current_results:
                    db.session.delete(result)
            db.session.flush()

            if event.event_type == 'college':
                from models.competitor import CollegeCompetitor
                from models.team import Team
                from services.scoring_engine import _rebuild_individual_points
                _rebuild_individual_points(competitor_ids)
                touched_comps = (
                    CollegeCompetitor.query
                    .filter(CollegeCompetitor.id.in_(competitor_ids))
                    .all()
                )
                touched_team_ids = {c.team_id for c in touched_comps if c.team_id}
                for team_id in touched_team_ids:
                    team = db.session.get(Team, team_id)
                    if team:
                        team.recalculate_points()

            heat.status = 'pending'
            event.status = 'in_progress'
            event.is_finalized = False
            _scoring_pkg.revoke_heat_submission_receipts_for_undo(
                tournament_id=tournament_id,
                heat_id=heat.id,
                event_id=event.id,
                judge_user_id=_current_user_id(),
            )

        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logger.error('undo_heat_save failed for heat %s: %s', heat_id, exc)
        msg = 'Could not undo heat — please reload and try again.'
        if _is_async():
            return jsonify({'ok': False, 'message': msg}), 500
        flash(msg, 'error')
        return redirect(url_for(
            'scoring.event_results', tournament_id=tournament_id, event_id=event.id,
        ))

    invalidate_tournament_caches(tournament_id)
    session.pop(f'undo_heat_{heat_id}', None)

    if _is_async():
        return jsonify({'ok': True, 'message': 'Heat results reverted to pending.'})
    flash('Heat results undone — re-enter when ready.', 'info')
    return redirect(url_for(
        'scoring.enter_heat_results', tournament_id=tournament_id, heat_id=heat_id,
    ))

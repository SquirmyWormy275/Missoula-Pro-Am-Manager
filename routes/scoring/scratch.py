"""Competitor scratch cascade preview, confirmation, and undo routes."""
from __future__ import annotations

from typing import Any

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy.orm.exc import StaleDataError

import routes.scoring as _scoring_pkg
from database import db
from models import Event, Tournament
from models.competitor import CollegeCompetitor, ProCompetitor
from routes.api import write_limit
from routes.scoring import scoring_bp
from routes.scoring.helpers import _current_user_id, _is_async
from services.cache_invalidation import invalidate_tournament_caches
from services.flight_builder import serialize_sqlite_schedule_writer


def _load_competitor_for_tournament(
    tournament_id: int, competitor_id: int,
) -> tuple[Any, Tournament]:
    """Return (competitor, tournament) or abort 400/404/403.

    CollegeCompetitor and ProCompetitor have independent primary keys, so
    callers pass ``competitor_type`` to disambiguate colliding IDs.
    """
    tournament = db.get_or_404(Tournament, tournament_id)

    comp_type = (request.values.get('competitor_type') or '').strip().lower()
    comp: Any
    if comp_type == 'college':
        comp = db.session.get(CollegeCompetitor, competitor_id)
    elif comp_type == 'pro':
        comp = db.session.get(ProCompetitor, competitor_id)
    elif comp_type:
        abort(400, description='Invalid competitor_type.')
    else:
        pro = db.session.get(ProCompetitor, competitor_id)
        college = db.session.get(CollegeCompetitor, competitor_id)
        in_tournament: list[Any] = [
            c for c in (pro, college)
            if c is not None and c.tournament_id == tournament_id
        ]
        if len(in_tournament) > 1:
            abort(400, description=(
                'Ambiguous competitor id: it exists in both the college and '
                'pro rosters for this tournament. Retry with competitor_type.'
            ))
        comp = in_tournament[0] if in_tournament else (pro or college)

    if comp is None:
        abort(404)
    if comp.tournament_id != tournament_id:
        abort(403)
    return comp, tournament


def _competitor_type_of(comp: Any) -> str:
    """Return 'college' or 'pro' for a competitor instance."""
    return 'college' if isinstance(comp, CollegeCompetitor) else 'pro'


def _scratch_return_url(
    tournament_id: int,
    competitor: Any,
    event_id_value: Any,
    *,
    pro_fallback_endpoint: str = 'main.pro_dashboard',
) -> tuple[str, int | None]:
    """Resolve a same-tournament heat-board return target, if one was supplied."""
    try:
        event_id: int | None = int(event_id_value)
    except (TypeError, ValueError):
        event_id = None
    if event_id is not None:
        event = db.session.get(Event, event_id)
        if event is not None and event.tournament_id == tournament_id:
            return (
                url_for('scheduling.event_heats', tournament_id=tournament_id, event_id=event.id),
                event.id,
            )

    if _competitor_type_of(competitor) == 'college':
        return (
            url_for('registration.team_detail', tournament_id=tournament_id, team_id=competitor.team_id),
            None,
        )
    return url_for(pro_fallback_endpoint, tournament_id=tournament_id), None


def _scratch_preview_wants_json() -> bool:
    """Whether this scratch-preview request should get JSON instead of a page."""
    if (request.args.get('format') or '').strip().lower() == 'json':
        return True
    accept = request.accept_mimetypes
    if not accept:
        return True
    return accept.best_match(['text/html', 'application/json']) == 'application/json'


@scoring_bp.route('/<int:tournament_id>/competitor/<int:competitor_id>/scratch-preview')
def scratch_preview(tournament_id: int, competitor_id: int):
    """GET: Compute cascade effects for a pending scratch."""
    comp, tournament = _load_competitor_for_tournament(tournament_id, competitor_id)
    from services.scratch_cascade import (
        compute_scratch_effects,
        find_undoable_scratch,
        scratch_effect_digest,
        scratch_undo_token,
    )
    try:
        effects = compute_scratch_effects(comp, tournament)
    except ValueError:
        abort(403)

    comp_type = _competitor_type_of(comp)
    effect_digest = scratch_effect_digest(comp, effects)
    undo_entry = find_undoable_scratch(comp.id, comp_type)
    undo_token = scratch_undo_token(undo_entry) if undo_entry is not None else None

    if not _scratch_preview_wants_json():
        cancel_url, return_event_id = _scratch_return_url(
            tournament_id, comp, request.args.get('return_event_id'),
        )
        return render_template(
            'scoring/scratch_preview.html',
            tournament=tournament,
            competitor=comp,
            competitor_type=comp_type,
            effects=effects,
            effect_digest=effect_digest,
            cancel_url=cancel_url,
            return_event_id=return_event_id,
            undo_available=undo_token is not None,
            undo_token=undo_token,
        )

    return jsonify({
        'competitor_name': comp.name,
        'competitor_type': comp_type,
        'effect_digest': effect_digest,
        'undo_available': undo_token is not None,
        'undo_token': undo_token,
        'effects': [
            {
                'effect_type': e.effect_type,
                'description': e.description,
                'affected_entity_id': e.affected_entity_id,
                'affected_entity_type': e.affected_entity_type,
                'metadata': e.metadata,
            }
            for e in effects
        ],
    })


@scoring_bp.route(
    '/<int:tournament_id>/competitor/<int:competitor_id>/scratch-confirm',
    methods=['POST'],
)
@write_limit('10 per minute')
@serialize_sqlite_schedule_writer
def scratch_confirm(tournament_id: int, competitor_id: int):
    """POST: Execute scratch cascade with judge-selected effects."""
    _scoring_pkg.lock_tournament_schedule(tournament_id)
    comp, tournament = _load_competitor_for_tournament(tournament_id, competitor_id)

    from services.scratch_cascade import (
        CascadeEffect,
        ScratchCascadeConflict,
        compute_scratch_effects,
        execute_cascade,
        scratch_effect_digest,
    )

    try:
        fresh_effects = compute_scratch_effects(comp, tournament)
    except ValueError:
        abort(403)

    expected_effect_digest = request.form.get('expected_effect_digest', '')
    current_effect_digest = scratch_effect_digest(comp, fresh_effects)
    if not expected_effect_digest or expected_effect_digest != current_effect_digest:
        db.session.rollback()
        message = (
            'Scratch effects changed since you reviewed them. '
            'Review the current effects and confirm again.'
        )
        if _is_async():
            return jsonify({'ok': False, 'message': message}), 409
        flash(message, 'warning')
        return redirect(url_for(
            'scoring.scratch_preview',
            tournament_id=tournament_id,
            competitor_id=competitor_id,
            return_event_id=request.form.get('return_event_id'),
        ))

    fresh_lookup: dict[tuple[str, int], CascadeEffect] = {
        (e.effect_type, e.affected_entity_id): e for e in fresh_effects
    }

    try:
        effect_count = int(request.form.get('effect_count', 0))
    except (TypeError, ValueError):
        effect_count = 0

    checked_effects: list[CascadeEffect] = []
    for i in range(effect_count):
        if request.form.get(f'effect_checked_{i}') is None:
            continue
        try:
            etype = request.form.get(f'effect_type_{i}', '')
            eid = int(request.form.get(f'affected_entity_id_{i}', 0))
        except (TypeError, ValueError):
            continue
        effect = fresh_lookup.get((etype, eid))
        if effect is not None:
            checked_effects.append(effect)

    judge_id = _current_user_id()
    try:
        result = execute_cascade(comp, checked_effects, judge_id, tournament)
        db.session.commit()
    except (StaleDataError, ScratchCascadeConflict):
        db.session.rollback()
        message = (
            'The schedule changed while this scratch was being confirmed. '
            'Review the current effects and confirm again.'
        )
        if _is_async():
            return jsonify({'ok': False, 'message': message}), 409
        flash(message, 'warning')
        return redirect(url_for(
            'scoring.scratch_preview',
            tournament_id=tournament_id,
            competitor_id=competitor_id,
            return_event_id=request.form.get('return_event_id'),
        ))
    invalidate_tournament_caches(tournament_id)

    if result['effects_applied'] == 0 and effect_count > 0:
        flash('No changes applied — all effects were unchecked.', 'warning')
    else:
        flash(
            f'{comp.name} scratched. {result["effects_applied"]} effect(s) applied.',
            'warning',
        )

    emptied = result.get('emptied_heats') or []
    if emptied:
        listed = '; '.join(f'{name} Heat {number}' for name, number in emptied)
        flash(
            (f'{listed} is now empty and marked complete.'
             if len(emptied) == 1
             else f'These heats are now empty and marked complete: {listed}.'),
            'info',
        )

    return_url, _return_event_id = _scratch_return_url(
        tournament_id,
        comp,
        request.form.get('return_event_id'),
        pro_fallback_endpoint='registration.pro_registration',
    )
    return redirect(return_url)


@scoring_bp.route(
    '/<int:tournament_id>/competitor/<int:competitor_id>/scratch-undo',
    methods=['POST'],
)
@write_limit('10 per minute')
@serialize_sqlite_schedule_writer
def scratch_undo(tournament_id: int, competitor_id: int):
    """POST: Reverse the most recent scratch within the undo window."""
    _scoring_pkg.lock_tournament_schedule(tournament_id)
    comp, tournament = _load_competitor_for_tournament(tournament_id, competitor_id)

    from services.scratch_cascade import ScratchCascadeConflict, reverse_cascade

    judge_id = _current_user_id()
    try:
        result = reverse_cascade(
            comp.id,
            judge_id,
            tournament,
            competitor_type=_competitor_type_of(comp),
            expected_undo_token=request.form.get('expected_undo_token'),
        )
        if result['success']:
            db.session.commit()
        else:
            db.session.rollback()
    except (StaleDataError, ScratchCascadeConflict):
        db.session.rollback()
        message = (
            'The schedule changed while this scratch undo was being applied. '
            'Refresh the current schedule before trying again.'
        )
        if _is_async():
            return jsonify({'ok': False, 'message': message}), 409
        flash(message, 'warning')
        return redirect(url_for(
            'scoring.scratch_preview',
            tournament_id=tournament_id,
            competitor_id=competitor_id,
        ))

    if not result['success']:
        status_code = result.get('status_code', 409)
        if _is_async():
            return jsonify({'ok': False, 'message': result['message']}), status_code
        flash(result['message'], 'warning')
        return redirect(url_for(
            'scoring.scratch_preview',
            tournament_id=tournament_id,
            competitor_id=competitor_id,
        ))

    invalidate_tournament_caches(tournament_id)
    flash(f'Scratch reversed for {comp.name}.', 'success')

    if isinstance(comp, CollegeCompetitor):
        return redirect(url_for(
            'registration.team_detail', tournament_id=tournament_id, team_id=comp.team_id,
        ))
    return redirect(url_for(
        'registration.pro_registration', tournament_id=tournament_id,
    ))

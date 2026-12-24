"""Event results, live standings, finalization, throw-offs, CSV import, and navigation."""
from __future__ import annotations

from flask import flash, jsonify, redirect, render_template, request, url_for
from flask_login import login_required

import routes.scoring as _scoring_pkg
import services.scoring_engine as engine
import strings as text
from database import db
from models import Event, Heat, Tournament
from models.payout_template import PayoutTemplate
from routes.api import write_limit
from routes.scoring import scoring_bp
from routes.scoring.helpers import (
    _current_user_id,
    _event_for_tournament_or_404,
    _is_async,
)
from services.audit import log_action
from services.cache_invalidation import invalidate_tournament_caches
from services.flight_builder import serialize_sqlite_schedule_writer


@scoring_bp.route('/<int:tournament_id>/event/<int:event_id>/next-heat')
def next_unscored_heat(tournament_id: int, event_id: int):
    """Redirect to first pending heat for an event."""
    event = _event_for_tournament_or_404(tournament_id, event_id)
    heat = (
        Heat.query.filter_by(event_id=event.id, status='pending')
        .order_by(Heat.heat_number, Heat.run_number)
        .first()
    )
    if heat:
        return redirect(url_for(
            'scoring.enter_heat_results', tournament_id=tournament_id, heat_id=heat.id,
        ))
    return redirect(url_for(
        'scoring.event_results', tournament_id=tournament_id, event_id=event_id,
    ))


@scoring_bp.route('/<int:tournament_id>/next-incomplete-event')
def next_incomplete_event(tournament_id: int):
    """Jump to the first event with pending heats in this tournament."""
    db.get_or_404(Tournament, tournament_id)
    incomplete = (
        Event.query
        .join(Heat, Heat.event_id == Event.id)
        .filter(Event.tournament_id == tournament_id, Heat.status == 'pending')
        .order_by(Event.id)
        .first()
    )
    if incomplete:
        return redirect(url_for(
            'scoring.event_results', tournament_id=tournament_id, event_id=incomplete.id,
        ))
    flash('All events are complete — no pending heats remain.', 'success')
    return redirect(url_for('main.tournament_detail', tournament_id=tournament_id))


@scoring_bp.route('/<int:tournament_id>/event/<int:event_id>/results')
def event_results(tournament_id: int, event_id: int):
    tournament = db.get_or_404(Tournament, tournament_id)
    event = _event_for_tournament_or_404(tournament_id, event_id)
    heats = Heat.query.filter_by(event_id=event.id).order_by(Heat.heat_number, Heat.run_number).all()
    results = event.get_results_sorted()
    payout_templates = PayoutTemplate.query.order_by(PayoutTemplate.name).all()
    throwoff_pending = engine.pending_throwoffs(event) if event.is_axe_throw_cumulative else []
    throwoff_blocks = engine.throwoff_groups(event) if throwoff_pending else []

    pat = None
    pat_stage = None
    pat_pairs = None
    if event.has_prelims:
        from services.partnered_axe import PartneredAxeThrow
        pat = PartneredAxeThrow(event)
        pat_stage = pat.get_stage()
        pat_pairs = pat.get_pairs()

    return render_template(
        'scoring/event_results.html',
        tournament=tournament,
        event=event,
        heats=heats,
        results=results,
        payout_templates=payout_templates,
        throwoff_pending=throwoff_pending,
        throwoff_blocks=throwoff_blocks,
        pat=pat,
        pat_stage=pat_stage,
        pat_pairs=pat_pairs,
    )


@scoring_bp.route('/<int:tournament_id>/event/<int:event_id>/live-standings')
def live_standings(tournament_id: int, event_id: int):
    """JSON endpoint polled every 10 s by the event_results page."""
    event = _event_for_tournament_or_404(tournament_id, event_id)
    return jsonify(engine.live_standings_data(event))


@scoring_bp.route('/<int:tournament_id>/event/<int:event_id>/finalize-preview')
def finalize_preview(tournament_id: int, event_id: int):
    """JSON: provisional standings + outlier warnings + finalization checks."""
    event = _event_for_tournament_or_404(tournament_id, event_id)
    preview = engine.preview_positions(event)
    outliers = engine.outlier_check(event)
    throwoffs = [
        {'id': r.id, 'name': r.competitor_name, 'score': r.result_value}
        for r in engine.pending_throwoffs(event)
    ]
    finalize_warnings = engine.validate_finalization(event)
    return jsonify({
        'preview': preview,
        'outliers': outliers,
        'throwoffs': throwoffs,
        'finalize_warnings': finalize_warnings,
    })


@scoring_bp.route('/<int:tournament_id>/event/<int:event_id>/finalize', methods=['POST'])
@login_required
@write_limit('10 per minute')
@serialize_sqlite_schedule_writer
def finalize_event(tournament_id: int, event_id: int):
    _scoring_pkg.lock_tournament_schedule(tournament_id)
    event = _event_for_tournament_or_404(tournament_id, event_id)
    outcome = _scoring_pkg.finalize_event_results(
        event=event,
        tournament_id=tournament_id,
        judge_user_id=_current_user_id(),
    )
    for issue in outcome['warnings']:
        flash(issue['message'], 'warning')
    if not outcome['ok']:
        if _is_async():
            return jsonify({'ok': False, 'message': outcome['message']}), outcome['status_code']
        flash(outcome['message'], 'warning')
        return redirect(url_for(
            'scoring.event_results', tournament_id=tournament_id, event_id=event_id,
        ))
    _scoring_pkg._push_strathmark_results(event, tournament_id)
    if _is_async():
        return jsonify({'ok': True, 'message': outcome['message']})
    flash(text.FLASH['event_finalized'].format(event_name=event.display_name), 'success')
    return redirect(url_for(
        'scoring.event_results', tournament_id=tournament_id, event_id=event_id,
    ))


@scoring_bp.route('/<int:tournament_id>/event/<int:event_id>/throwoff', methods=['POST'])
@serialize_sqlite_schedule_writer
def record_throwoff(tournament_id: int, event_id: int):
    """Record judge-assigned positions after an axe throw throw-off."""
    _scoring_pkg.lock_tournament_schedule(tournament_id)
    event = _event_for_tournament_or_404(tournament_id, event_id)
    position_map: dict[int, int] = {}
    for key, val in request.form.items():
        if key.startswith('throwoff_pos_'):
            try:
                result_id = int(key.replace('throwoff_pos_', ''))
                position_map[result_id] = int(val)
            except (TypeError, ValueError):
                pass

    if not position_map:
        flash('No throw-off positions submitted.', 'warning')
        return redirect(url_for(
            'scoring.event_results', tournament_id=tournament_id, event_id=event_id,
        ))

    problems = engine.validate_throwoff_submission(event, position_map)
    if problems:
        for msg in problems:
            flash(msg, 'danger')
        return redirect(url_for(
            'scoring.event_results', tournament_id=tournament_id, event_id=event_id,
        ))

    engine.record_throwoff_result(event, position_map)
    db.session.commit()
    invalidate_tournament_caches(tournament_id)
    flash('Throw-off positions recorded.', 'success')
    return redirect(url_for(
        'scoring.event_results', tournament_id=tournament_id, event_id=event_id,
    ))


@scoring_bp.route('/<int:tournament_id>/event/<int:event_id>/import-results', methods=['GET', 'POST'])
@serialize_sqlite_schedule_writer
def import_results(tournament_id: int, event_id: int):
    tournament = db.get_or_404(Tournament, tournament_id)
    event = _event_for_tournament_or_404(tournament_id, event_id)

    if request.method == 'POST':
        tournament = _scoring_pkg.lock_tournament_schedule(tournament)
        db.session.refresh(event)
        f = request.files.get('csv_file')
        csv_text = ''
        if f and f.filename:
            csv_text = f.read().decode('utf-8', errors='replace')
        elif request.form.get('csv_text'):
            csv_text = request.form['csv_text']

        if not csv_text.strip():
            flash('No CSV data provided.', 'warning')
            return redirect(url_for(
                'scoring.import_results', tournament_id=tournament_id, event_id=event_id,
            ))

        result = engine.import_results_from_csv(event, csv_text)
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        log_action('results_bulk_imported', 'event', event.id, {
            'imported': result['imported'],
            'skipped': result['skipped'],
        })

        for err in result['errors']:
            flash(err, 'warning')
        flash(f"Imported {result['imported']} result(s), skipped {result['skipped']}.", 'success')
        return redirect(url_for(
            'scoring.event_results', tournament_id=tournament_id, event_id=event_id,
        ))

    return render_template('scoring/import_results.html', tournament=tournament, event=event)


@scoring_bp.route('/<int:tournament_id>/event/<int:event_id>/birling-bracket')
def birling_bracket(tournament_id: int, event_id: int):
    """Legacy route — redirects to the full birling management page."""
    return redirect(url_for(
        'scheduling.birling_manage', tournament_id=tournament_id, event_id=event_id,
    ))

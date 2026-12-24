"""Payout configuration, tournament payout manager, and settlement toggle routes."""
from __future__ import annotations

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

import routes.scoring as _scoring_pkg
import services.scoring_engine as engine
import strings as text
from database import db
from models import Event, EventResult, Tournament
from models.payout_template import PayoutTemplate
from routes.scoring import scoring_bp
from routes.scoring.helpers import _event_for_tournament_or_404
from services.audit import log_action
from services.cache_invalidation import invalidate_tournament_caches
from services.flight_builder import serialize_sqlite_schedule_writer


def _parse_payout_form() -> dict[str, float] | None:
    """Parse payout positions 1–15 from POST form. Returns None and flashes on error."""
    payouts: dict[str, float] = {}
    for i in range(1, 16):
        amount = request.form.get(f'payout_{i}')
        if amount:
            try:
                payouts[str(i)] = float(amount)
            except (TypeError, ValueError):
                flash(f'Invalid payout amount for position {i}: {amount!r}', 'error')
                return None
    return payouts


@scoring_bp.route('/<int:tournament_id>/event/<int:event_id>/payouts', methods=['GET', 'POST'])
@serialize_sqlite_schedule_writer
def configure_payouts(tournament_id: int, event_id: int):
    tournament = db.get_or_404(Tournament, tournament_id)
    event = _event_for_tournament_or_404(tournament_id, event_id)
    if request.method == 'POST':
        tournament = _scoring_pkg.lock_tournament_schedule(tournament)
        db.session.refresh(event)

    if event.event_type != 'pro':
        flash(text.FLASH['pro_only_payouts'], 'error')
        return redirect(url_for('scheduling.event_list', tournament_id=tournament_id))

    if event.uses_payouts_for_state:
        flash('This event uses a specialized scoring system. Payouts cannot be configured here.', 'warning')
        return redirect(url_for(
            'scoring.event_results', tournament_id=tournament_id, event_id=event_id,
        ))

    if request.method == 'POST':
        action = request.form.get('action', 'save')

        if action == 'apply_template':
            tpl_id = request.form.get('template_id', type=int)
            if tpl_id is not None and engine.apply_payout_template(event, tpl_id):
                flash('Template applied.', 'success')
            else:
                flash('Template not found.', 'error')
            return redirect(url_for(
                'scoring.configure_payouts', tournament_id=tournament_id, event_id=event_id,
            ))

        if action == 'delete_template':
            tpl_id = request.form.get('template_id', type=int)
            if tpl_id is not None:
                engine.delete_payout_template(tpl_id)
                flash('Template deleted.', 'success')
            else:
                flash('Template not found.', 'error')
            return redirect(url_for(
                'scoring.configure_payouts', tournament_id=tournament_id, event_id=event_id,
            ))

        if action == 'save_template':
            tpl_name = (request.form.get('template_name') or '').strip()
            if not tpl_name:
                flash('Template name is required.', 'error')
                return redirect(url_for(
                    'scoring.configure_payouts', tournament_id=tournament_id, event_id=event_id,
                ))
            payouts = _parse_payout_form()
            if payouts is None:
                return redirect(url_for(
                    'scoring.configure_payouts', tournament_id=tournament_id, event_id=event_id,
                ))
            engine.save_payout_template(tpl_name, payouts)
            flash(f'Template "{tpl_name}" saved.', 'success')
            return redirect(url_for(
                'scoring.configure_payouts', tournament_id=tournament_id, event_id=event_id,
            ))

        payouts = _parse_payout_form()
        if payouts is None:
            return redirect(url_for(
                'scoring.configure_payouts', tournament_id=tournament_id, event_id=event_id,
            ))
        try:
            event.set_payouts(payouts)
            log_action('payouts_configured', 'event', event.id, {'positions': sorted(payouts.keys())})
            if event.is_finalized:
                with db.session.begin_nested():
                    engine.calculate_positions(event)
                flash('Payouts saved and standings recalculated.', 'success')
            else:
                flash(text.FLASH['payouts_saved'], 'success')
            db.session.commit()
        except (StaleDataError, IntegrityError):
            db.session.rollback()
            flash('Another user changed this event while saving. Please retry.', 'error')
            return redirect(url_for(
                'scoring.configure_payouts', tournament_id=tournament_id, event_id=event_id,
            ))

        invalidate_tournament_caches(tournament_id)
        return redirect(url_for(
            'scoring.event_results', tournament_id=tournament_id, event_id=event_id,
        ))

    templates = engine.list_payout_templates()
    return render_template(
        'scoring/configure_payouts.html',
        tournament=tournament,
        event=event,
        current_payouts=event.get_payouts(),
        templates=templates,
    )


@scoring_bp.route('/<int:tournament_id>/pro/payout-manager', methods=['GET', 'POST'])
@serialize_sqlite_schedule_writer
def tournament_payout_manager(tournament_id: int):
    """Tournament-level payout configuration dashboard for all pro events."""
    tournament = db.get_or_404(Tournament, tournament_id)

    def _payout_redirect():
        if request.form.get('return_to') == 'setup':
            return redirect(url_for(
                'main.tournament_setup', tournament_id=tournament_id, tab='payouts',
            ))
        return redirect(url_for('scoring.tournament_payout_manager', tournament_id=tournament_id))

    if request.method == 'POST':
        tournament = _scoring_pkg.lock_tournament_schedule(tournament)
        action = request.form.get('action', '')

        if action == 'bulk_apply':
            tpl_id = request.form.get('template_id', type=int)
            raw_event_ids = request.form.getlist('event_ids')
            try:
                event_ids = [int(x) for x in raw_event_ids if x]
            except (TypeError, ValueError):
                event_ids = []
            if not tpl_id:
                flash('Select a template to apply.', 'error')
                return _payout_redirect()
            if not event_ids:
                flash('Select at least one event.', 'error')
                return _payout_redirect()
            template = db.session.get(PayoutTemplate, tpl_id)
            if not template:
                flash('Template not found.', 'error')
                return _payout_redirect()
            applied = 0
            skipped = 0
            recalculated = 0
            recalc_failed: list[str] = []
            for eid in event_ids:
                ev = Event.query.filter_by(
                    id=eid, tournament_id=tournament_id, event_type='pro',
                ).first()
                if ev:
                    if ev.uses_payouts_for_state:
                        skipped += 1
                        continue
                    ev.set_payouts(template.get_payouts())
                    applied += 1
                    if ev.is_finalized:
                        try:
                            with db.session.begin_nested():
                                engine.calculate_positions(ev)
                            recalculated += 1
                        except (StaleDataError, IntegrityError):
                            recalc_failed.append(ev.display_name)
            if applied:
                try:
                    db.session.commit()
                    log_action('bulk_payout_template_applied', 'tournament', tournament_id, {
                        'template_id': tpl_id,
                        'template_name': template.name,
                        'event_count': applied,
                        'recalculated': recalculated,
                    })
                    invalidate_tournament_caches(tournament_id)
                    msg = f'"{template.name}" applied to {applied} event(s).'
                    if recalculated:
                        msg += f' {recalculated} finalized event(s) repaid.'
                    if skipped:
                        msg += f' {skipped} special event(s) skipped.'
                    flash(msg, 'success')
                    if recalc_failed:
                        flash(
                            'Payouts saved, but these finalized events could not be '
                            'repaid and still owe the old purse: '
                            + ', '.join(recalc_failed)
                            + '. Re-finalize them.',
                            'warning',
                        )
                except (StaleDataError, IntegrityError):
                    db.session.rollback()
                    flash('Save failed — please retry.', 'error')
            else:
                flash('No matching pro events found.', 'error')
            return _payout_redirect()

        if action == 'clear_event':
            clear_eid = request.form.get('event_id', type=int)
            ev = (
                Event.query.filter_by(
                    id=clear_eid, tournament_id=tournament_id, event_type='pro',
                ).first()
                if clear_eid is not None
                else None
            )
            if ev:
                if ev.uses_payouts_for_state:
                    flash(
                        f'{ev.display_name} uses a specialized scoring system and cannot be cleared here.',
                        'warning',
                    )
                else:
                    ev.set_payouts({})
                    was_finalized = ev.is_finalized
                    cleared_money = False
                    if was_finalized:
                        try:
                            with db.session.begin_nested():
                                engine.calculate_positions(ev)
                            cleared_money = True
                        except (StaleDataError, IntegrityError):
                            db.session.rollback()
                            flash(
                                f'Could not clear payouts for {ev.display_name} — '
                                'another user changed it. Please retry.',
                                'error',
                            )
                            return _payout_redirect()
                    db.session.commit()
                    log_action('payouts_cleared', 'event', ev.id, {
                        'tournament_id': tournament_id,
                        'was_finalized': was_finalized,
                        'results_repaid': cleared_money,
                    })
                    invalidate_tournament_caches(tournament_id)
                    flash(f'Payouts cleared for {ev.display_name}.', 'success')
            return _payout_redirect()

        if action == 'delete_template':
            tpl_id = request.form.get('template_id', type=int)
            if tpl_id is not None:
                engine.delete_payout_template(tpl_id)
                flash('Template deleted.', 'success')
            else:
                flash('Template not found.', 'error')
            return _payout_redirect()

        if action == 'save_template':
            tpl_name = (request.form.get('template_name') or '').strip()
            if not tpl_name:
                flash('Template name is required.', 'error')
                return _payout_redirect()
            payouts = _parse_payout_form()
            if payouts is None:
                return _payout_redirect()
            engine.save_payout_template(tpl_name, payouts)
            flash(f'Template "{tpl_name}" saved.', 'success')
            return _payout_redirect()

        flash('Unknown action.', 'error')
        return _payout_redirect()

    pro_events = (
        Event.query
        .filter_by(tournament_id=tournament_id, event_type='pro')
        .order_by(Event.name)
        .all()
    )
    templates = engine.list_payout_templates()

    event_summaries = []
    total_purse = 0.0
    configured_count = 0
    for ev in pro_events:
        if ev.uses_payouts_for_state:
            event_summaries.append({
                'event': ev,
                'payouts': {},
                'purse': 0.0,
                'places_paid': 0,
                'first_place': 0.0,
                'state_event': True,
            })
            continue

        payouts = ev.get_payouts()
        purse = sum(float(v) for v in payouts.values()) if payouts else 0.0
        places_paid = len([v for v in payouts.values() if float(v) > 0]) if payouts else 0
        first_place = float(payouts.get('1', 0)) if payouts else 0.0
        total_purse += purse
        if purse > 0:
            configured_count += 1
        event_summaries.append({
            'event': ev,
            'payouts': payouts,
            'purse': purse,
            'places_paid': places_paid,
            'first_place': first_place,
        })

    return render_template(
        'scoring/tournament_payouts.html',
        tournament=tournament,
        event_summaries=event_summaries,
        templates=templates,
        total_purse=total_purse,
        configured_count=configured_count,
        total_events=len(pro_events),
    )


@scoring_bp.route('/tournament/<int:tid>/result/<int:rid>/toggle-settled', methods=['POST'])
@login_required
def toggle_settlement(tid: int, rid: int):
    """Toggle payout_settled boolean on a single EventResult."""
    if not getattr(current_user, 'is_admin', False):
        abort(403)

    result = db.get_or_404(EventResult, rid)
    event = db.get_or_404(Event, result.event_id)
    if event.tournament_id != tid:
        abort(404)

    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    result.payout_settled = not result.payout_settled
    try:
        db.session.commit()
    except StaleDataError:
        db.session.rollback()
        message = (
            'This payout was updated by another administrator. Reload the '
            'summary before trying again.'
        )
        if is_ajax:
            return jsonify({'ok': False, 'message': message}), 409
        flash(message, 'warning')
        return redirect(url_for('reporting.pro_payout_summary', tournament_id=tid))

    log_action(
        'payout_settlement_toggled',
        'event_result',
        rid,
        {'settled': result.payout_settled, 'competitor': result.competitor_name},
    )

    if is_ajax:
        return jsonify({'ok': True, 'settled': result.payout_settled})

    return redirect(url_for('reporting.pro_payout_summary', tournament_id=tid))

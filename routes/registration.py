"""
Registration routes for uploading and managing competitor entries.
"""
import json
import logging
import os

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user

import strings as text
from database import db
from models import (
    CollegeCompetitor,
    Event,
    EventResult,
    Flight,
    Heat,
    ProCompetitor,
    Team,
    Tournament,
)
from routes.api import write_limit
from services.audit import log_action
from services.cache_invalidation import invalidate_tournament_caches
from services.flight_builder import (
    lock_tournament_schedule,
    serialize_sqlite_schedule_writer,
)
from services.gear_sharing import (
    build_name_index,
    confirm_gear_entry,
    gear_roster_by_name,
    needs_gear_review,
    normalize_person_name,
    resolve_partner_name,
)
from services.print_catalog import record_print
from services.upload_security import malware_scan, save_upload, validate_excel_upload

registration_bp = Blueprint('registration', __name__)
logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {'xlsx', 'xls'}


def _college_deletion_has_recorded_history(
    tournament_id: int,
    competitor_ids: list[int],
) -> bool:
    """Return whether deletion would erase published result or heat history."""
    if not competitor_ids:
        return False

    college_event_ids = [
        event.id for event in Event.query.filter_by(
            tournament_id=tournament_id,
            event_type='college',
        ).all()
    ]
    if not college_event_ids:
        return False

    if EventResult.query.filter(
        EventResult.event_id.in_(college_event_ids),
        EventResult.competitor_type == 'college',
        EventResult.competitor_id.in_(competitor_ids),
        EventResult.status != 'pending',
    ).first() is not None:
        return True

    completed_heats = Heat.query.filter(
        Heat.event_id.in_(college_event_ids),
        Heat.status == 'completed',
    ).all()
    protected_ids = set(competitor_ids)
    return any(
        protected_ids.intersection(heat.get_competitors())
        for heat in completed_heats
    )


def _tournament_operations_started(tournament: Tournament) -> bool:
    if tournament.status in {'college_active', 'pro_active'}:
        return True
    return Flight.query.filter(
        Flight.tournament_id == tournament.id,
        Flight.status != 'pending',
    ).first() is not None


def allowed_file(filename):
    """Check if file extension is allowed."""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


@registration_bp.route('/<int:tournament_id>/college')
def college_registration(tournament_id):
    """College team registration page."""
    tournament = db.get_or_404(Tournament, tournament_id)
    all_teams = tournament.teams.all()
    valid_teams = [t for t in all_teams if t.status != 'invalid']
    invalid_teams = [t for t in all_teams if t.status == 'invalid']

    return render_template('college/registration.html',
                           tournament=tournament,
                           all_teams=all_teams,
                           teams=valid_teams,
                           invalid_teams=invalid_teams)


@registration_bp.route('/<int:tournament_id>/college/upload', methods=['POST'])
@write_limit('10 per minute')  # Excel parsing is expensive; prevents accidental or malicious flood.
@serialize_sqlite_schedule_writer
def upload_college_entry(tournament_id):
    """Upload and process a college entry form Excel file."""
    tournament = db.get_or_404(Tournament, tournament_id)

    if 'file' not in request.files:
        flash(text.FLASH['no_file'], 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    file = request.files['file']

    if file.filename == '':
        flash(text.FLASH['no_file'], 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    if file and allowed_file(file.filename):
        validation = validate_excel_upload(file, ALLOWED_EXTENSIONS)
        if not validation.ok:
            flash(validation.error, 'error')
            return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

        filepath = save_upload(file, current_app.config['UPLOAD_FOLDER'], validation.safe_name)

        # Import the Excel processing service
        from services.excel_io import process_college_entry_form

        try:
            malware_scan(
                filepath,
                enabled=bool(current_app.config.get('ENABLE_UPLOAD_MALWARE_SCAN', False)),
                command_template=current_app.config.get('MALWARE_SCAN_COMMAND', '')
            )
            tournament = lock_tournament_schedule(tournament)
            result = process_college_entry_form(
                filepath,
                tournament,
                original_filename=file.filename,
                commit=False,
            )
            db.session.commit()
            valid_teams = result.get('teams', 0)
            invalid_teams = result.get('invalid_teams', 0)
            log_action('college_upload_imported', 'tournament', tournament.id, {
                'teams': valid_teams,
                'invalid_teams': invalid_teams,
                'competitors': result.get('competitors', 0),
                'filename': validation.safe_name,
            })
            invalidate_tournament_caches(tournament_id)
            if invalid_teams:
                flash(
                    text.FLASH['import_success'].format(teams=valid_teams, competitors=result['competitors'])
                    + f' {invalid_teams} team(s) had errors and were saved as invalid — see below.',
                    'warning'
                )
            else:
                flash(text.FLASH['import_success'].format(teams=valid_teams, competitors=result['competitors']), 'success')
        except (ValueError, KeyError, TypeError, OSError) as e:
            db.session.rollback()
            # Log full detail server-side; show only a safe summary to the user.
            current_app.logger.exception('College upload failed for tournament %s', tournament_id)
            flash(text.FLASH['import_error'].format(error='File could not be processed. Check the format and try again.'), 'error')
        except Exception:
            db.session.rollback()
            current_app.logger.exception('Unexpected error during college upload for tournament %s', tournament_id)
            flash('An unexpected error occurred during import. Please contact an administrator.', 'error')

        finally:
            os.unlink(filepath)

        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    flash(text.FLASH['invalid_file_type'], 'error')
    return redirect(url_for('registration.college_registration', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/college/team/<int:team_id>')
def team_detail(tournament_id, team_id):
    """View and edit team details."""
    tournament = db.get_or_404(Tournament, tournament_id)
    team = db.get_or_404(Team, team_id)
    if team.tournament_id != tournament.id:
        flash('Team not found in this tournament.', 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    members = sorted(
        team.members.all(),
        key=lambda m: (m.status != 'active', -m.individual_points, m.name.lower())
    )
    college_events = Event.query.filter_by(tournament_id=tournament.id, event_type='college').all()
    event_name_by_id = {str(event.id): event.display_name for event in college_events}
    event_name_lookup = {}
    for event in college_events:
        event_name_lookup[event.name.strip().lower()] = event.display_name
        event_name_lookup[event.display_name.strip().lower()] = event.display_name

    member_event_labels = {}
    for member in members:
        labels = []
        for entered_event in member.get_events_entered():
            event_key = str(entered_event).strip()
            if not event_key:
                continue
            if event_key in event_name_by_id:
                labels.append(event_name_by_id[event_key])
            else:
                labels.append(event_name_lookup.get(event_key.lower(), event_key))
        member_event_labels[member.id] = list(dict.fromkeys(labels))

    # Build per-member event details for the inline event editor
    member_event_details = {}
    for member in members:
        partners = member.get_partners()
        details = []
        for entered_event in member.get_events_entered():
            event_key = str(entered_event).strip()
            if not event_key:
                continue
            if event_key in event_name_by_id:
                display = event_name_by_id[event_key]
            else:
                display = event_name_lookup.get(event_key.lower(), event_key)
            partner = partners.get(event_key, '') or partners.get(display, '')
            details.append({'key': event_key, 'display': display, 'partner': partner})
        member_event_details[member.id] = details

    # Same reachability repair as the pro dashboard: scratch_confirm redirects
    # a college judge back here, and the Scratch button is gated on
    # status == 'active', so without this the undo window cannot be reached.
    from services.scratch_cascade import find_undoable_scratch_tokens
    undo_tokens_by_competitor_id = find_undoable_scratch_tokens(
        [m.id for m in members if m.status == 'scratched'], 'college'
    )

    return render_template('college/team_detail.html',
                           tournament=tournament,
                           team=team,
                           members=members,
                           college_events=college_events,
                           member_event_labels=member_event_labels,
                           undo_tokens_by_competitor_id=undo_tokens_by_competitor_id,
                           member_event_details=member_event_details)


@registration_bp.route('/<int:tournament_id>/college/competitor/<int:competitor_id>/scratch', methods=['POST'])
def scratch_college_competitor(tournament_id, competitor_id):
    """Scratch a college competitor via the cascade preview flow."""
    competitor = db.get_or_404(CollegeCompetitor, competitor_id)
    if competitor.tournament_id != tournament_id:
        flash('Competitor not found in this tournament.', 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    # Delegate to the cascade preview so the judge sees all downstream effects
    # before confirming.  The preview page handles the actual scratch on confirm.
    return redirect(
        url_for(
            'scoring.scratch_preview',
            tournament_id=tournament_id,
            competitor_id=competitor_id,
            competitor_type='college',
        )
    )


@registration_bp.route('/<int:tournament_id>/college/competitor/<int:competitor_id>/delete', methods=['POST'])
@serialize_sqlite_schedule_writer
def delete_college_competitor(tournament_id, competitor_id):
    """Delete a college competitor from registration and schedule."""
    tournament = db.get_or_404(Tournament, tournament_id)
    tournament = lock_tournament_schedule(tournament)
    competitor = db.get_or_404(CollegeCompetitor, competitor_id)
    if competitor.tournament_id != tournament_id:
        flash('Competitor not found in this tournament.', 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    if _tournament_operations_started(tournament):
        flash(
            'Competitor deletion is blocked after tournament operations start. '
            'Use the scratch workflow instead.',
            'error',
        )
        return redirect(url_for(
            'registration.team_detail',
            tournament_id=tournament_id,
            team_id=competitor.team_id,
        ))

    if _college_deletion_has_recorded_history(tournament_id, [competitor.id]):
        flash(
            'Competitor deletion is blocked because recorded scoring or heat '
            'history exists. Scratch the competitor instead so race-day history '
            'is preserved.',
            'error',
        )
        return redirect(url_for(
            'registration.team_detail',
            tournament_id=tournament_id,
            team_id=competitor.team_id,
        ))

    team_id = competitor.team_id
    comp_name = competitor.name

    _remove_college_competitor_from_unfinished_heats(competitor.id, tournament_id)
    college_event_ids = [e.id for e in Event.query.filter_by(tournament_id=tournament_id, event_type='college').all()]
    if college_event_ids:
        EventResult.query.filter(
            EventResult.event_id.in_(college_event_ids),
            EventResult.competitor_type == 'college',
            EventResult.competitor_id == competitor.id
        ).delete(synchronize_session=False)

    db.session.delete(competitor)
    db.session.commit()
    invalidate_tournament_caches(tournament_id)

    flash(f'Competitor "{comp_name}" deleted.', 'warning')
    return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=team_id))


@registration_bp.route('/<int:tournament_id>/college/team/<int:team_id>/delete', methods=['POST'])
@serialize_sqlite_schedule_writer
def delete_college_team(tournament_id, team_id):
    """Delete a college team and all its competitors."""
    tournament = db.get_or_404(Tournament, tournament_id)
    tournament = lock_tournament_schedule(tournament)
    team = db.get_or_404(Team, team_id)
    if team.tournament_id != tournament_id:
        flash('Team not found in this tournament.', 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    if _tournament_operations_started(tournament):
        flash(
            'Team deletion is blocked after tournament operations start. '
            'Use the scratch workflow for individual absences.',
            'error',
        )
        return redirect(url_for(
            'registration.team_detail',
            tournament_id=tournament_id,
            team_id=team_id,
        ))

    team_code = team.team_code
    members = team.members.all()
    if _college_deletion_has_recorded_history(
        tournament_id, [member.id for member in members],
    ):
        flash(
            'Team deletion is blocked because at least one member has recorded '
            'scoring or heat history. Scratch affected competitors instead so '
            'race-day history is preserved.',
            'error',
        )
        return redirect(url_for(
            'registration.team_detail',
            tournament_id=tournament_id,
            team_id=team_id,
        ))
    college_event_ids = [e.id for e in Event.query.filter_by(tournament_id=tournament_id, event_type='college').all()]

    for competitor in members:
        _remove_college_competitor_from_unfinished_heats(competitor.id, tournament_id)
        if college_event_ids:
            EventResult.query.filter(
                EventResult.event_id.in_(college_event_ids),
                EventResult.competitor_type == 'college',
                EventResult.competitor_id == competitor.id
            ).delete(synchronize_session=False)
        db.session.delete(competitor)

    db.session.delete(team)
    db.session.commit()
    invalidate_tournament_caches(tournament_id)

    flash(f'Team "{team_code}" and {len(members)} competitor(s) deleted.', 'warning')
    return redirect(url_for('registration.college_registration', tournament_id=tournament_id))


# ---------------------------------------------------------------------------
# Invalid-team fix routes
# ---------------------------------------------------------------------------

@registration_bp.route('/<int:tournament_id>/college/team/<int:team_id>/revalidate', methods=['POST'])
def revalidate_team(tournament_id, team_id):
    """Re-run constraint validation for a team and promote to active if clean."""
    from services.excel_io import _validate_college_entry_constraints
    team = db.get_or_404(Team, team_id)
    if team.tournament_id != tournament_id:
        flash('Team not found in this tournament.', 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    errors_by_team = _validate_college_entry_constraints({team_id})
    team_errors = errors_by_team.get(team_id, [])
    was_override = team.is_override
    team.set_validation_errors(team_errors)
    db.session.commit()
    invalidate_tournament_caches(tournament_id)

    if not team_errors:
        if was_override:
            flash(f'Team {team.team_code} now passes validation cleanly. Admin override cleared.', 'success')
        else:
            flash(f'Team {team.team_code} passed validation and is now active.', 'success')
    elif team.is_override:
        flash(
            f'Team {team.team_code} still has {len(team_errors)} error(s) but admin override keeps it active. '
            f'Click "Remove override" to drop the override.',
            'warning',
        )
    else:
        flash(f'Team {team.team_code} still has {len(team_errors)} error(s). Fix them and re-validate.', 'warning')
    return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=team_id))


@registration_bp.route('/<int:tournament_id>/college/team/<int:team_id>/override-validation', methods=['POST'])
def override_team_validation(tournament_id, team_id):
    """Admin override: force a team to valid status despite validation errors."""
    if not current_user.is_authenticated or not current_user.is_judge:
        abort(403)
    reason = (request.form.get('reason') or '').strip()
    if not reason:
        flash('Please provide a reason for the validation override change.', 'error')
        return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=team_id))
    team = db.get_or_404(Team, team_id)
    if team.tournament_id != tournament_id:
        flash('Team not found in this tournament.', 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    # Capture the failing errors so they survive on the team record for display
    # (the UI shows them as informational warnings under the override badge).
    from services.excel_io import _validate_college_entry_constraints
    errors_by_team = _validate_college_entry_constraints({team_id})
    team_errors = errors_by_team.get(team_id, [])

    team.is_override = True
    # set_validation_errors respects is_override: status stays 'active', errors
    # are preserved for display. If the team actually passes cleanly, the flag
    # auto-clears (harmless — override was vestigial anyway).
    team.set_validation_errors(team_errors)
    db.session.commit()
    invalidate_tournament_caches(tournament_id)
    log_action(
        'team_validation_override',
        'team',
        team.id,
        {'team_code': team.team_code, 'error_count': len(team_errors), 'reason': reason},
    )
    db.session.commit()
    flash(
        f'Team {team.team_code} forced to valid via admin override '
        f'({len(team_errors)} validation error(s) ignored). '
        f'Override persists through re-validation and Excel re-imports.',
        'warning',
    )
    return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=team_id))


@registration_bp.route('/<int:tournament_id>/college/team/<int:team_id>/remove-override', methods=['POST'])
def remove_team_override(tournament_id, team_id):
    """Drop the admin override on a team and re-run validation.

    If the team passes cleanly afterwards, it stays active. If it still has
    errors, it flips back to 'invalid' and the user must fix the roster or
    re-apply the override.
    """
    from services.excel_io import _validate_college_entry_constraints
    if not current_user.is_authenticated or not current_user.is_judge:
        abort(403)
    reason = (request.form.get('reason') or '').strip()
    if not reason:
        flash('Please provide a reason for the validation override change.', 'error')
        return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=team_id))
    team = db.get_or_404(Team, team_id)
    if team.tournament_id != tournament_id:
        flash('Team not found in this tournament.', 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    if not team.is_override:
        flash(f'Team {team.team_code} is not currently overridden.', 'info')
        return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=team_id))

    team.is_override = False
    errors_by_team = _validate_college_entry_constraints({team_id})
    team_errors = errors_by_team.get(team_id, [])
    team.set_validation_errors(team_errors)
    db.session.commit()
    invalidate_tournament_caches(tournament_id)
    log_action('team_validation_override_removed', 'team', team.id, {'team_code': team.team_code, 'reason': reason})
    db.session.commit()

    if team_errors:
        flash(
            f'Override removed. Team {team.team_code} now has {len(team_errors)} validation '
            f'error(s) and is marked invalid. Fix the roster or re-apply the override.',
            'warning',
        )
    else:
        flash(f'Override removed. Team {team.team_code} passes validation cleanly.', 'success')
    return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=team_id))


@registration_bp.route('/<int:tournament_id>/college/competitor/<int:competitor_id>/remove-event', methods=['POST'])
@serialize_sqlite_schedule_writer
def remove_competitor_event(tournament_id, competitor_id):
    """Remove a single event from a competitor's entry and re-validate the team."""
    from services.excel_io import _validate_college_entry_constraints
    tournament = db.get_or_404(Tournament, tournament_id)
    lock_tournament_schedule(tournament)
    competitor = db.get_or_404(CollegeCompetitor, competitor_id)
    if competitor.tournament_id != tournament_id:
        flash('Competitor not found in this tournament.', 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    event_name = (request.form.get('event_name') or '').strip()
    if not event_name:
        flash('No event specified.', 'error')
        return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=competitor.team_id))

    current_events = competitor.get_events_entered()
    updated_events = [e for e in current_events if str(e).strip() != event_name]
    competitor.set_events_entered(updated_events)

    # Also remove the partner entry for the removed event
    partners = competitor.get_partners()
    if event_name in partners:
        del partners[event_name]
        competitor.partners = json.dumps(partners)

    db.session.flush()

    # Re-validate team
    errors_by_team = _validate_college_entry_constraints({competitor.team_id})
    team = db.session.get(Team, competitor.team_id)
    if team:
        team_errors = errors_by_team.get(competitor.team_id, [])
        team.set_validation_errors(team_errors)

    db.session.commit()
    invalidate_tournament_caches(tournament_id)
    flash(f'Event "{event_name}" removed from {competitor.name}.', 'info')
    return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=competitor.team_id))


@registration_bp.route('/<int:tournament_id>/college/competitor/<int:competitor_id>/add-event', methods=['POST'])
@serialize_sqlite_schedule_writer
def add_competitor_event(tournament_id, competitor_id):
    """Add a single event to a competitor's entry and re-validate the team."""
    from services.excel_io import _validate_college_entry_constraints
    tournament = db.get_or_404(Tournament, tournament_id)
    lock_tournament_schedule(tournament)
    competitor = db.get_or_404(CollegeCompetitor, competitor_id)
    if competitor.tournament_id != tournament_id:
        flash('Competitor not found in this tournament.', 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    event_name = (request.form.get('event_name') or '').strip()
    partner_name = (request.form.get('partner_name') or '').strip()

    if not event_name:
        flash('No event specified.', 'error')
        return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=competitor.team_id))

    current_events = competitor.get_events_entered()
    if event_name not in current_events:
        current_events.append(event_name)
        competitor.set_events_entered(current_events)

    if partner_name:
        competitor.set_partner(event_name, partner_name)

    db.session.flush()

    # Re-validate team
    errors_by_team = _validate_college_entry_constraints({competitor.team_id})
    team = db.session.get(Team, competitor.team_id)
    if team:
        team_errors = errors_by_team.get(competitor.team_id, [])
        team.set_validation_errors(team_errors)

    db.session.commit()
    invalidate_tournament_caches(tournament_id)
    flash(f'Event "{event_name}" added to {competitor.name}.', 'info')
    return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=competitor.team_id))


@registration_bp.route('/<int:tournament_id>/college/competitor/<int:competitor_id>/set-partner', methods=['POST'])
@serialize_sqlite_schedule_writer
def set_competitor_partner(tournament_id, competitor_id):
    """Set or clear a competitor's partner for a specific event, then re-validate the team."""
    from services.excel_io import _validate_college_entry_constraints
    tournament = db.get_or_404(Tournament, tournament_id)
    lock_tournament_schedule(tournament)
    competitor = db.get_or_404(CollegeCompetitor, competitor_id)
    if competitor.tournament_id != tournament_id:
        flash('Competitor not found in this tournament.', 'error')
        return redirect(url_for('registration.college_registration', tournament_id=tournament_id))

    event_name = (request.form.get('event_name') or '').strip()
    partner_name = (request.form.get('partner_name') or '').strip()

    if not event_name:
        flash('No event specified.', 'error')
        return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=competitor.team_id))

    competitor.set_partner(event_name, partner_name)
    db.session.flush()

    # Re-validate team
    errors_by_team = _validate_college_entry_constraints({competitor.team_id})
    team = db.session.get(Team, competitor.team_id)
    if team:
        team_errors = errors_by_team.get(competitor.team_id, [])
        team.set_validation_errors(team_errors)

    db.session.commit()
    invalidate_tournament_caches(tournament_id)
    if partner_name:
        flash(f'Partner updated for {competitor.name} in "{event_name}".', 'info')
    else:
        flash(f'Partner removed for {competitor.name} in "{event_name}".', 'info')
    return redirect(url_for('registration.team_detail', tournament_id=tournament_id, team_id=competitor.team_id))


@registration_bp.route('/<int:tournament_id>/pro')
def pro_registration(tournament_id):
    """Legacy pro registration route now merged into the Pro dashboard."""
    db.get_or_404(Tournament, tournament_id)
    return redirect(url_for('main.pro_dashboard', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/new', methods=['GET', 'POST'])
@write_limit('30 per minute')  # Rate-limit competitor creation to prevent runaway imports.
def new_pro_competitor(tournament_id):
    """Add a new professional competitor."""
    tournament = db.get_or_404(Tournament, tournament_id)

    if request.method == 'POST':
        competitor = ProCompetitor(
            tournament_id=tournament_id,
            name=request.form.get('name'),
            gender=request.form.get('gender'),
            address=request.form.get('address'),
            phone=request.form.get('phone'),
            email=request.form.get('email'),
            shirt_size=request.form.get('shirt_size'),
            is_ala_member=request.form.get('is_ala_member') == 'on',
            pro_am_lottery_opt_in=request.form.get('pro_am_lottery') == 'on',
            is_left_handed_springboard=request.form.get('left_handed') == 'on',
            springboard_slow_heat=request.form.get('springboard_slow_heat') == 'on',
        )

        db.session.add(competitor)
        db.session.commit()
        invalidate_tournament_caches(tournament_id)

        # STRATHMARK: enroll the new pro competitor in the global database.
        # Non-blocking — any failure is logged and registration continues normally.
        from services.strathmark_sync import enroll_pro_competitor
        enroll_pro_competitor(competitor)

        # Persist free-text gear sharing details from the form so the auto-parser
        # has something to work with.  Resolution of partner names is deferred to
        # the competitor detail page (G1 audit fix 2026-04-07).
        gear_details_raw = (request.form.get('gear_sharing_details') or '').strip()
        if gear_details_raw:
            competitor.gear_sharing_details = gear_details_raw
            db.session.commit()
            flash('Gear sharing details saved — open competitor profile to resolve partners.', 'info')

        # Auto-parse gear-sharing details into structured map (non-blocking).
        # Audit gap #11 fix: previously a bare except: pass swallowed crashes
        # silently, leaving the gear field unparsed with no flash and no log.
        # We still allow registration to succeed (gear parsing is non-blocking),
        # but every failure now hits the audit log so a judge can investigate.
        try:
            from services.gear_sharing import auto_parse_and_warn
            gear_msgs = auto_parse_and_warn(competitor, tournament)
            if gear_msgs:
                db.session.commit()
            for msg in gear_msgs:
                flash(msg, 'info')
        except Exception as gear_exc:
            current_app.logger.warning(
                'auto_parse_and_warn failed for competitor %s (id=%s): %s',
                getattr(competitor, 'name', '?'),
                getattr(competitor, 'id', '?'),
                gear_exc,
                exc_info=True,
            )
            try:
                log_action(
                    'gear_parse_error', 'pro_competitor', competitor.id,
                    {'error_class': type(gear_exc).__name__, 'error_msg': str(gear_exc)[:500]},
                )
            except Exception:
                pass  # audit log failure must never block registration

        flash(text.FLASH['competitor_added'].format(name=competitor.name), 'success')
        return redirect(url_for('registration.pro_registration', tournament_id=tournament_id))

    return render_template('pro/new_competitor.html', tournament=tournament)


@registration_bp.route('/<int:tournament_id>/pro/<int:competitor_id>')
def pro_competitor_detail(tournament_id, competitor_id):
    """View and edit professional competitor details."""
    tournament = db.get_or_404(Tournament, tournament_id)
    competitor = db.get_or_404(ProCompetitor, competitor_id)
    if competitor.tournament_id != tournament.id:
        flash('Competitor not found in this tournament.', 'error')
        return redirect(url_for('registration.pro_registration', tournament_id=tournament_id))

    pro_events = Event.query.filter_by(tournament_id=tournament.id, event_type='pro').order_by(Event.name, Event.gender).all()
    event_name_by_id = {str(event.id): event.display_name for event in pro_events}
    event_name_lookup = {}
    for event in pro_events:
        event_name_lookup[event.name.strip().lower()] = event.display_name
        event_name_lookup[event.display_name.strip().lower()] = event.display_name

    event_labels = []
    for entered_event in competitor.get_events_entered():
        event_key = str(entered_event).strip()
        if not event_key:
            continue
        if event_key in event_name_by_id:
            event_labels.append((event_key, event_name_by_id[event_key]))
        else:
            event_labels.append((event_key, event_name_lookup.get(event_key.lower(), event_key)))

    # Build gear_sharing_labels with reciprocal status.
    from services.gear_sharing import normalize_person_name as _norm_name
    all_pro_comps_active = {
        _norm_name(c.name): c
        for c in ProCompetitor.query.filter_by(tournament_id=tournament.id, status='active').all()
    }
    gear_sharing_labels = []
    for event_key, partner in competitor.get_gear_sharing().items():
        label = event_name_by_id.get(str(event_key), event_name_lookup.get(str(event_key).strip().lower(), str(event_key)))
        partner_text = str(partner or '').strip()
        partner_on_roster = _norm_name(partner_text) in all_pro_comps_active if partner_text else False
        # Reciprocal is always Yes if the partner is on the active roster.
        gear_sharing_labels.append({
            'event_label': label,
            'event_key': event_key,
            'partner': partner_text,
            'reciprocal': partner_on_roster,
        })

    # Last 10 gear-related audit log entries for this competitor.
    from models.audit_log import AuditLog
    gear_audit = (
        AuditLog.query
        .filter_by(entity_type='pro_competitor', entity_id=competitor.id)
        .filter(AuditLog.action.like('gear%'))
        .order_by(AuditLog.created_at.desc())
        .limit(10)
        .all()
    )

    return render_template('pro/competitor_detail.html',
                           tournament=tournament,
                           competitor=competitor,
                           pro_events=pro_events,
                           event_labels=event_labels,
                           gear_sharing_labels=gear_sharing_labels,
                           gear_audit=gear_audit,
                           partner_map=competitor.get_partners())


@registration_bp.route('/<int:tournament_id>/pro/<int:competitor_id>/update-events', methods=['POST'])
@serialize_sqlite_schedule_writer
def update_pro_events(tournament_id, competitor_id):
    """Update pro competitor event enrollment, fees, and gear sharing."""
    tournament = db.get_or_404(Tournament, tournament_id)
    tournament = lock_tournament_schedule(tournament)
    competitor = db.get_or_404(ProCompetitor, competitor_id)
    if competitor.tournament_id != tournament.id:
        flash('Competitor not found in this tournament.', 'error')
        return redirect(url_for('registration.pro_registration', tournament_id=tournament_id))

    pro_events = Event.query.filter_by(tournament_id=tournament.id, event_type='pro').all()
    all_pro_names = [c.name for c in ProCompetitor.query.filter_by(tournament_id=tournament.id).all()]
    name_index = build_name_index(all_pro_names)
    selected_ids = set(request.form.getlist('event_ids'))
    competitor.set_events_entered(list(selected_ids))
    competitor.is_left_handed_springboard = request.form.get('left_handed') == 'on'
    competitor.springboard_slow_heat = request.form.get('springboard_slow_heat') == 'on'

    new_fees = {}
    new_paid = {}
    new_gear_sharing = {}
    new_partners = {}

    for event in pro_events:
        eid = str(event.id)
        fee_raw = (request.form.get(f'fee_{eid}') or '').strip()
        try:
            fee = float(fee_raw) if fee_raw else 0.0
        except (TypeError, ValueError):
            fee = 0.0
        paid = request.form.get(f'paid_{eid}') == 'on'
        gear_raw = (request.form.get(f'gear_{eid}') or '').strip()
        partner_raw = (request.form.get(f'partner_{eid}') or '').strip()
        gear = resolve_partner_name(gear_raw, name_index)
        partner = resolve_partner_name(partner_raw, name_index)

        if eid in selected_ids or fee > 0:
            new_fees[eid] = fee
            new_paid[eid] = paid
        if gear and normalize_person_name(gear) != normalize_person_name(competitor.name):
            new_gear_sharing[eid] = gear
        if partner and normalize_person_name(partner) != normalize_person_name(competitor.name):
            new_partners[eid] = partner

    # The form renders one row per pro event and nothing else, so it is
    # authoritative for exactly those keys and for no others. Rebuilding these
    # four columns from the loop alone therefore deletes every key the form
    # never had an input for.
    #
    # Measured on a copy of production, not inferred: entry_fees carries a
    # non-numeric 'relay' key on 23 of 49 pros (the relay lottery fee),
    # gear_sharing carries six distinct 'category:*' keys across 48 entries,
    # and partners carries a 'Partnered Axe Throw' key on 2. Opening a pro's
    # detail page and pressing Save with no edits deleted all of them. For gear
    # it was worse than a local loss: the reciprocal sync below read the
    # disappearance as a deliberate removal and stripped the partner's matching
    # entry too, so one no-op save on one competitor damaged two records.
    #
    # Written as "the form owns the keys it rendered" rather than "preserve
    # 'relay'" so the next non-numeric key is safe on the day somebody adds it.
    # A stray numeric key for an event that is not a pro event of this
    # tournament is carried forward on the same reasoning: this form never gave
    # the operator a way to change it, so this form must not be what removes it.
    form_owned = {str(event.id) for event in pro_events}

    def _carry_forward(rebuilt, stored):
        for key, value in (stored or {}).items():
            if key not in form_owned and key not in rebuilt:
                rebuilt[key] = value
        return rebuilt

    old_gear = competitor.get_gear_sharing()
    competitor.entry_fees = json.dumps(
        _carry_forward(new_fees, competitor.get_entry_fees()))
    competitor.fees_paid = json.dumps(
        _carry_forward(new_paid, competitor.get_fees_paid()))
    competitor.gear_sharing = json.dumps(
        _carry_forward(new_gear_sharing, old_gear))
    competitor.partners = json.dumps(
        _carry_forward(new_partners, competitor.get_partners()))

    # Write reciprocals and clear removed gear entries on partner competitors.
    from services.gear_sharing import sync_all_gear_for_competitor
    all_pro_comps = ProCompetitor.query.filter_by(tournament_id=tournament.id, status='active').all()
    pro_comps_by_norm = gear_roster_by_name(all_pro_comps)
    sync_all_gear_for_competitor(competitor, pro_comps_by_norm, old_gear=old_gear)

    log_action('pro_events_updated', 'pro_competitor', competitor.id, {
        'tournament_id': tournament_id,
        'events': list(selected_ids),
    })
    db.session.commit()
    invalidate_tournament_caches(tournament_id)
    flash(f'Events updated for {competitor.name}.', 'success')
    return redirect(url_for('registration.pro_competitor_detail', tournament_id=tournament_id, competitor_id=competitor_id))


# ---------------------------------------------------------------------------
# Pro gear-sharing manager
# ---------------------------------------------------------------------------

@registration_bp.route('/<int:tournament_id>/pro/gear-sharing')
def pro_gear_manager(tournament_id):
    """Gear-sharing audit and management dashboard for pro competitors."""
    tournament = db.get_or_404(Tournament, tournament_id)
    from services.gear_sharing import build_gear_report
    report = build_gear_report(tournament)
    pro_comps = ProCompetitor.query.filter_by(
        tournament_id=tournament_id, status='active'
    ).order_by(ProCompetitor.name).all()
    pro_events = Event.query.filter_by(
        tournament_id=tournament_id, event_type='pro'
    ).order_by(Event.name, Event.gender).all()
    college_events = Event.query.filter_by(
        tournament_id=tournament_id, event_type='college'
    ).order_by(Event.name, Event.gender).all()
    from models.competitor import CollegeCompetitor
    college_comps = CollegeCompetitor.query.filter_by(
        tournament_id=tournament_id, status='active'
    ).order_by(CollegeCompetitor.name).all()
    roster = gear_roster_by_name(pro_comps)
    return render_template(
        'pro/gear_sharing.html',
        tournament=tournament,
        report=report,
        ambiguous_ids={c.id for c in pro_comps if roster.get(normalize_person_name(c.name)) is None},
        pro_comps=pro_comps,
        pro_events=pro_events,
        college_events=college_events,
        college_comps=college_comps,
    )


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/parse', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_parse(tournament_id):
    """Parse free-text gear_sharing_details fields into structured gear_sharing maps."""
    tournament = db.get_or_404(Tournament, tournament_id)
    tournament = lock_tournament_schedule(tournament)
    from services.gear_sharing import parse_all_gear_details
    try:
        result = parse_all_gear_details(tournament)
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        msg = f'Gear parser complete: {result["parsed"]} competitor(s) structured'
        if result['skipped']:
            msg += f', {result["skipped"]} skipped (already structured)'
        if result['warnings']:
            msg += f', {len(result["warnings"])} warning(s)'
        msg += '.'
        flash(msg, 'success' if result['parsed'] > 0 else 'info')
    except Exception as e:
        db.session.rollback()
        flash(f'Gear parser error: {e}', 'error')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/sync-heats', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_sync_heats(tournament_id):
    """Detect and auto-fix gear-sharing conflicts in existing pro heats."""
    tournament = db.get_or_404(Tournament, tournament_id)
    tournament = lock_tournament_schedule(tournament)
    from services.gear_sharing import fix_heat_gear_conflicts
    try:
        result = fix_heat_gear_conflicts(tournament)
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        msg = f'Heat sync complete: {result["fixed"]} conflict(s) resolved.'
        if result['failed']:
            msg += f' {len(result["failed"])} conflict(s) could not be auto-resolved.'
            for fail in result['failed'][:3]:
                suggestions = fail.get('suggestions', [])
                if suggestions:
                    msg += f' [{fail["comp_a"]} / {fail["comp_b"]} in {fail["event"]} Heat {fail["heat"]}:'
                    msg += f' Try: {suggestions[0]}]'
        flash(msg, 'warning' if result['failed'] else 'success')
        log_action('gear_heat_sync', 'tournament', tournament_id, {
            'fixed': result['fixed'],
            'failed': len(result['failed']),
        })
    except Exception as e:
        db.session.rollback()
        current_app.logger.exception('Gear-sharing heat sync failed for tournament %s', tournament_id)
        log_action('gear_heat_sync_failed', 'tournament', tournament_id, {
            'error_type': type(e).__name__,
        })
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
        flash('Heat sync failed — check application logs and contact admin.', 'error')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


def _record_gear_edit(competitor, event_key, partner_name, pro_events=None):
    """Apply the same checks to inline and full form edits. Caller commits."""
    from services.gear_sharing import (
        format_gear_partner_names,
        gear_partner_names,
        is_using_value,
        sync_all_gear_for_competitor,
        sync_gear_bidirectional,
    )

    model = CollegeCompetitor if isinstance(competitor, CollegeCompetitor) else ProCompetitor
    roster = gear_roster_by_name(model.query.filter_by(
        tournament_id=competitor.tournament_id, status='active',
    ).all())
    previous = competitor.get_gear_sharing()
    # A table row edits one name. An explicit new declaration replaces
    # the event entry. Refuse stale row edits from another judge's tab.
    original = request.form.get('original_partner')
    old = previous.get(event_key, '')
    retained = []
    using = False
    if original is not None:
        names = gear_partner_names(old)
        if event_key not in previous or original not in (names or ['']):
            raise ValueError('This gear entry changed. Reload the report before editing it.')
        retained = [name for name in names if name != original]
        using = is_using_value(old)
    if partner_name:
        if competitor.status != 'active':
            raise ValueError('Choose an active borrower.')
        partner_key = normalize_person_name(partner_name)
        if partner_key not in roster:
            raise ValueError('Enter the exact name of an active competitor in this tournament.')
        partner = roster[partner_key]
        if partner is None or roster.get(normalize_person_name(competitor.name)) is None:
            raise ValueError('A name is ambiguous. Select the intended people by ID in Create Gear Group.')
        if partner.id == competitor.id:
            raise ValueError('Choose a different competitor for the loan.')
        if pro_events and not using:
            confirm_gear_entry(competitor, event_key, pro_events)
        if using or retained:
            retained.append(partner.name)
        else:
            sync_gear_bidirectional(competitor, partner, event_key)
    if retained or not partner_name:
        updated = dict(previous)
        if retained:
            updated[event_key] = format_gear_partner_names(retained, using=using)
        else:
            updated.pop(event_key, None)
        competitor.gear_sharing = json.dumps(updated)
    if event_key in previous:
        # A deleted or replaced loan must not survive on the old lender.
        sync_all_gear_for_competitor(competitor, roster, old_gear={event_key: previous[event_key]})


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/update', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_update(tournament_id):
    """Set or clear a single gear-sharing entry for a pro competitor."""
    tournament = db.get_or_404(Tournament, tournament_id)
    lock_tournament_schedule(tournament)
    try:
        competitor_id = int(request.form.get('competitor_id', ''))
    except (TypeError, ValueError):
        flash('Invalid competitor ID.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    competitor = db.get_or_404(ProCompetitor, competitor_id)
    if competitor.tournament_id != tournament_id:
        flash('Competitor not found in this tournament.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    if request.form.get('review_action') == 'no_missing_loan':
        if competitor.status != 'active' or not needs_gear_review(competitor.gear_sharing_details):
            flash('This entry no longer needs a gear review. Refresh the list.', 'warning')
        else:
            # A corrected check box cannot erase any existing shared items.
            competitor.gear_sharing_details = None
            log_action('gear_declaration_reviewed', 'pro_competitor', competitor.id, {
                'tournament_id': tournament_id, 'decision': 'no_missing_loan',
            }, use_request_transaction=True)
            db.session.commit()
            invalidate_tournament_caches(tournament_id)
            flash(f'Confirmed no additional loan for {competitor.name}.', 'success')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    raw_event_key = (request.form.get('event_key') or '').strip()
    partner_name = (request.form.get('partner_name') or '').strip()

    if not raw_event_key:
        flash('No event key specified.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    from services.gear_sharing import normalize_gear_key_to_event_id
    pro_events = Event.query.filter_by(tournament_id=tournament_id, event_type='pro').all()
    event_key = (raw_event_key if raw_event_key in competitor.get_gear_sharing()
                 else normalize_gear_key_to_event_id(raw_event_key, pro_events))

    try:
        _record_gear_edit(competitor, event_key, partner_name, pro_events)
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))
    if partner_name:
        flash(f'Gear sharing saved for {competitor.name} and {partner_name}.', 'success')
        # Warn when heats already exist for the affected event.
        event_obj = next((e for e in pro_events if str(e.id) == str(event_key)), None)
        if event_obj and event_obj.heats.count() > 0:
            flash(
                f'Note: heats already exist for {event_obj.display_name}. '
                'Run "Sync Heat Conflicts" to update gear-conflict placement.',
                'warning',
            )
    else:
        flash(f'Gear sharing entry removed for {competitor.name} (key "{event_key}").', 'info')

    db.session.commit()
    invalidate_tournament_caches(tournament_id)
    log_action('gear_sharing_updated', 'pro_competitor', competitor_id, {
        'event_key': event_key,
        'partner': partner_name,
    })
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/update-ajax', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_update_ajax(tournament_id):
    """AJAX JSON endpoint for inline gear-sharing edits in the dashboard unresolved table."""
    lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    try:
        competitor_id = int(request.form.get('competitor_id', ''))
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'Invalid competitor ID'}), 400

    competitor = db.get_or_404(ProCompetitor, competitor_id)
    if competitor.tournament_id != tournament_id:
        return jsonify({'ok': False, 'error': 'Competitor not found in this tournament'}), 403

    raw_event_key = (request.form.get('event_key') or '').strip()
    partner_name = (request.form.get('partner_name') or '').strip()

    if not raw_event_key:
        return jsonify({'ok': False, 'error': 'No event key specified'}), 400

    from services.gear_sharing import normalize_gear_key_to_event_id
    pro_events = Event.query.filter_by(tournament_id=tournament_id, event_type='pro').all()
    event_key = (raw_event_key if raw_event_key in competitor.get_gear_sharing()
                 else normalize_gear_key_to_event_id(raw_event_key, pro_events))

    try:
        _record_gear_edit(competitor, event_key, partner_name, pro_events)
    except ValueError as exc:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(exc)}), 400

    try:
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        log_action('gear_sharing_updated', 'pro_competitor', competitor_id, {
            'event_key': event_key,
            'partner': partner_name,
            'via': 'ajax',
        })
        flash(f'Updated the declaration for {competitor.name}. Review any heat conflicts below.', 'success')
        return jsonify({'ok': True, 'partner_saved': partner_name, 'event_key': event_key})
    except Exception as exc:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(exc)}), 500


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/remove', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_remove(tournament_id):
    """Remove a gear-sharing entry from a pro competitor."""
    lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    try:
        competitor_id = int(request.form.get('competitor_id', ''))
    except (TypeError, ValueError):
        flash('Invalid competitor ID.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    competitor = db.get_or_404(ProCompetitor, competitor_id)
    if competitor.tournament_id != tournament_id:
        flash('Competitor not found.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    event_key = (request.form.get('event_key') or '').strip()
    sharing = competitor.get_gear_sharing()
    if event_key in sharing:
        try:
            _record_gear_edit(competitor, event_key, '', [])
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), 'error')
            return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        log_action('gear_sharing_removed', 'pro_competitor', competitor_id, {'event_key': event_key})
        flash(f'Gear sharing entry removed for {competitor.name}.', 'info')
    else:
        flash('Entry not found — nothing removed.', 'warning')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/auto-assign-partners', methods=['POST'])
def auto_assign_pro_partners_route(tournament_id):
    """Auto assign partners for pro partnered events."""
    tournament = db.get_or_404(Tournament, tournament_id)
    from services.partner_matching import auto_assign_pro_partners

    summary = auto_assign_pro_partners(tournament)
    db.session.commit()
    invalidate_tournament_caches(tournament_id)
    log_action('pro_partners_auto_assigned', 'tournament', tournament_id, summary)
    confirmed = summary.get('confirmed_pairs', 0)
    new_pairs = summary.get('assigned_pairs', 0)
    one_sided = summary.get('one_sided_claims', 0)
    unmatched = summary.get('unmatched', 0)
    parts = [
        f"Confirmed {confirmed} reciprocal pair(s)",
        f"auto-paired {new_pairs} new pair(s)",
        f"across {summary['event_count']} event(s)",
    ]
    flash('. '.join(parts) + '.', 'success')
    if one_sided:
        flash(
            f"{one_sided} one-sided claim(s) need operator review (partner field references "
            f"a name that doesn't reciprocate). Open the partnered event preflight to resolve.",
            'warning',
        )
    if unmatched:
        flash(
            f"{unmatched} competitor(s) could not be paired (odd pool or gender imbalance). "
            f"Drop or pair manually before generating heats.",
            'warning',
        )
    return redirect(url_for('registration.pro_registration', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/complete-pairs', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_complete_pairs(tournament_id):
    """Write reciprocal gear-sharing entries for all one-sided pairs."""
    tournament = lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    from services.gear_sharing import complete_one_sided_pairs
    try:
        result = complete_one_sided_pairs(tournament)
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        log_action('gear_complete_pairs', 'tournament', tournament_id, result)
        flash(f'Reciprocals written for {result["completed"]} one-sided gear pair(s).', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error completing pairs: {e}', 'error')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/cleanup-scratched', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_cleanup_scratched(tournament_id):
    """Remove gear-sharing entries referencing scratched competitors."""
    tournament = lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    from services.gear_sharing import cleanup_scratched_gear_entries
    try:
        result = cleanup_scratched_gear_entries(tournament)
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        log_action('gear_cleanup_scratched', 'tournament', tournament_id, {
            'cleaned': result['cleaned'],
            'affected': result['affected'],
        })
        if result['cleaned']:
            flash(
                f'Cleaned {result["cleaned"]} stale gear reference(s) from'
                f' {len(result["affected"])} competitor(s). '
                'Remaining borrowers stay linked. Confirm the item is still available.',
                'success',
            )
        else:
            flash('No stale gear references found.', 'info')
    except Exception as e:
        db.session.rollback()
        flash(f'Error cleaning up scratched entries: {e}', 'error')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/cleanup-non-enrolled', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_cleanup_non_enrolled(tournament_id):
    """Remove gear-sharing entries pointing at events the competitor is not enrolled in."""
    tournament = lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    from services.gear_sharing import cleanup_non_enrolled_gear_entries
    try:
        result = cleanup_non_enrolled_gear_entries(tournament)
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        log_action('gear_cleanup_non_enrolled', 'tournament', tournament_id, {
            'cleaned': result['cleaned'],
            'pro_cleaned': result['pro_cleaned'],
            'college_cleaned': result['college_cleaned'],
            'affected': result['affected'],
        })
        if result['cleaned']:
            flash(
                f'Removed {result["cleaned"]} stale gear entry(s) from'
                f' {len(result["affected"])} competitor(s) — these referenced events they are not enrolled in.',
                'success',
            )
        else:
            flash('No stale gear entries for non-enrolled events.', 'info')
    except Exception as e:
        db.session.rollback()
        flash(f'Error cleaning up non-enrolled gear entries: {e}', 'error')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/auto-partners', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_auto_partners(tournament_id):
    """Apply only matching, unclaimed partner confirmations."""
    tournament = lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    from services.gear_sharing import auto_populate_partners_from_gear
    try:
        result = auto_populate_partners_from_gear(tournament)
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        log_action('gear_auto_partners', 'tournament', tournament_id, result)
        flash(
            f'Applied reciprocal USING confirmations for {result["updated"]} competitor(s).',
            'success',
        )
    except Exception as e:
        db.session.rollback()
        flash(f'Error auto-populating partners: {e}', 'error')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/parse-review')
def pro_gear_parse_review(tournament_id):
    """Show proposed gear-sharing parse results for review before committing."""
    tournament = db.get_or_404(Tournament, tournament_id)
    from services.gear_sharing import build_parse_review
    rows = build_parse_review(tournament)
    return render_template(
        'pro/gear_parse_review.html',
        tournament=tournament,
        rows=rows,
    )


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/parse-confirm', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_parse_confirm(tournament_id):
    """Commit approved parse rows from the parse-review page."""
    tournament = lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    from services.gear_sharing import (
        build_parse_review,
        normalize_person_name,
        sync_all_gear_for_competitor,
    )
    all_pro_comps = ProCompetitor.query.filter_by(
        tournament_id=tournament_id, status='active'
    ).all()
    pro_comps_by_norm = gear_roster_by_name(all_pro_comps)

    try:
        rows = build_parse_review(tournament)
        confirmed = 0
        for row in rows:
            comp = row['competitor']
            field_name = f'confirm_{comp.id}'
            if request.form.get(field_name) != 'on':
                continue
            old_gear = comp.get_gear_sharing()
            # Merge proposed gear into existing map (don't wipe existing entries).
            merged = dict(old_gear)
            merged.update(row['proposed_gear_map'])
            comp.gear_sharing = json.dumps(merged)
            sync_all_gear_for_competitor(comp, pro_comps_by_norm, old_gear=old_gear)
            log_action('gear_parse_confirmed', 'pro_competitor', comp.id, {
                'proposed': row['proposed_gear_map'],
            })
            confirmed += 1

        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        flash(f'Gear parse confirmed for {confirmed} competitor(s).', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error confirming parse: {e}', 'error')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/group-create', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_group_create(tournament_id):
    return _create_gear_group(tournament_id, 'pro')


@registration_bp.route('/<int:tournament_id>/college/gear-sharing/group-create', methods=['POST'])
@serialize_sqlite_schedule_writer
def college_gear_group_create(tournament_id):
    return _create_gear_group(tournament_id, 'college')


def _create_gear_group(tournament_id, division):
    """One physical item can serve any number of competing entries."""
    lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    model = ProCompetitor if division == 'pro' else CollegeCompetitor
    group_name = (request.form.get('group_name') or '').strip()
    event_key = (request.form.get('event_key') or '').strip()
    competitor_ids_raw = request.form.getlist('competitor_ids')

    if not group_name or not event_key:
        flash('Group name and event key are required.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    try:
        comp_ids = [int(v) for v in competitor_ids_raw if str(v).strip()]
    except (TypeError, ValueError):
        flash('Invalid competitor ID in group selection.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    if len(comp_ids) < 2:
        flash('Select at least 2 competitors to form a gear group.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    comps = model.query.filter(
        model.id.in_(comp_ids), model.tournament_id == tournament_id, model.status == 'active',
    ).all()
    if len(comps) < 2 or len(comps) != len(set(comp_ids)):
        flash('Could not find the selected competitors.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    from services.gear_sharing import (
        create_gear_group,
        event_matches_gear_key,
        normalize_gear_key_to_event_id,
    )
    events = Event.query.filter_by(tournament_id=tournament_id, event_type=division).all()
    resolved_key = normalize_gear_key_to_event_id(event_key, events)
    if not any(event_matches_gear_key(e, resolved_key) for e in events):
        flash('Select an event in this division.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    try:
        count = create_gear_group(comps, resolved_key, group_name)
        if division == 'pro':
            for member in comps:
                confirm_gear_entry(member, resolved_key, events)
        log_action('gear_group_created', 'tournament', tournament_id, {
            'group_name': group_name, 'division': division,
            'event_key': resolved_key, 'competitor_ids': comp_ids,
        }, use_request_transaction=True)
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        flash(f'Gear group "{group_name}" set for {count} competitor(s).', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error creating gear group: {e}', 'error')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/group-remove', methods=['POST'])
@serialize_sqlite_schedule_writer
def pro_gear_group_remove(tournament_id):
    """Remove a gear-sharing group entry from one or all members."""
    lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    group_name = (request.form.get('group_name') or '').strip()
    event_key = (request.form.get('event_key') or '').strip()
    remove_all = request.form.get('remove_all') == 'on'

    try:
        competitor_id = int(request.form.get('competitor_id', '') or 0)
    except (TypeError, ValueError):
        competitor_id = 0

    group_value = f'group:{group_name}'
    removed = 0
    if remove_all:
        targets = ProCompetitor.query.filter_by(
            tournament_id=tournament_id, status='active'
        ).all()
        for comp in targets:
            gear = comp.get_gear_sharing()
            if gear.get(event_key) == group_value:
                del gear[event_key]
                comp.gear_sharing = json.dumps(gear)
                removed += 1
    elif competitor_id:
        comp = db.session.get(ProCompetitor, competitor_id)
        if comp and comp.tournament_id == tournament_id:
            gear = comp.get_gear_sharing()
            if gear.get(event_key) == group_value:
                del gear[event_key]
                comp.gear_sharing = json.dumps(gear)
                removed += 1

    if removed:
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        log_action('gear_group_removed', 'tournament', tournament_id, {
            'group_name': group_name,
            'event_key': event_key,
            'competitor_id': competitor_id,
            'remove_all': remove_all,
        })
        flash(f'Removed {removed} competitor(s) from gear group "{group_name}".', 'info')
    else:
        flash('No matching gear group entries found.', 'warning')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/college/gear-sharing/update', methods=['POST'])
@serialize_sqlite_schedule_writer
def college_gear_update(tournament_id):
    """Set a gear-sharing entry for a college competitor."""
    lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    from models.competitor import CollegeCompetitor
    try:
        competitor_id = int(request.form.get('competitor_id', ''))
    except (TypeError, ValueError):
        flash('Invalid competitor ID.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    comp = db.get_or_404(CollegeCompetitor, competitor_id)
    if comp.tournament_id != tournament_id:
        flash('Competitor not found.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    event_key = (request.form.get('event_key') or '').strip()
    partner_name = (request.form.get('partner_name') or '').strip()

    if not event_key:
        flash('No event key specified.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    if partner_name:
        try:
            _record_gear_edit(comp, event_key, partner_name)
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), 'error')
            return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        log_action('college_gear_updated', 'college_competitor', competitor_id, {
            'event_key': event_key, 'partner': partner_name,
        })
        flash(f'College gear sharing set: {comp.name} + {partner_name}.', 'success')
    else:
        flash('No partner name — use Remove to delete the entry.', 'warning')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/college/gear-sharing/update-ajax', methods=['POST'])
@serialize_sqlite_schedule_writer
def college_gear_update_ajax(tournament_id):
    """AJAX: Set a gear-sharing entry for a college competitor and return JSON."""
    lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    from models.competitor import CollegeCompetitor
    try:
        competitor_id = int(request.form.get('competitor_id', ''))
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'Invalid competitor ID.'})

    comp = db.session.get(CollegeCompetitor, competitor_id)
    if not comp or comp.tournament_id != tournament_id:
        return jsonify({'ok': False, 'error': 'Competitor not found.'})

    event_key = (request.form.get('event_key') or '').strip()
    partner_name = (request.form.get('partner_name') or '').strip()

    if not event_key:
        return jsonify({'ok': False, 'error': 'No event key specified.'})
    if not partner_name:
        return jsonify({'ok': False, 'error': 'No partner name specified.'})

    try:
        _record_gear_edit(comp, event_key, partner_name)
    except ValueError as exc:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(exc)}), 400
    db.session.commit()
    invalidate_tournament_caches(tournament_id)
    log_action('college_gear_updated', 'college_competitor', competitor_id, {
        'event_key': event_key, 'partner': partner_name,
    })
    flash(f'Updated the declaration for {comp.name}. Review any heat conflicts below.', 'success')
    return jsonify({'ok': True, 'partner': partner_name})


@registration_bp.route('/<int:tournament_id>/college/gear-sharing/remove', methods=['POST'])
@serialize_sqlite_schedule_writer
def college_gear_remove(tournament_id):
    """Remove a gear-sharing entry from a college competitor."""
    lock_tournament_schedule(db.get_or_404(Tournament, tournament_id))
    from models.competitor import CollegeCompetitor
    try:
        competitor_id = int(request.form.get('competitor_id', ''))
    except (TypeError, ValueError):
        flash('Invalid competitor ID.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    comp = db.get_or_404(CollegeCompetitor, competitor_id)
    if comp.tournament_id != tournament_id:
        flash('Competitor not found.', 'error')
        return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))

    event_key = (request.form.get('event_key') or '').strip()
    if event_key in comp.get_gear_sharing():
        try:
            _record_gear_edit(comp, event_key, '')
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), 'error')
            return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))
        db.session.commit()
        invalidate_tournament_caches(tournament_id)
        log_action('college_gear_removed', 'college_competitor', competitor_id, {'event_key': event_key})
        flash(f'College gear sharing entry removed for {comp.name}.', 'info')
    else:
        flash('Entry not found.', 'warning')
    return redirect(url_for('registration.pro_gear_manager', tournament_id=tournament_id))


@registration_bp.route('/<int:tournament_id>/pro/gear-sharing/print')
@record_print('gear_sharing_print')
def pro_gear_print(tournament_id):
    """Printable gear-sharing report grouped by equipment category."""
    tournament = db.get_or_404(Tournament, tournament_id)
    from services.gear_sharing import build_gear_report
    report = build_gear_report(tournament)
    pro_events = Event.query.filter_by(
        tournament_id=tournament_id, event_type='pro'
    ).order_by(Event.name, Event.gender).all()
    return render_template(
        'pro/gear_sharing_print.html',
        tournament=tournament,
        report=report,
        pro_events=pro_events,
    )


@registration_bp.route('/<int:tournament_id>/pro/<int:competitor_id>/scratch', methods=['POST'])
def scratch_pro_competitor(tournament_id, competitor_id):
    """Scratch a professional competitor via the cascade preview flow."""
    competitor = db.get_or_404(ProCompetitor, competitor_id)
    if competitor.tournament_id != tournament_id:
        flash('Competitor not found in this tournament.', 'error')
        return redirect(url_for('registration.pro_registration', tournament_id=tournament_id))

    # Delegate to the cascade preview so the judge sees all downstream effects
    # before confirming.  The preview page handles the actual scratch on confirm.
    return redirect(
        url_for(
            'scoring.scratch_preview',
            tournament_id=tournament_id,
            competitor_id=competitor_id,
            competitor_type='pro',
        )
    )


def _remove_college_competitor_from_unfinished_heats(competitor_id: int, tournament_id: int):
    """Remove a competitor from uncompleted college heats and stand assignments.

    Writes the roster once per heat via heat.set_roster, which is what puts the
    removal in the HeatAssignment rows. Without that write, validation reports
    false positives and judge sheets keep showing the scratched competitor.
    """
    heats = Heat.query.join(Event).filter(
        Event.tournament_id == tournament_id,
        Event.id == Heat.event_id,
        Event.event_type == 'college',
        Heat.status != 'completed'
    ).all()

    for heat in heats:
        comp_ids = heat.get_competitors()
        if competitor_id in comp_ids:
            # One roster write.  This was a `remove_competitor`, then a
            # hand-rolled delete out of the stand dict, then a
            # `sync_assignments` to copy the pair into the rows; three writes
            # to say the competitor is out of this heat.
            comp_ids.remove(competitor_id)
            assignments = heat.get_stand_assignments()
            assignments.pop(str(competitor_id), None)
            heat.set_roster('college', comp_ids, assignments)


def _remove_pro_competitor_from_unfinished_heats(competitor_id: int, tournament_id: int):
    """Remove a competitor from uncompleted pro heats and stand assignments.

    Writes the roster once per heat via heat.set_roster, which is what puts the
    removal in the HeatAssignment rows. See companion docstring on the college
    variant above.
    """
    heats = Heat.query.join(Event).filter(
        Event.tournament_id == tournament_id,
        Event.id == Heat.event_id,
        Event.event_type == 'pro',
        Heat.status != 'completed'
    ).all()

    for heat in heats:
        comp_ids = heat.get_competitors()
        if competitor_id in comp_ids:
            # See the college variant above.
            comp_ids.remove(competitor_id)
            assignments = heat.get_stand_assignments()
            assignments.pop(str(competitor_id), None)
            heat.set_roster('pro', comp_ids, assignments)


# ---------------------------------------------------------------------------
# #14 — Competitor headshot upload
# ---------------------------------------------------------------------------

_ALLOWED_IMAGE_EXTS = {'jpg', 'jpeg', 'png', 'webp'}
_ALLOWED_IMAGE_MAGIC = {
    b'\xff\xd8\xff',           # JPEG
    b'\x89PNG',                # PNG
    b'RIFF',                   # WebP (RIFF....WEBP)
}


def _validate_image(file_storage) -> bool:
    """Return True if the file has an allowed extension and image magic bytes."""
    name = file_storage.filename or ''
    if '.' not in name:
        return False
    ext = name.rsplit('.', 1)[1].lower()
    if ext not in _ALLOWED_IMAGE_EXTS:
        return False
    header = file_storage.stream.read(8)
    file_storage.stream.seek(0)
    return any(header.startswith(magic) for magic in _ALLOWED_IMAGE_MAGIC)


@registration_bp.route('/<int:tournament_id>/pro/<int:competitor_id>/upload-headshot', methods=['POST'])
def upload_pro_headshot(tournament_id, competitor_id):
    """Upload a headshot image for a pro competitor."""
    competitor = db.get_or_404(ProCompetitor, competitor_id)
    if competitor.tournament_id != tournament_id:
        flash('Competitor not found in this tournament.', 'error')
        return redirect(url_for('registration.pro_registration', tournament_id=tournament_id))

    f = request.files.get('headshot')
    if not f or not f.filename:
        flash('No image file selected.', 'error')
        return redirect(url_for('registration.pro_competitor_detail',
                                tournament_id=tournament_id, competitor_id=competitor_id))

    if not _validate_image(f):
        flash('Invalid image. Use JPG, PNG, or WebP.', 'error')
        return redirect(url_for('registration.pro_competitor_detail',
                                tournament_id=tournament_id, competitor_id=competitor_id))

    import os
    import uuid as _uuid
    ext = f.filename.rsplit('.', 1)[1].lower()
    filename = f'headshot_{_uuid.uuid4().hex}.{ext}'
    headshots_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], 'headshots')
    os.makedirs(headshots_dir, exist_ok=True)
    save_path = os.path.join(headshots_dir, filename)
    f.save(save_path)

    # Delete old headshot file if present
    if competitor.headshot_filename:
        old_path = os.path.join(headshots_dir, competitor.headshot_filename)
        try:
            os.remove(old_path)
        except OSError:
            pass

    competitor.headshot_filename = filename
    db.session.commit()
    invalidate_tournament_caches(tournament_id)
    log_action('headshot_uploaded', 'pro_competitor', competitor_id, {'filename': filename})
    flash(f'Headshot uploaded for {competitor.name}.', 'success')
    return redirect(url_for('registration.pro_competitor_detail',
                            tournament_id=tournament_id, competitor_id=competitor_id))


@registration_bp.route('/headshots/<path:filename>')
def serve_headshot(filename):
    """Serve uploaded headshot images."""
    import os

    from flask import abort as flask_abort
    from flask import send_from_directory
    headshots_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], 'headshots')
    # Security: disallow path traversal
    if '..' in filename or filename.startswith('/') or '\\' in filename:
        flask_abort(400)
    if (
        getattr(current_user, 'is_authenticated', False)
        and getattr(current_user, 'tournament_id', None) is not None
    ):
        owner = (
            ProCompetitor.query.filter_by(headshot_filename=filename).first()
            or CollegeCompetitor.query.filter_by(headshot_filename=filename).first()
        )
        if owner is None:
            flask_abort(404)
        if not current_user.can_access_tournament(owner.tournament_id):
            flask_abort(403)
    return send_from_directory(headshots_dir, filename)

"""Printable heat sheets and blank judge recording sheets (PDF / HTML fallback)."""
from __future__ import annotations

from typing import Any

from flask import abort, flash, redirect, render_template, url_for

from database import db
from models import Event, Tournament
from routes.scoring import scoring_bp
from routes.scoring.helpers import (
    _competitor_lookup,
    _event_for_tournament_or_404,
    _existing_results,
    _heat_for_tournament_or_404,
    _normalized_heat_competitor_ids,
)
from services.print_catalog import record_print


@scoring_bp.route('/<int:tournament_id>/heat/<int:heat_id>/pdf')
def heat_sheet_pdf(tournament_id: int, heat_id: int):
    """Printable heat sheet for a single heat (WeasyPrint PDF or HTML fallback)."""
    tournament = db.get_or_404(Tournament, tournament_id)
    heat = _heat_for_tournament_or_404(tournament_id, heat_id)
    event = heat.event

    competitor_ids = _normalized_heat_competitor_ids(heat)
    comp_lookup = _competitor_lookup(event, competitor_ids)
    result_lookup = _existing_results(event, competitor_ids)
    assignments = heat.get_stand_assignments()

    competitors = []
    for cid in competitor_ids:
        comp = comp_lookup.get(cid)
        result = result_lookup.get(cid)
        competitors.append({
            'id': cid,
            'name': comp.display_name if comp else f'Unknown ({cid})',
            'stand': assignments.get(str(cid)),
            'result_value': result.result_value if result else None,
            'run1_value': result.run1_value if result else None,
            'run2_value': result.run2_value if result else None,
            'status': result.status if result else 'pending',
        })

    html = render_template(
        'scoring/heat_sheet_print.html',
        tournament=tournament,
        event=event,
        heat=heat,
        competitors=competitors,
    )

    try:
        from weasyprint import HTML as WP_HTML  # type: ignore
        pdf_bytes = WP_HTML(string=html).write_pdf()
        return pdf_bytes, 200, {
            'Content-Type': 'application/pdf',
            'Content-Disposition': f'inline; filename="heat_{heat.heat_number}_run{heat.run_number}.pdf"',
        }
    except ImportError:
        return html, 200, {'Content-Type': 'text/html'}


def _safe_filename_part(name: str) -> str:
    """Strip characters that break Content-Disposition filenames."""
    return ''.join(c if c.isalnum() or c in ('-', '_') else '_' for c in name)


def _render_judge_sheet_html(sheets: list[Any], tournament: Tournament) -> str:
    """Render the template with a uniform sheets list (one or many events)."""
    return render_template(
        'scoring/judge_sheet.html',
        sheets=sheets,
        year=tournament.year if tournament else '',
        event_date=None,
    )


def _judge_sheet_response(html: str, filename: str):
    """Return a WeasyPrint PDF if available; otherwise return print HTML."""
    try:
        from weasyprint import HTML as WP_HTML  # type: ignore
        pdf_bytes = WP_HTML(string=html).write_pdf()
        return pdf_bytes, 200, {
            'Content-Type': 'application/pdf',
            'Content-Disposition': f'attachment; filename="{filename}.pdf"',
        }
    except ImportError:
        return html, 200, {'Content-Type': 'text/html'}


@scoring_bp.route('/<int:tournament_id>/event/<int:event_id>/judge-sheet')
def judge_sheet_for_event(tournament_id: int, event_id: int):
    """Blank judge sheet PDF (or HTML fallback) for a single event."""
    from services.judge_sheet import get_event_heats_for_judging

    tournament = db.get_or_404(Tournament, tournament_id)
    event = _event_for_tournament_or_404(tournament_id, event_id)
    sheet = get_event_heats_for_judging(event.id)
    if sheet is None:
        abort(404)

    html = _render_judge_sheet_html([sheet], tournament)
    filename = f'judge_sheet_{_safe_filename_part(event.display_name)}'
    return _judge_sheet_response(html, filename)


@scoring_bp.route('/<int:tournament_id>/judge-sheets/all')
@record_print('judge_sheet_all')
def judge_sheets_all(tournament_id: int):
    """Concatenated judge sheet document for every event with heats assigned."""
    from services.judge_sheet import get_event_heats_for_judging

    tournament = db.get_or_404(Tournament, tournament_id)
    events = (
        Event.query
        .filter_by(tournament_id=tournament.id)
        .order_by(Event.event_type.asc(), Event.id.asc())
        .all()
    )
    sheets = []
    for event in events:
        sheet = get_event_heats_for_judging(event.id)
        if sheet and sheet['heats']:
            sheets.append(sheet)

    if not sheets:
        flash('No events with heats are available for judge sheets yet.', 'warning')
        return redirect(url_for('main.tournament_detail', tournament_id=tournament.id))

    html = _render_judge_sheet_html(sheets, tournament)
    filename = f'judge_sheets_tournament_{tournament.id}'
    return _judge_sheet_response(html, filename)

"""Shared helpers for the scoring routes package."""
from __future__ import annotations

import logging
from typing import Any

from flask import abort, jsonify, request
from flask_login import current_user

from database import db
from models import Event, Heat, Tournament
from services.scoring_workflow import (
    competitor_lookup_for_event,
    existing_results_for_event,
)

logger = logging.getLogger(__name__)


def _event_for_tournament_or_404(tournament_id: int, event_id: int) -> Event:
    event = db.get_or_404(Event, event_id)
    if event.tournament_id != tournament_id:
        abort(404)
    return event


def _heat_for_tournament_or_404(tournament_id: int, heat_id: int) -> Heat:
    heat = db.get_or_404(Heat, heat_id)
    if not heat.event or heat.event.tournament_id != tournament_id:
        abort(404)
    return heat


def _is_async() -> bool:
    return (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or request.accept_mimetypes.best_match(
            ['application/json', 'text/html']
        ) == 'application/json'
    )


def _json_error(code: str, message: str, status_code: int, **extra: Any):
    payload: dict[str, Any] = {
        'ok': False,
        'category': 'error',
        'message': message,
        'error': {'code': code, 'message': message},
    }
    payload.update(extra)
    return jsonify(payload), status_code


def _current_user_id() -> int | None:
    """Return authenticated user id, or None for anonymous/dev sessions."""
    if current_user and current_user.is_authenticated:
        return current_user.id
    return None


def _current_user_can_score_tournament(tournament_id: int) -> bool:
    if not current_user.is_authenticated or not getattr(current_user, 'can_score', False):
        return False
    return bool(current_user.can_access_tournament(tournament_id))


def _normalized_heat_competitor_ids(heat: Heat) -> list[int]:
    competitor_ids: list[int] = []
    for entry in heat.get_competitors():
        if isinstance(entry, dict):
            entry = entry.get('id')
        if entry in (None, ''):
            continue
        competitor_ids.append(int(entry))
    return competitor_ids


def _push_strathmark_results(event: Event, tournament_id: int) -> None:
    """Attempt to push finalized results to STRATHMARK for eligible event types.

    Covers pro SB/UH and college SB Speed / UH Speed events. All STRATHMARK
    calls are non-blocking — failures are logged, never raised.
    """
    if event.handicap_authority_mode == 'shadow':
        return
    try:
        from services import strathmark_sync
        tournament = db.session.get(Tournament, tournament_id)
        year = tournament.year if tournament else 0

        if event.event_type == 'pro' and event.stand_type in ('standing_block', 'underhand'):
            strathmark_sync.push_pro_event_results(event, year)
        elif strathmark_sync.is_college_sb_uh_speed(event):
            strathmark_sync.push_college_event_results(event, year)
    except Exception as exc:
        logger.error(
            'STRATHMARK: unexpected error in _push_strathmark_results: %s', exc
        )


def _competitor_lookup(event: Event, competitor_ids: list[int]) -> dict[int, Any]:
    return competitor_lookup_for_event(event, competitor_ids)


def _existing_results(event: Event, competitor_ids: list[int]) -> dict[int, Any]:
    return existing_results_for_event(event, competitor_ids)

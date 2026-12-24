"""Offline scoring package manifest, ops dashboard, and HMAC replay endpoints."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from flask import Response, abort, current_app, g, jsonify, render_template, request, url_for
from flask_login import current_user

import routes.scoring as _scoring_pkg
import strings as text
from database import db
from models import Event, Heat, Tournament
from routes.scoring import scoring_bp
from routes.scoring.helpers import (
    _current_user_can_score_tournament,
    _json_error,
)
from services.scoring_workflow import heat_submission_identity

_OFFLINE_PACKAGE_SCHEMA_VERSION = 2
_OFFLINE_QUEUE_MAX_AGE = timedelta(days=30)
_OFFLINE_ASSET_FILENAMES = (
    'vendor/bootstrap/css/bootstrap.min.css',
    'vendor/bootstrap-icons/font/bootstrap-icons.min.css',
    'vendor/bootstrap-icons/font/fonts/bootstrap-icons.woff2?2820a3852bdb9a5832199cc61cec4e65',
    'vendor/bootstrap-icons/font/fonts/bootstrap-icons.woff?2820a3852bdb9a5832199cc61cec4e65',
    'vendor/bootstrap/js/bootstrap.bundle.min.js',
    'css/theme.css',
    'img/favicon.svg',
    'img/missoula-pro-am-logo.png',
    'offline_queue.js',
    'js/offline_queue_shared.js',
    'js/onboarding.js',
    'js/csp_handlers.js',
)


def _offline_build_id() -> str:
    configured = str(current_app.config.get('OFFLINE_BUILD_ID') or '').strip()
    if configured:
        return configured
    for key in ('RAILWAY_GIT_COMMIT_SHA', 'GIT_COMMIT_SHA', 'SOURCE_VERSION'):
        value = os.environ.get(key, '').strip()
        if value:
            return value

    hasher = hashlib.sha256()
    for relative in (
        'app.py',
        'routes/scoring/__init__.py',
        'routes/scoring/heat_entry.py',
        'routes/scoring/offline_replay.py',
        'services/scoring_workflow.py',
        'templates/scoring/enter_heat.html',
        'static/sw.js',
        'static/offline_queue.js',
        'static/js/offline_queue_shared.js',
    ):
        try:
            with open(os.path.join(current_app.root_path, relative), 'rb') as source:
                hasher.update(source.read())
        except OSError:
            hasher.update(relative.encode('utf-8'))
    return hasher.hexdigest()[:20]


def _offline_schedule_snapshot(tournament_id: int) -> tuple[str, list[Heat]]:
    heats = (
        Heat.query.join(Event, Heat.event_id == Event.id)
        .filter(Event.tournament_id == tournament_id)
        .order_by(
            Event.id,
            Heat.heat_number,
            Heat.run_number,
            Heat.id,
        )
        .all()
    )
    schedule = [
        {
            'event_id': heat.event_id,
            'heat_id': heat.id,
            'identity': heat_submission_identity(heat),
            # Optimistic versions also change for edit locks and score saves.
            # The schedule identity already binds roster, stands and placement;
            # scoring_state_digest separately rejects a changed score payload.
        }
        for heat in heats
    ]
    encoded = json.dumps(
        schedule,
        ensure_ascii=False,
        sort_keys=True,
        separators=(',', ':'),
    )
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest(), heats


def _static_content_sha256(filename: str) -> str:
    static_folder = current_app.static_folder or os.path.join(current_app.root_path, 'static')
    path = os.path.join(static_folder, filename)
    hasher = hashlib.sha256()
    with open(path, 'rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            hasher.update(chunk)
    return hasher.hexdigest()


def _offline_context(tournament_id: int, schedule_fingerprint: str) -> dict[str, Any]:
    return {
        'schema_version': _OFFLINE_PACKAGE_SCHEMA_VERSION,
        'application_build': _offline_build_id(),
        'schedule_fingerprint': schedule_fingerprint,
        'tournament_id': tournament_id,
        'issuer_user_id': current_user.id,
        'issuer_role': current_user.role,
    }


def _offline_final_html_sha256(response: Response) -> str:
    """Hash the bytes produced by the app's deterministic HTML post-processing."""
    body = response.get_data(as_text=True)
    active_lang = text.get_language()
    if active_lang != text.DEFAULT_LANGUAGE and active_lang in text.TRANSLATIONS:
        body = text.translate_html(body, lang=active_lang)
    nonce = getattr(g, 'csp_nonce', None)
    if nonce:
        # Imported lazily to avoid a route-registration cycle during app startup.
        from app import _inject_csp_nonce
        body = _inject_csp_nonce(body, nonce)
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


def _offline_manifest(tournament_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    schedule_fingerprint, heats = _offline_schedule_snapshot(tournament_id)
    context = _offline_context(tournament_id, schedule_fingerprint)
    pages = []
    for heat in heats:
        page_url = url_for(
            'scoring.enter_heat_results',
            tournament_id=tournament_id,
            heat_id=heat.id,
        )
        fetch_url = url_for(
            'scoring.enter_heat_results',
            tournament_id=tournament_id,
            heat_id=heat.id,
            offline_prepare=1,
            prepared_schedule=schedule_fingerprint,
        )
        pages.append({
            'kind': 'page',
            'url': page_url,
            'fetch_url': fetch_url,
        })

    assets = []
    theme_version = str(int(os.path.getmtime(
        os.path.join(current_app.root_path, 'static', 'css', 'theme.css')
    )))
    for filename in _OFFLINE_ASSET_FILENAMES:
        clean_filename, separator, query = filename.partition('?')
        asset_url = url_for('static', filename=clean_filename)
        if separator:
            asset_url = f'{asset_url}?{query}'
        elif clean_filename == 'css/theme.css':
            asset_url = f'{asset_url}?v={theme_version}'
        assets.append({
            'kind': 'asset',
            'url': asset_url,
            'content_sha256': _static_content_sha256(clean_filename),
        })

    manifest: dict[str, Any] = dict(context)
    manifest.update({'pages': pages, 'assets': assets})
    return manifest, context


@scoring_bp.route('/<int:tournament_id>/offline-ops')
def offline_ops(tournament_id: int):
    if not _current_user_can_score_tournament(tournament_id):
        abort(403)
    tournament = db.get_or_404(Tournament, tournament_id)
    events = Event.query.filter_by(tournament_id=tournament.id).order_by(Event.name).all()
    event_directory = {e.id: {'name': e.display_name, 'type': e.event_type} for e in events}
    offline_manifest, offline_context = _offline_manifest(tournament_id)
    return render_template(
        'scoring/offline_ops.html',
        tournament=tournament,
        event_directory=event_directory,
        offline_manifest=offline_manifest,
        offline_context=offline_context,
    )


@scoring_bp.route('/api/replay-token', methods=['GET'])
def issue_replay_token():
    """Issue a fresh HMAC-bound replay token for offline score queueing.

    The token is valid for 7 days and tied to the requesting user. The offline
    queue stashes it in IndexedDB at queue time and submits it via the
    replay_offline_score endpoint when connectivity returns.
    """
    if not current_user.is_authenticated:
        return _json_error('session_required', 'Login required.', 401)
    secret = current_app.config.get('SECRET_KEY', '')
    if not secret:
        return _json_error('server_error', 'Server not configured.', 500)
    ts = int(time.time())
    msg = f'{current_user.id}:{ts}'.encode('utf-8')
    sig = hmac.new(secret.encode('utf-8'), msg, hashlib.sha256).hexdigest()[:32]
    return jsonify({
        'ok': True,
        'replay_token': f'{ts}.{sig}',
        'issuer_user_id': current_user.id,
        'issuer_role': current_user.role,
        'expires_at': (
            datetime.fromtimestamp(ts, tz=timezone.utc).replace(microsecond=0)
            + timedelta(days=7)
        ).isoformat(),
    })


@scoring_bp.route('/api/replay', methods=['POST'])
def replay_offline_score():
    """Accept an offline-queued score submission without CSRF validation."""
    if not current_user.is_authenticated:
        return _json_error('session_required', 'Login required.', 401)

    request_id = str(request.form.get('request_id') or '').strip()
    if not request_id:
        return _json_error(
            'request_id_required',
            'Queued score request ID is required.',
            400,
        )

    issuer_user_id = request.form.get('issuer_user_id', type=int)
    issuer_role = str(request.form.get('issuer_role') or '').strip()
    if issuer_user_id is None or not issuer_role:
        return _json_error(
            'issuer_identity_required',
            'Queued score issuer identity is required for automatic replay.',
            409,
        )
    if issuer_user_id != current_user.id or issuer_role != current_user.role:
        return _json_error(
            'authorization_denied',
            'This queued score belongs to another user or role.',
            403,
        )

    queued_at_raw = str(request.form.get('queued_at') or '').strip()
    if queued_at_raw:
        try:
            queued_at = datetime.fromisoformat(queued_at_raw.replace('Z', '+00:00'))
            if queued_at.tzinfo is None:
                queued_at = queued_at.replace(tzinfo=timezone.utc)
            queued_age = datetime.now(timezone.utc) - queued_at.astimezone(timezone.utc)
        except ValueError:
            return _json_error(
                'queued_at_invalid',
                'Queued score timestamp is invalid.',
                400,
            )
        if queued_age > _OFFLINE_QUEUE_MAX_AGE:
            return _json_error(
                'manual_reconciliation_required',
                'This queued score is older than 30 days and cannot sync automatically.',
                409,
            )
        if queued_age < timedelta(minutes=-5):
            return _json_error(
                'queued_at_invalid',
                'Queued score timestamp is in the future.',
                400,
            )

    replay_token = request.form.get('replay_token', '').strip()
    # SECURITY (CSO #6): replay_token must be a real HMAC bound to (user_id, ts).
    if not replay_token or '.' not in replay_token:
        return _json_error(
            'replay_token_required',
            'Missing or malformed replay token.',
            403,
        )
    try:
        ts_str, sig = replay_token.split('.', 1)
        ts = int(ts_str)
    except (ValueError, TypeError):
        return _json_error('replay_token_invalid', 'Malformed replay token.', 403)
    if time.time() - ts > 7 * 24 * 60 * 60:
        return _json_error('replay_token_expired', 'Replay token expired.', 403)
    secret = current_app.config.get('SECRET_KEY', '')
    expected_msg = f'{current_user.id}:{ts}'.encode('utf-8')
    expected_sig = hmac.new(
        secret.encode('utf-8'), expected_msg, hashlib.sha256,
    ).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected_sig):
        return _json_error('authorization_denied', 'Invalid replay token.', 403)

    tournament_id = request.form.get('tournament_id', type=int)
    heat_id = request.form.get('heat_id', type=int)
    if not tournament_id or not heat_id:
        return _json_error('binding_required', 'Missing tournament or heat ID.', 400)
    if not _current_user_can_score_tournament(tournament_id):
        return _json_error(
            'authorization_denied',
            'Your current account cannot score this tournament.',
            403,
        )

    tournament = db.session.get(Tournament, tournament_id)
    if not tournament:
        return _json_error('tournament_not_found', 'Tournament not found.', 404)

    heat = db.session.get(Heat, heat_id)
    if not heat or not heat.event or heat.event.tournament_id != tournament_id:
        return _json_error('heat_not_found', 'Heat not found.', 404)

    outcome = _scoring_pkg._save_heat_results_submission(
        tournament_id=tournament_id, heat=heat, event=heat.event,
    )
    payload: dict[str, Any] = {
        key: outcome[key]
        for key in ('ok', 'message', 'category', 'receipt', 'receipt_replayed')
        if key in outcome
    }
    if outcome.get('error_code'):
        payload['error'] = {
            'code': outcome['error_code'],
            'message': outcome['message'],
        }
    return jsonify(payload), outcome['status_code']

"""Scoring routes package — heat entry, results, scratch cascade, payouts,
printable sheets, offline score replay, and admin points repair.

The ``scoring_bp`` blueprint is defined here and registered against focused
sub-modules loaded via ``importlib.import_module`` (matching
``routes/scheduling/__init__.py``).

Sub-module layout:
  helpers.py        — shared lookup, auth, JSON error, and STRATHMARK helpers
  offline_replay.py — offline manifest/context, offline_ops, issue_replay_token, replay_offline_score
  heat_entry.py     — heat lock acquisition, enter_heat_results, release_heat_lock, undo_heat_save
  results.py        — next-heat/event navigation, event_results, live_standings, finalize, throwoff, CSV import, birling redirect
  scratch.py        — scratch_preview, scratch_confirm, scratch_undo
  payouts.py        — configure_payouts, tournament_payout_manager, toggle_settlement
  sheets.py         — heat_sheet_pdf, judge_sheet_for_event, judge_sheets_all
  repair.py         — repair_points (admin cache rebuild)
"""
from __future__ import annotations

import importlib as _importlib

from flask import Blueprint, flash, redirect, request
from flask_wtf.csrf import CSRFError

from database import db
from routes.scoring.helpers import (
    _competitor_lookup,
    _current_user_can_score_tournament,
    _current_user_id,
    _event_for_tournament_or_404,
    _existing_results,
    _heat_for_tournament_or_404,
    _is_async,
    _json_error,
    _normalized_heat_competitor_ids,
    _push_strathmark_results,
)
from services.flight_builder import lock_tournament_schedule
from services.scoring_workflow import (
    finalize_event_results,
    revoke_heat_submission_receipts_for_undo,
    save_heat_results_submission,
)

scoring_bp: Blueprint = Blueprint('scoring', __name__)


@scoring_bp.errorhandler(CSRFError)
def _scoring_csrf_error(_error: CSRFError):
    if _is_async():
        return _json_error(
            'csrf_expired',
            'The score form security token expired.',
            400,
        )
    flash('Your session expired for security. Please try that action again.', 'warning')
    from routes.auth import _safe_redirect_target
    target = _safe_redirect_target(request.referrer) or request.path or '/'
    return redirect(target)


# ---------------------------------------------------------------------------
# Import sub-modules so their @scoring_bp.route decorators execute.
# IMPORTANT: these imports must come AFTER scoring_bp and shared symbols are
# defined above so sub-modules can import them without circular-import issues.
# ---------------------------------------------------------------------------
for _submod in (
    'offline_replay',
    'heat_entry',
    'results',
    'scratch',
    'payouts',
    'sheets',
    'repair',
):
    _importlib.import_module(f'{__name__}.{_submod}')

from .heat_entry import (  # noqa: E402, F401
    _acquire_heat_edit_lock,
    _save_heat_results_submission,
    enter_heat_results,
    release_heat_lock,
    undo_heat_save,
)
from .offline_replay import (  # noqa: E402, F401
    _OFFLINE_ASSET_FILENAMES,
    _OFFLINE_PACKAGE_SCHEMA_VERSION,
    _OFFLINE_QUEUE_MAX_AGE,
    _offline_build_id,
    _offline_context,
    _offline_final_html_sha256,
    _offline_manifest,
    _offline_schedule_snapshot,
    _static_content_sha256,
    issue_replay_token,
    offline_ops,
    replay_offline_score,
)
from .payouts import (  # noqa: E402, F401
    _parse_payout_form,
    configure_payouts,
    toggle_settlement,
    tournament_payout_manager,
)
from .repair import repair_points  # noqa: E402, F401
from .results import (  # noqa: E402, F401
    birling_bracket,
    event_results,
    finalize_event,
    finalize_preview,
    import_results,
    live_standings,
    next_incomplete_event,
    next_unscored_heat,
    record_throwoff,
)
from .scratch import (  # noqa: E402, F401
    _competitor_type_of,
    _load_competitor_for_tournament,
    _scratch_preview_wants_json,
    _scratch_return_url,
    scratch_confirm,
    scratch_preview,
    scratch_undo,
)
from .sheets import (  # noqa: E402, F401
    _judge_sheet_response,
    _render_judge_sheet_html,
    _safe_filename_part,
    heat_sheet_pdf,
    judge_sheet_for_event,
    judge_sheets_all,
)

__all__ = [
    'scoring_bp',
    'db',
    'lock_tournament_schedule',
    'finalize_event_results',
    'revoke_heat_submission_receipts_for_undo',
    'save_heat_results_submission',
    '_scoring_csrf_error',
    '_acquire_heat_edit_lock',
    '_save_heat_results_submission',
    '_offline_schedule_snapshot',
    '_push_strathmark_results',
    '_load_competitor_for_tournament',
    '_competitor_lookup',
    '_current_user_can_score_tournament',
    '_current_user_id',
    '_event_for_tournament_or_404',
    '_existing_results',
    '_heat_for_tournament_or_404',
    '_is_async',
    '_json_error',
    '_normalized_heat_competitor_ids',
    'repair_points',
    'replay_offline_score',
]

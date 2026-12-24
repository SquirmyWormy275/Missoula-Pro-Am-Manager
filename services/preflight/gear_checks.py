"""Gear-sharing integrity and gear-vs-partner consistency preflight checks."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from models import Event
from services.gear_sharing import (
    active_loan_keys,
    event_matches_gear_key,
    gear_partner_names,
    is_using_value,
    needs_gear_review,
    normalize_person_name,
    strip_using_prefix,
)
from services.preflight.context import PreflightContext, _name_list


@dataclass
class _GearScanAccumulator:
    unknown_partner_rows: int = 0
    unresolved_event_key_rows: int = 0
    unresolved_details_rows: int = 0
    self_reference_rows: int = 0
    non_enrolled_gear_rows: int = 0
    unresolved_details_names: list[str] = field(default_factory=list)
    unresolved_event_key_names: list[str] = field(default_factory=list)
    unknown_partner_names: list[str] = field(default_factory=list)
    self_reference_names: list[str] = field(default_factory=list)
    non_enrolled_gear_names: list[str] = field(default_factory=list)


def _append_unique(names: list[str], name: str) -> None:
    if name not in names:
        names.append(name)


def _scan_division_gear_rows(
    acc: _GearScanAccumulator,
    rows: list[Any],
    relevant_events: list[Event],
    known_names: Counter[str],
) -> None:
    protected: set[tuple[int, str]] | None = None
    for competitor in rows:
        gear = competitor.get_gear_sharing() if hasattr(competitor, 'get_gear_sharing') else {}
        if not isinstance(gear, dict):
            continue

        details = str(getattr(competitor, 'gear_sharing_details', '') or '').strip()
        if details and not gear and not needs_gear_review(details):
            acc.unresolved_details_rows += 1
            _append_unique(acc.unresolved_details_names, competitor.name)

        entered_vals = {
            str(v or '').strip()
            for v in competitor.get_events_entered()
            if str(v or '').strip()
        }
        self_name = normalize_person_name(competitor.name)
        for key, partner in gear.items():
            if not any(event_matches_gear_key(event, key) for event in relevant_events):
                acc.unresolved_event_key_rows += 1
                _append_unique(acc.unresolved_event_key_names, competitor.name)
                continue

            key_events = [e for e in relevant_events if event_matches_gear_key(e, key)]
            if key_events and entered_vals:
                enrolled_in_key_event = any(
                    str(e.id) in entered_vals or e.name in entered_vals or e.display_name in entered_vals
                    for e in key_events
                )
                if not enrolled_in_key_event and protected is None:
                    protected = active_loan_keys(rows, relevant_events)
                if not enrolled_in_key_event and (competitor.id, key) not in (protected or set()):
                    acc.non_enrolled_gear_rows += 1
                    _append_unique(acc.non_enrolled_gear_names, competitor.name)

            partner_text = str(partner or '').strip()
            partner_names = gear_partner_names(partner_text)
            if not partner_names:
                acc.unknown_partner_rows += 1
                _append_unique(acc.unknown_partner_names, competitor.name)
                continue
            if partner_text.casefold().startswith('group:'):
                if not partner_text[6:].strip():
                    acc.unknown_partner_rows += 1
                    _append_unique(acc.unknown_partner_names, competitor.name)
                continue
            for partner_name in partner_names:
                partner_norm = normalize_person_name(partner_name)
                if partner_norm == self_name:
                    acc.self_reference_rows += 1
                    _append_unique(acc.self_reference_names, competitor.name)
                if not partner_norm or known_names[partner_norm] != 1:
                    acc.unknown_partner_rows += 1
                    _append_unique(acc.unknown_partner_names, competitor.name)


def check_gear_sharing_integrity(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Validate structured gear-sharing maps across college and pro rosters."""
    pro_names = Counter(normalize_person_name(c.name) for c in ctx.active_pros)
    college_names = Counter(normalize_person_name(c.name) for c in ctx.active_college)
    acc = _GearScanAccumulator()
    _scan_division_gear_rows(acc, ctx.active_pros, ctx.pro_events, pro_names)
    _scan_division_gear_rows(acc, ctx.active_college, ctx.college_events, college_names)

    issues: list[dict[str, Any]] = []
    pending_gear = [c for c in ctx.active_pros if needs_gear_review(c.gear_sharing_details)]
    if pending_gear:
        issues.append({
            'severity': 'high',
            'code': 'gear_missing_details',
            'title': 'Confirm missing gear declarations',
            'detail': (
                f'{_name_list([c.name for c in pending_gear])} marked gear sharing '
                'without details. Record the item and users in Gear Sharing Manager '
                'or confirm the athlete has no further loan.'
            ),
            'competitor_ids': [c.id for c in pending_gear],
            'autofix': False,
        })
    if acc.unresolved_details_rows:
        issues.append({
            'severity': 'medium',
            'code': 'gear_details_not_parsed',
            'title': 'Gear-sharing details not structured',
            'detail': (
                f'{acc.unresolved_details_rows} competitor(s) have free-text gear details '
                f'but no structured gear-sharing map: {_name_list(acc.unresolved_details_names)}.'
            ),
            'autofix': True,
        })
    if acc.unresolved_event_key_rows:
        issues.append({
            'severity': 'high',
            'code': 'gear_unmapped_event_keys',
            'title': 'Gear-sharing event keys not mapped',
            'detail': (
                f'{acc.unresolved_event_key_rows} gear-sharing key(s) do not map to '
                f'configured events/categories: {_name_list(acc.unresolved_event_key_names)}.'
            ),
            'autofix': False,
        })
    if acc.unknown_partner_rows:
        issues.append({
            'severity': 'high',
            'code': 'gear_unknown_partner_names',
            'title': 'Gear-sharing partner names unresolved',
            'detail': (
                f'{acc.unknown_partner_rows} gear-sharing entry(s) reference blank, '
                f'unknown or ambiguous partner names: {_name_list(acc.unknown_partner_names)}.'
            ),
            'autofix': False,
        })
    if acc.self_reference_rows:
        issues.append({
            'severity': 'high',
            'code': 'gear_self_reference',
            'title': 'Self-referenced gear-sharing entries',
            'detail': (
                f'{acc.self_reference_rows} gear-sharing entry(s) reference the same '
                f'competitor as partner: {_name_list(acc.self_reference_names)}.'
            ),
            'autofix': False,
        })
    if acc.non_enrolled_gear_rows:
        issues.append({
            'severity': 'medium',
            'code': 'gear_non_enrolled_event',
            'title': 'Gear entries for events competitor is not enrolled in',
            'detail': (
                f'{acc.non_enrolled_gear_rows} gear-sharing key(s) reference events the '
                f'competitor is not enrolled in: {_name_list(acc.non_enrolled_gear_names)}. '
                'Check these entries before using Cleanup Non-Enrolled.'
            ),
            'autofix': False,
        })
    return issues


def check_gear_vs_partner_mismatch(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Flag USING gear entries that disagree with the competitor's event partner (pro only)."""
    partner_mismatch_rows = 0
    partner_mismatch_names: list[str] = []
    for comp in ctx.active_pros:
        gear = comp.get_gear_sharing() if hasattr(comp, 'get_gear_sharing') else {}
        partners = comp.get_partners() if hasattr(comp, 'get_partners') else {}
        if not isinstance(gear, dict) or not isinstance(partners, dict):
            continue
        for key, gear_partner in gear.items():
            gear_text = str(gear_partner or '').strip()
            if not is_using_value(gear_text):
                continue
            gp = normalize_person_name(strip_using_prefix(gear_text))
            pp = normalize_person_name(str(partners.get(key, '') or '').strip())
            if gp and pp and gp != pp:
                partner_mismatch_rows += 1
                _append_unique(partner_mismatch_names, comp.name)
    if not partner_mismatch_rows:
        return []
    return [{
        'severity': 'medium',
        'code': 'gear_partner_mismatch',
        'title': 'Gear-sharing and partner fields disagree',
        'detail': (
            f'{partner_mismatch_rows} entry(s) have different names in gear_sharing vs. '
            f'partners for the same event: {_name_list(partner_mismatch_names)}. '
            'Confirm the team in the partner queue and correct the gear entry.'
        ),
        'autofix': False,
    }]

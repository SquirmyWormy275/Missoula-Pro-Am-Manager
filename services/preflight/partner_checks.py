"""Partnered event completeness, reciprocity, and Partnered Axe state checks."""
from __future__ import annotations

import json
from typing import Any

from models import Event
from services.name_match import find_partner_match, normalize_alphanum
from services.preflight.context import (
    PreflightContext,
    _signed_up_competitors_for_event,
    _signed_up_count_for_event,
)


def _extract_partner_name(comp: Any, event: Event) -> str:
    """Return the competitor's declared partner name for ``event``, or ''."""
    partners = comp.get_partners() if hasattr(comp, 'get_partners') else {}
    if not isinstance(partners, dict):
        return ''
    # Same key-priority as services.heat_generator._get_partner_name_for_event.
    for key in (
        str(event.id),
        event.name,
        event.display_name,
        event.name.lower(),
        event.display_name.lower(),
    ):
        raw = partners.get(key)
        if raw and str(raw).strip():
            return str(raw).strip()
    return ''


def _partition_partnered_events(
    ctx: PreflightContext,
) -> tuple[list[Event], list[Event]]:
    all_partnered = [e for e in ctx.all_events if e.is_partnered]
    ordinary = [event for event in all_partnered if not event.has_prelims]
    partnered_axe = [
        event for event in all_partnered
        if event.has_prelims
        and not event.is_finalized
        and event.status != 'completed'
    ]
    return ordinary, partnered_axe


def check_odd_partner_pools(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Flag ordinary partnered events (college + pro) with an odd entrant count."""
    issues: list[dict[str, Any]] = []
    partnered_events, _ = _partition_partnered_events(ctx)
    for event in partnered_events:
        entered = _signed_up_count_for_event(event)
        if entered <= 1:
            continue
        if entered % 2 != 0:
            issues.append({
                'severity': 'medium',
                'code': 'odd_partner_pool',
                'title': 'Odd partner pool',
                'detail': (
                    f'{event.display_name}: {entered} entrants, '
                    'one competitor will remain unmatched.'
                ),
                'autofix': True,
            })
    return issues


def _validate_partnered_axe_event(event: Event) -> list[dict[str, Any]]:
    pool = _signed_up_competitors_for_event(event)
    if not pool:
        return []
    pool_ids = {comp.id for comp in pool}
    raw_state = event.event_state or event.payouts
    try:
        state = json.loads(raw_state or '{}')
    except (json.JSONDecodeError, TypeError):
        state = None

    raw_pairs = state.get('pairs') if isinstance(state, dict) else None
    stage = state.get('stage') if isinstance(state, dict) else None
    represented_ids: list[int] = []
    pairs: list[dict[str, Any]] = []
    structurally_valid = isinstance(raw_pairs, list) and stage in {
        'prelims', 'finals', 'completed',
    }
    if structurally_valid and isinstance(raw_pairs, list):
        for pair in raw_pairs:
            if not isinstance(pair, dict):
                structurally_valid = False
                break
            member_ids: list[int] = []
            for key in ('competitor1', 'competitor2'):
                member = pair.get(key)
                member_id = member.get('id') if isinstance(member, dict) else None
                if not isinstance(member_id, int) or isinstance(member_id, bool):
                    structurally_valid = False
                    break
                member_ids.append(member_id)
            if not structurally_valid or len(set(member_ids)) != 2:
                structurally_valid = False
                break
            represented_ids.extend(member_ids)
            pairs.append(pair)

    pair_state_valid = (
        structurally_valid
        and len(represented_ids) == len(set(represented_ids))
        and set(represented_ids) == pool_ids
    )
    if not pair_state_valid:
        missing_names = [
            comp.display_name for comp in pool if comp.id not in represented_ids
        ]
        names = ', '.join(missing_names[:5]) or 'review the registered pairs'
        if len(missing_names) > 5:
            names += f' (+{len(missing_names) - 5} more)'
        return [{
            'severity': 'high',
            'code': 'partnered_axe_pair_state_invalid',
            'title': 'Partnered Axe pair registration is incomplete',
            'detail': (
                f'{event.display_name} pair registration does not represent '
                'every entered competitor exactly once. Complete pair '
                f'registration before building the show: {names}.'
            ),
            'autofix': False,
            'event_ids': [event.id],
        }]

    unscored_pairs = [pair for pair in pairs if pair.get('prelim_score') is None]
    if unscored_pairs:
        return [{
            'severity': 'high',
            'code': 'partnered_axe_prelims_incomplete',
            'title': 'Partnered Axe prelims are incomplete',
            'detail': (
                f'{event.display_name} has {len(unscored_pairs)} registered '
                'pair(s) without a preliminary score. Record every prelim '
                'before building the finals card.'
            ),
            'autofix': False,
            'event_ids': [event.id],
        }]
    if stage == 'prelims':
        return [{
            'severity': 'high',
            'code': 'partnered_axe_finals_not_advanced',
            'title': 'Partnered Axe finalists are not confirmed',
            'detail': (
                f'{event.display_name} prelims are scored, but the top four '
                'have not been advanced to finals. Confirm the finalists '
                'before building the show.'
            ),
            'autofix': False,
            'event_ids': [event.id],
        }]
    return []


def check_partnered_axe_state(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Validate authoritative pair registration and prelim progression in Event.event_state."""
    _, partnered_axe_events = _partition_partnered_events(ctx)
    issues: list[dict[str, Any]] = []
    for event in partnered_axe_events:
        issues.extend(_validate_partnered_axe_event(event))
    return issues


def _inspect_event_partner_declarations(
    event: Event,
    missing_partner: list[dict[str, Any]],
    unresolved_pairs: list[dict[str, Any]],
    self_ref_partner: list[dict[str, Any]],
    non_reciprocal: list[dict[str, Any]],
    invalid_partner_gender: list[dict[str, Any]],
) -> None:
    pool = _signed_up_competitors_for_event(event)
    for comp in pool:
        partner_name = _extract_partner_name(comp, event)
        if not partner_name:
            missing_partner.append({
                'competitor_id': comp.id,
                'competitor_name': comp.display_name,
                'event_id': event.id,
                'event_name': event.display_name,
            })
            continue
        if normalize_alphanum(partner_name) == normalize_alphanum(comp.name):
            self_ref_partner.append({
                'competitor_id': comp.id,
                'competitor_name': comp.display_name,
                'event_id': event.id,
                'event_name': event.display_name,
                'partner_name': partner_name,
            })
            continue
        matched: Any = find_partner_match(
            partner_name,
            pool,
            name_getter=lambda c: c.name,
            exclude_key=comp.id,
        )
        if matched is None:
            unresolved_pairs.append({
                'competitor_id': comp.id,
                'competitor_name': comp.display_name,
                'event_id': event.id,
                'event_name': event.display_name,
                'partner_name': partner_name,
            })
            continue

        gender_requirement = getattr(event, 'partner_gender_requirement', None)
        gender_valid = (
            gender_requirement not in {'mixed', 'same'}
            or (gender_requirement == 'mixed' and comp.gender != matched.gender)
            or (gender_requirement == 'same' and comp.gender == matched.gender)
        )
        if not gender_valid:
            invalid_partner_gender.append({
                'competitor_id': comp.id,
                'competitor_name': comp.display_name,
                'competitor_gender': comp.gender,
                'event_id': event.id,
                'event_name': event.display_name,
                'partner_id': matched.id,
                'partner_name': matched.display_name,
                'partner_gender': matched.gender,
                'requirement': gender_requirement,
            })

        their_partner_name = _extract_partner_name(matched, event)
        if not their_partner_name:
            non_reciprocal.append({
                'competitor_id': comp.id,
                'competitor_name': comp.display_name,
                'event_id': event.id,
                'event_name': event.display_name,
                'partner_name': partner_name,
                'partner_id': matched.id,
                'matched_partner_name': matched.display_name,
                'partner_says': '',
            })
            continue
        their_match: Any = find_partner_match(
            their_partner_name,
            pool,
            name_getter=lambda c: c.name,
            exclude_key=matched.id,
        )
        if their_match is None or their_match.id != comp.id:
            non_reciprocal.append({
                'competitor_id': comp.id,
                'competitor_name': comp.display_name,
                'event_id': event.id,
                'event_name': event.display_name,
                'partner_name': partner_name,
                'partner_id': matched.id,
                'matched_partner_name': matched.display_name,
                'partner_says': their_partner_name,
            })


def check_partner_declarations(ctx: PreflightContext) -> list[dict[str, Any]]:
    """Check partner presence, resolution, self-reference, reciprocity, and gender."""
    partnered_events, _ = _partition_partnered_events(ctx)
    missing_partner: list[dict[str, Any]] = []
    unresolved_pairs: list[dict[str, Any]] = []
    self_ref_partner: list[dict[str, Any]] = []
    non_reciprocal: list[dict[str, Any]] = []
    invalid_partner_gender: list[dict[str, Any]] = []

    for event in partnered_events:
        _inspect_event_partner_declarations(
            event,
            missing_partner,
            unresolved_pairs,
            self_ref_partner,
            non_reciprocal,
            invalid_partner_gender,
        )

    issues: list[dict[str, Any]] = []
    if missing_partner:
        names = ', '.join(
            f"{row['competitor_name']} ({row['event_name']})"
            for row in missing_partner[:5]
        )
        suffix = f' (+{len(missing_partner) - 5} more)' if len(missing_partner) > 5 else ''
        issues.append({
            'severity': 'high',
            'code': 'missing_partner_name',
            'title': 'Partner declaration is blank',
            'detail': (
                f'{len(missing_partner)} partnered-event entrant(s) have no '
                f'partner declaration. Add reciprocal partners in registration '
                f'before generating heats: {names}{suffix}.'
            ),
            'autofix': False,
            'event_ids': sorted({row['event_id'] for row in missing_partner}),
            'missing': missing_partner,
        })
    if unresolved_pairs:
        names = ', '.join(
            f"{p['competitor_name']} → \"{p['partner_name']}\" ({p['event_name']})"
            for p in unresolved_pairs[:5]
        )
        suffix = f' (+{len(unresolved_pairs) - 5} more)' if len(unresolved_pairs) > 5 else ''
        issues.append({
            'severity': 'high',
            'code': 'unresolved_partner_name',
            'title': 'Partner name does not match any entered competitor',
            'detail': (
                f'{len(unresolved_pairs)} partnered-event entrant(s) listed a '
                f'partner that does not match anyone entered in the same event '
                f'(checked exact, first-name, and Levenshtein ≤ 2 fuzzy). '
                f'These competitors will be HELD BACK from heat generation '
                f'until resolved. {names}{suffix}.'
            ),
            'autofix': False,
            'unresolved': unresolved_pairs,
        })
    if self_ref_partner:
        names = ', '.join(
            f"{p['competitor_name']} ({p['event_name']})" for p in self_ref_partner[:5]
        )
        suffix = f' (+{len(self_ref_partner) - 5} more)' if len(self_ref_partner) > 5 else ''
        issues.append({
            'severity': 'high',
            'code': 'self_reference_partner',
            'title': 'Competitor listed themselves as partner',
            'detail': (
                f'{len(self_ref_partner)} entrant(s) listed their own name as '
                f'their partner. Held back from heats. {names}{suffix}.'
            ),
            'autofix': False,
            'self_references': self_ref_partner,
        })
    if non_reciprocal:
        names = ', '.join(
            f"{p['competitor_name']} → {p['matched_partner_name']} but "
            f"{p['matched_partner_name']} → {p['partner_says'] or '(none)'} "
            f"({p['event_name']})"
            for p in non_reciprocal[:5]
        )
        suffix = f' (+{len(non_reciprocal) - 5} more)' if len(non_reciprocal) > 5 else ''
        issues.append({
            'severity': 'high',
            'code': 'non_reciprocal_partnership',
            'title': 'Partnership is not reciprocal',
            'detail': (
                f'{len(non_reciprocal)} partnership(s) are non-reciprocal — '
                f'A says B is their partner, but B says someone else (or no one). '
                f'{names}{suffix}.'
            ),
            'autofix': False,
            'non_reciprocal': non_reciprocal,
        })
    if invalid_partner_gender:
        names = ', '.join(
            f"{pair['competitor_name']} ({pair['competitor_gender']}) and "
            f"{pair['partner_name']} ({pair['partner_gender']}) "
            f"({pair['event_name']})"
            for pair in invalid_partner_gender[:5]
        )
        suffix = (
            f" (+{len(invalid_partner_gender) - 5} more)"
            if len(invalid_partner_gender) > 5 else ''
        )
        issues.append({
            'severity': 'high',
            'code': 'invalid_partner_gender',
            'title': 'Partner genders violate event rule',
            'detail': (
                f"{len(invalid_partner_gender)} partnership declaration(s) "
                f"violate their event's mixed- or same-gender rule. These "
                f"competitors are held back from heat generation. {names}{suffix}."
            ),
            'autofix': False,
            'invalid_pairs': invalid_partner_gender,
        })
    return issues

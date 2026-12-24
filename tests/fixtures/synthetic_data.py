"""
Re-export synthetic tournament data from ``services.synthetic_data``.

Kept here so existing test imports (``from tests.fixtures.synthetic_data import ...``)
continue to work while production demo routes import ``services.synthetic_data``
directly without mutating ``sys.path``.
"""
from services.synthetic_data import (
    BIRLING_MEN_BRACKET,
    BIRLING_WOMEN_BRACKET,
    COLLEGE_GEAR_NOTES,
    COLLEGE_SCORES,
    COLLEGE_TEAMS,
    EXPECTED_TEAM_TOTALS,
    PRO_COMPETITORS,
    PRO_GEAR_SHARING_TEXTS,
    PRO_SCORES,
)

__all__ = [
    'BIRLING_MEN_BRACKET',
    'BIRLING_WOMEN_BRACKET',
    'COLLEGE_GEAR_NOTES',
    'COLLEGE_SCORES',
    'COLLEGE_TEAMS',
    'EXPECTED_TEAM_TOTALS',
    'PRO_COMPETITORS',
    'PRO_GEAR_SHARING_TEXTS',
    'PRO_SCORES',
]

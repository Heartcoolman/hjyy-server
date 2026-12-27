"""SERVER_DRAFT_POLICY: tunable private-server rules, never archive data.

Only rules the TW 63.1.1.79 archive does not contain live here. They are read
from config/draft_rewards.json, kept apart from every locked table.

- elemental_damage: server-only draft weights for formula_player, only when
  school_c_pro_atk is absent and the server is running with drafts enabled.
- growth_panel_aggregation: server-only draft routing of archived stats
  missing their own formula_player inputs. Disabled in pure mode.
- monster_kill: an ordinary open-world monster whose monsters row has no
  related_drop_num gives level * exp_per_level and level * gold_per_level,
  at most daily_limit kills per character and game day. enabled false: nothing.
- signin.retroactive_reset: 'month' clears retroactive_count on a new calendar
  month; 'never' keeps it.
- lunjian.disconnect: 'void' records no result; 'forfeit' makes the absent side
  lose and the other win with the archived score formula.
- guild_sit.cultivation_per_tick: cultivation per 打坐 reward tick (formula not
  archived).
- reward_curves: opt-in per-realm coefficients for named gameplay rewards
  only. See draft_rewards.py for the allowlist and daily experience cap.
"""
from functools import lru_cache
import json
from types import MappingProxyType

from hjyy.config import ROOT
from .tables import TableError, unique

PATH = ROOT / 'config/draft_rewards.json'
_SECTIONS = {
    'growth_panel_aggregation': {'policy': ('SERVER_DRAFT_POLICY',), 'note': str, 'enabled': bool},
    'reward_curves': {
        'policy': ('SERVER_DRAFT_POLICY',), 'enabled': bool,
        'exp_14120_per_level': int, 'silver_14120_per_level': int, 'yueli_14120_per_level': int,
        'token_58003_per_level': int, 'exp_47201_per_level': int, 'exp_47201_to_47225_step': int,
    },
    'elemental_damage': {'policy': ('SERVER_DRAFT_POLICY',), 'note': str, 'enabled': bool,
                         'primary_coefficient': float, 'secondary_coefficient': float},
    'monster_kill': {'enabled': bool, 'exp_per_level': int, 'gold_per_level': int, 'daily_limit': int},
    'signin': {'retroactive_reset': ('month', 'never')},
    'lunjian': {'disconnect': ('void', 'forfeit')},
    'guild_sit': {'cultivation_per_tick': int},
}


def parse(document):
    """Validated read-only sections, or TableError."""
    if type(document) is not dict or document.get('policy') != 'SERVER_DRAFT_POLICY':
        raise TableError('draft_rewards', reason='not_a_draft_policy')
    if set(document) != {'policy', 'note', *_SECTIONS}:
        raise TableError('draft_rewards', reason='unknown_section')
    result = {}
    for name, fields in _SECTIONS.items():
        section = document[name]
        if type(section) is not dict or set(section) != set(fields):
            raise TableError('draft_rewards', field=name, reason='unknown_field')
        for key, kind in fields.items():
            value = section[key]
            if kind is float:
                # The closed interval also rejects NaN and both infinities.
                valid = type(value) in (int, float) and 0 <= value <= 10
            elif type(kind) is tuple:
                valid = value in kind
            else:
                valid = type(value) is kind and (kind is not int or 0 <= value <= 1_000_000)
            if not valid:
                raise TableError('draft_rewards', field=f'{name}.{key}', reason='invalid_value')
        result[name] = MappingProxyType(dict(section))
    return MappingProxyType(result)


@lru_cache(maxsize=1)
def load():
    return parse(json.loads(PATH.read_bytes(), object_pairs_hook=unique))

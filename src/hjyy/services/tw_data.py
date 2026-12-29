"""Runtime lookup for the validated 63.1.1.79 export. Documentation samples are not loaded."""
from bisect import bisect_left, bisect_right
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property

from . import tw_export
from .preview import parse_models
from .table_index import valid_key
from .tables import BUILD, TableError, positive


def generation_index(tw, namespace, key, build):
    """Memoize pure indices without pinning old catalogs across reloads."""
    memo = getattr(tw, '_derived', {}).setdefault(namespace, {})
    if key not in memo:
        memo[key] = build()
    return memo[key]


@dataclass(frozen=True, slots=True)
class ChatPrice:
    minimum: int
    levels: tuple[int, ...]
    costs: tuple[int, ...]
    seconds: tuple[int, ...]

    def band(self, level):
        # TW Android showed the lower tariff starting at 11, then the shorter
        # cooldown at 21. Only levels 3, 10, 11, 20 and 21 were sampled.
        return min(bisect_left(self.levels, level), len(self.costs) - 1)

    def price(self, level):
        return self.costs[self.band(level)]

    def cooldown(self, level):
        return self.seconds[self.band(level)]


@dataclass(frozen=True)
class TwData:
    rows: Mapping

    @cached_property
    def _derived(self):
        """Pure derived indices live exactly as long as this table generation."""
        return {}

    @classmethod
    def load(cls, *, root=None):
        if root is not None and root != tw_export.EXPORT:
            return cls(tw_export.ExportRows(root))
        tw_export.require_runtime_data()
        return cls(tw_export.ExportRows(tw_export.EXPORT, extra=tw_export.SUPPLEMENTS, m2=True))

    def get(self, table, key):
        if type(table) is not str or not tw_export.TABLE_NAME.fullmatch(table) or not valid_key(key):
            raise TableError('export', reason='invalid_lookup')
        if table not in self.rows or key not in self.rows[table]:
            raise TableError(table, key if type(key) is int else None)
        return self.rows[table][key]

    def source(self, table, key):
        self.get(table, key)
        return self.rows.source(table)

    def describe(self, table, key):
        """Report scalar numbers and column names without dumping strings or binary blobs."""
        row = self.get(table, key)
        columns = row if isinstance(row, Mapping) else {}
        numeric = {k: v for k, v in columns.items() if type(k) is str and (
            type(v) in (int, float) or type(v) is tuple and len(v) <= 16
            and all(type(n) in (int, float) for n in v))}
        return dict(table=table, key=key, source=self.source(table, key),
                    columns=sorted(k for k in columns if type(k) is str), numbers=numeric)

    def schools(self):
        entries = []
        for school, row in self.rows.get('school_show', {}).items():
            if not isinstance(row, Mapping) or any(type(row.get(k)) is not tuple
                                                  for k in ('bodytype', 'model_id_login')):
                raise TableError('school_show', school, reason='invalid_models')
            entries.append(dict(school=school, bodytype=row['bodytype'],
                                model_id_login=row['model_id_login']))
        try:
            return parse_models(dict(build=BUILD, schools=entries))
        except ValueError as exc:
            raise TableError('school_show', reason='invalid_models') from exc

    def chat_limits(self):
        table = 'chat_config_table'
        row = self.get(table, 1)
        if not isinstance(row, Mapping) or row.get('id') != 1:
            raise TableError(table, 1, reason='bad_row')
        lengths = (row.get('chat_word_limit_no'), row.get('friend_chat_word_limit'))
        if not all(map(positive, lengths)):
            raise TableError(table, 1, reason='invalid_limits')
        return lengths

    def space_cooldown(self, level):
        row = self.get('chat_channel_params', 4)
        levels, seconds = row.get('lv_fenduan'), row.get('cd_fenduan')
        if (not all(type(seq) is tuple and seq and all(map(positive, seq))
                    for seq in (levels, seconds)) or len(levels) != len(seconds)
                or tuple(sorted(set(levels))) != levels):
            raise TableError('chat_channel_params', 4, reason='invalid_bands')
        # ChatManager.__get_channel_cd:202 advances only when level > upper.
        pos = bisect_left(levels, level)
        return seconds[pos] if pos < len(seconds) else 0

    def chat_price(self):
        channel = 3
        row = self.get('chat_channel_params', channel)
        if not isinstance(row, Mapping):
            raise TableError('chat_channel_params', channel, reason='bad_row')
        levels, amounts, seconds = (row.get(key) for key in (
            'lv_fenduan', 'tongbi_fenduan', 'cd_fenduan'))
        if (not all(type(seq) is tuple and seq and all(map(positive, seq))
                    for seq in (levels, amounts, seconds))
                or len(levels) != len(amounts) or len(amounts) != len(seconds)
                or tuple(sorted(set(levels))) != levels):
            raise TableError('chat_channel_params', channel, reason='invalid_bands')
        if not positive(row.get('lv_limit')) or row['lv_limit'] > 255:
            raise TableError('chat_channel_params', channel, 'lv_limit', 'invalid_minimum')
        return ChatPrice(row['lv_limit'], levels, amounts, seconds)

    def level_start(self, level):
        """Cumulative XP at the start of a normal level, before reincarnation."""
        table = 'player_exp_level'
        if not positive(level):
            raise TableError(table, reason='invalid_level')
        row = self.get(table, level)
        total, required = row.get('total_need_exp'), row.get('need_exp')
        if (row.get('level') != level or not positive(total) or not positive(required)
                or total < required):
            raise TableError(table, level, reason='invalid_experience')
        previous = self.get(table, level - 1).get('total_need_exp') if level > 1 else 0
        if type(previous) is not int or previous != total - required:
            raise TableError(table, level, reason='inconsistent_experience')
        return previous

    @cached_property
    def _exp_starts(self):
        # common/exp_level_manager.py:37,50,79,90. Level N starts at the
        # preceding row's total_need_exp. The last total is an exclusive cap.
        rows = self.rows['player_exp_level']
        if not rows or set(rows) != set(range(1, len(rows) + 1)):
            raise TableError('player_exp_level', reason='noncontiguous_levels')
        return tuple(self.level_start(n) for n in range(1, len(rows) + 1))

    def level_for_exp(self, exp):
        starts = self._exp_starts
        if (type(exp) is not int or exp < 0
                or exp >= self.get('player_exp_level', len(starts))['total_need_exp']):
            raise TableError('player_exp_level', reason='experience_out_of_range')
        return bisect_right(starts, exp)

    def grant_exp(self, base, amount):
        """Apply a verified positive award inside the caller's character transaction."""
        if (not positive(amount) or self.level_for_exp(base.get('exp')) != base.get('level')):
            raise TableError('player_exp_level', reason='invalid_experience')
        total = base['exp'] + amount
        base.update(level=self.level_for_exp(total), exp=total)

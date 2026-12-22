"""Runtime lookup for the validated 63.1.1.79 export. Documentation samples are not loaded."""
from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass

from .preview import parse_models
from .table_index import valid_key
from .tables import BUILD, TableError, positive
from .tw_export import EXPORT, SUPPLEMENTS, TABLE_NAME, ExportRows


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


@dataclass(frozen=True, slots=True)
class TwData:
    rows: Mapping

    @classmethod
    def load(cls, *, root=EXPORT):
        extra = tuple(p for p in SUPPLEMENTS if p.exists()) if root == EXPORT else None
        return cls(ExportRows(root, extra=extra))

    def get(self, table, key):
        if type(table) is not str or not TABLE_NAME.fullmatch(table) or not valid_key(key):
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

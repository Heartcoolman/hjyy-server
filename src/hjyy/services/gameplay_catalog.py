"""Read-only links in the supplied TW tables. See docs/tw_gameplay_catalog.md."""
from collections import defaultdict
from collections.abc import Mapping
from functools import cached_property

from .tables import TableError


EFFECTS = ('with_buff', 'skill_begin_buff', 'add_buff', 'remove_buff_skill_begin',
           'skill_buff_connect', 'forbid_self_buff_list', 'forbid_buff_list', 'forbid_buff_no')
SKILL = ('id', 'school', 'level', 'cd', 'common_cd')
GOODS = ('goods_no', 'npcshop_np', 'prop_equip_no', 'currency_type', 'price', 'currency_type2',
         'price2', 'need_token_type_num', 'level_limit', 'school_limit', 'limit_time',
         'limit_max', 'skip')
ITEMS = (('equips', 'id'), ('stuff_items', 'no'), ('task_stuffs', 'no'))


def _select(row, fields):
    """Only the scalar and flat array columns named in the contract."""
    if row is None:
        return None
    return {k: list(row[k]) if type(row[k]) is tuple else row[k] for k in fields if k in row}


def _number(table, value, minimum=1):
    if type(value) is not int or value < minimum:
        raise TableError(table, reason='invalid_lookup')


def _result(key, gaps, **fields):
    return dict(status='server-only draft', key=key, gaps=sorted(gaps), **fields)


class GameplayCatalog:
    def __init__(self, tw):
        self.tw = tw

    def _row(self, table, key, identity, *, required=False):
        rows = self.tw.rows.get(table, {})
        if key not in rows:
            if required:
                raise TableError(table, key)
            return None
        row = rows[key]
        if not isinstance(row, Mapping) or row.get(identity) != key:
            raise TableError(table, key, identity, 'key_mismatch')
        return row

    def _base(self, skill_no, gaps):
        row = self._row('avatar_skill_base', skill_no, 'id')
        if row is None:
            gaps.add('missing_avatar_skill_base')
        return _select(row, SKILL)

    def _skill_row(self, table, number, level, *, required=False):
        key = f'{number}_{level}'
        row = self._row(table, key, 'sid', required=required)
        if row is not None and row.get('id') != number:
            raise TableError(table, key, 'id', 'key_mismatch')
        if row is not None and 'level' in row and row['level'] != level:
            raise TableError(table, key, 'level', 'key_mismatch')
        return row

    def panel(self, school, slot):
        _number('skill_panel', school)
        _number('skill_panel', slot, 0)
        row = self._row('skill_panel', (school, slot), 'id', required=True)
        if row.get('school_id') != school:
            raise TableError('skill_panel', (school, slot), 'school_id', 'key_mismatch')
        number = row.get('default_skill')
        _number('skill_panel', number)
        gaps = set()
        base = self._base(number, gaps)
        # The panel's level is not a skill level. The supplied panel links to an ID.
        detail = self._skill_row('skill', number, 1)
        if detail is None:
            gaps.add('missing_skill')
        return _result([school, slot], gaps, avatar_skill_base=base,
                       skill_sid=detail['sid'] if detail is not None else None,
                       **_select(row, ('school_id', 'level', 'change', 'default_skill')))

    @cached_property
    def _buffs_by_number(self):
        groups = defaultdict(list)
        for sid, row in self.tw.rows.get('buffs', {}).items():
            if not isinstance(row, Mapping) or type(sid) is not str:
                raise TableError('buffs', reason='invalid_row')
            number = row.get('No')
            _number('buffs', number)
            prefix, _, suffix = sid.partition('_')
            if (row.get('sid') != sid or str(number) != prefix or not suffix.isdecimal()
                    or 'level' in row and str(row['level']) != suffix):
                raise TableError('buffs', sid, 'sid', 'key_mismatch')
            groups[number].append(row)
        return dict(groups)

    def _effects(self, skill, gaps):
        links = []
        for field in EFFECTS:
            if field not in skill:
                continue
            numbers = (skill[field],) if field == 'forbid_buff_no' else skill[field]
            for number in numbers:
                candidates = self._buffs_by_number.get(number, ())
                row = None
                if not candidates:
                    gaps.add('missing_buff')
                elif len(candidates) > 1:
                    gaps.add('multiple_buff_levels')
                else:
                    row = _select(candidates[0], ('sid', 'No', 'level', 'state_type', 'type',
                                                  'rm_cond', 'zq_rate_up'))
                links.append(dict(field=field, No=number, candidate_count=len(candidates), row=row))
        return links

    def skill(self, skill_no, level):
        _number('skill', skill_no)
        _number('skill', level)
        row = self._skill_row('skill', skill_no, level, required=True)
        other = self._skill_row('skill_all', skill_no, level)
        config = self._row('operation_config', 1, 'ID')
        gaps = set()
        base = self._base(skill_no, gaps)
        if 'level' not in row:
            gaps.add('missing_skill_level')
        if base and 'common_cd' in base and 'common_cd' in row:
            if row['common_cd'] != base['common_cd']:
                gaps.add('common_cd_differs')
        if other is None:
            gaps.add('missing_skill_all')
        elif row != other:
            gaps.add('skill_tables_differ')
        if config is None or 'skill_common_cd_time' not in config:
            gaps.add('missing_operation_config')
        combo = None
        if 'combo' in row:
            following = self._skill_row('skill', row['combo'], level)
            if following is None:
                gaps.add('missing_combo')
            else:
                combo = following['sid']
        effects = self._effects(row, gaps)
        unresolved = sorted(k for k in row if 'buff' in k.lower() and k not in EFFECTS)
        if unresolved:
            gaps.add('uninterpreted_effect_fields')
        return _result(row['sid'], gaps, skill=_select(row, ('sid', *SKILL, 'start', 'combo')),
                       skill_all=_select(other, ('sid', *SKILL)), avatar_skill_base=base,
                       operation_config=_select(config, ('ID', 'skill_common_cd_time')),
                       combo_sid=combo, effects=effects, unresolved_effect_fields=unresolved)

    def _token(self, row, field, gaps):
        if field not in row:
            return None
        token = self._row('wealth_token_definition', row[field], 'token_id')
        if token is None:
            gaps.add('missing_token' if field == 'currency_type' else 'missing_token2')
        return _select(token, ('token_id', 'token_name'))

    def goods(self, shop_item_key):
        _number('npcshop_items', shop_item_key)
        row = self._row('npcshop_items', shop_item_key, 'goods_no', required=True)
        gaps = set()
        if 'currency_type' not in row:
            gaps.add('missing_primary_currency')
        if 'price' not in row:
            gaps.add('missing_primary_price')
        token = self._token(row, 'currency_type', gaps)
        token2 = self._token(row, 'currency_type2', gaps)
        item = None
        for table, identity in ITEMS:
            template = self._row(table, row['prop_equip_no'], identity)
            if template is not None:
                fields = (identity, 'type', 'subtype', 'level_require', 'wraplimit', 'bind_type')
                item = dict(table=table, **_select(template, fields))
                break
        if item is None:
            gaps.add('missing_item')
        return _result(shop_item_key, gaps, goods=_select(row, GOODS), token=token, token2=token2,
                       item=item)

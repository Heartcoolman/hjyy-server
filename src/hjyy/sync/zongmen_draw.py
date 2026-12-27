"""TW 63.1.1.79 sect recruitment and collection roots. server-only draft.

Client evidence, hexm/common/property_define/avatar:
- zongmen_draw_card.py: property `zongmen_draw_card` (OWN_CLIENT|PERSISTENT) with free_draw_ts
  {free_group or stuff_no: ts}, is_first_draw (default 1), season_to_part_id_to_card and
  season_to_part_id_to_card_for_limit {saiji: {part: {flag_id: Flag}}}, season_to_not_get_count,
  accumulative_draw_count, accumulative_reward {limit: truthy}, season_phase_num and
  limit_kachi_id_to_data {pool: {not_get_count, draw_count}}. Flag holds position [x, y], card_id,
  finish_ts, level, stuff_no and kachi_id.
- zongmen_card.py: `zongmen_cards` {card_no: {No, namesake, level, star_info}}. star_info keeps the
  'star' / 'star_high' counts next to int passive ids.
- zongmen_skill.py: `zongmen_skills` {skill_no: {No, level}}.
- `zongmen_stuffs_data` is the bag tab of stuff_items subtype 171 (services/stacks tab 3171).

`limit_reward_got` is a server receipt, not a client field.
"""
from dataclasses import replace
import re

from .avatar import ITEM, KEEP, PRIVATE, SERVER
from .schema import Rule

DRAW = 'zongmen_draw_card'
CARDS = 'zongmen_cards'
SKILLS = 'zongmen_skills'
BAG = 'zongmen_stuffs_data'

_OWNER = PRIVATE | KEEP
_STORE = SERVER | KEEP
_INSTANCE = re.compile(r'[0-9a-f]{24}')


def _int(flags=_OWNER):
    return Rule(int, flags)


def _map(item, flags=_OWNER):
    return Rule(dict, flags, keys=(int,), item=item)


def _record(*names, **children):
    return Rule(dict, _OWNER, children={**{name: _int() for name in names}, **children})


FLAG = _record('card_id', 'finish_ts', 'level', 'stuff_no', 'kachi_id',
               position=Rule(list, _OWNER, item=Rule(float, _OWNER)))
_BOARD = _map(_map(_map(FLAG)))  # saiji -> part -> flag_id

DRAW_CARD = _record(
    'is_first_draw', 'accumulative_draw_count', 'season_phase_num',
    free_draw_ts=_map(_int()),
    season_to_part_id_to_card=_BOARD,
    season_to_part_id_to_card_for_limit=_BOARD,
    season_to_not_get_count=_map(_int()),
    accumulative_reward=_map(_int()),
    limit_kachi_id_to_data=_map(_record('not_get_count', 'draw_count')),
    limit_reward_got=_map(_int(_STORE), _STORE))

CARD = _record('No', 'namesake', 'level',
               star_info=Rule(dict, _OWNER, children={'star': _int(), 'star_high': _int()},
                              keys=(int,), item=_int()))

ROOTS = {
    DRAW: DRAW_CARD,
    CARDS: _map(CARD),
    SKILLS: _map(_record('No', 'level')),
    BAG: Rule(dict, _OWNER, keys=(int, str, bytes), string_key=_INSTANCE,
              children={'capacity': _int()}, item=replace(ITEM, children={**ITEM.children, 'bind': _int()})),
}


def initialize(data, tw):
    """Fill absent recruitment fields; preserve legacy cards, disciples and receipts."""
    from .zongmen import OBJ, ROOT, disciple_levels
    from hjyy.services.zongmen_draw import relocate

    data.setdefault(CARDS, {})
    data.setdefault(SKILLS, {})
    draw = data.setdefault(DRAW, {})
    for name in ('free_draw_ts', 'season_to_part_id_to_card',
                 'season_to_part_id_to_card_for_limit', 'season_to_not_get_count',
                 'accumulative_reward', 'limit_kachi_id_to_data', 'limit_reward_got'):
        draw.setdefault(name, {})
    for name, value in (('is_first_draw', 1), ('accumulative_draw_count', 0),
                        ('season_phase_num', 1)):
        draw.setdefault(name, value)
    obj = data.get(OBJ, {})
    if obj:
        # Legacy saves may already meet an offered condition before the next draw.
        from hjyy.services import zongmen_tasks
        obj.setdefault('recruit_count', draw['accumulative_draw_count'])
        zongmen_tasks.mark(data, tw)
    for record in obj.get('disciples', {}).values():
        for name, value in (('exp', 0), ('star', 0), ('potential', {}), ('skills', {})):
            record.setdefault(name, value)
    data.setdefault(ROOT, {})['zongmen_disciple'] = disciple_levels(obj)
    data.setdefault(BAG, {}).setdefault('capacity', tw.rows['stuff_config'][32]['initial_num'])
    relocate(data, tw, True)

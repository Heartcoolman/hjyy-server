"""TW 63.1.1.79 avatar root `zongmen` and the server's sect document. server-only draft.

Direct evidence, hexm/common/property_define/avatar/zongmen.py ZongMenProperty (root flag 10,
OWN_CLIENT|PERSISTENT): has_zongmen, zongmen_create_ts, zongmen_finish_task,
zongmen_finish_daily_task, zongmen_finish_weekly_task and zongmen_task_finish_phase are flag 10.
zongmen_building (build_no -> level) and zongmen_disciple (card_no -> {level}) are flag 2
(OWN_CLIENT only), so they are rebuilt from the sect document after every load. The zongmen_season_*
fields have no server rule here and stay unset. Task instances carry kaizong_finish_game_play, a
CustomListType with flag 10 on the task property (zongmen_task_handler check_is_finished).

`zongmen_obj` is not a client property. It is the authoritative copy of the object the client
rebuilds from {'__cc_zid__', '__cc_zongmen__'} in the create, rename and building callbacks.
"""
from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

ROOT = 'zongmen'
OBJ = 'zongmen_obj'
TASK_FIELD = 'kaizong_finish_game_play'

_OWNER = PRIVATE | KEEP
_STORE = SERVER | KEEP
_LISTS = ('zongmen_finish_task', 'zongmen_finish_daily_task', 'zongmen_finish_weekly_task',
          'zongmen_task_finish_phase')


def _ints(flags):
    return Rule(list, flags, item=Rule(int, flags))


def _record(flags, *names):
    return Rule(dict, flags, children={name: Rule(int, flags) for name in names})


def _map(flags, item):
    return Rule(dict, flags, keys=(int,), item=item)


_BUILDING = Rule(dict, _STORE, children={
    **_record(_STORE, 'level', 'up_ing', 'start_up_time').children,
    # zongmen_building_consts:96 reads s_t (deployment), not the settlement cursor.
    'worker': _map(_STORE, Rule(dict, _STORE, children={
        **_record(_STORE, 'job', 's_t', 'strength', 'unwork', 'settled_ts').children,
        'output_units': _map(_STORE, Rule(int, _STORE)),
    })),
})

ZONGMEN = Rule(dict, _OWNER, children={
    'has_zongmen': Rule(int, _OWNER),
    'zongmen_create_ts': Rule(int, _OWNER),
    **{name: _ints(_OWNER) for name in _LISTS},
    'zongmen_building': _map(PRIVATE, Rule(int, PRIVATE)),
    'zongmen_disciple': _map(PRIVATE, _record(PRIVATE, 'level')),
})

ZONGMEN_OBJ = Rule(dict, _STORE, children={
    **{name: Rule(str, _STORE) for name in ('zid', 'space_id', 'name', 'owner_name')},
    **{name: Rule(int, _STORE)
       for name in ('space_idx', 'hostnum', 'seq', 'ts', 'free_modify_name_time')},
    'buildings': _map(_STORE, _BUILDING),
    'stock': _map(_STORE, Rule(int, _STORE)),
    # Fractional production and costs. Keep legacy whole-unit wallets unchanged.
    'stock_remainder': _map(_STORE, Rule(int, _STORE)),
    'recruit_count': Rule(int, _STORE),  # stage progress survives a seasonal counter reset
    # P4-A reads only `level`. The other fields belong to recruitment and cultivation and may be
    # absent from older documents.
    'disciples': _map(_STORE, Rule(dict, _STORE, children={
        **_record(_STORE, 'level', 'exp', 'star', 'passive_id').children,
        'potential': Rule(dict, _STORE, keys=(str,), item=Rule(int, _STORE)),
        'skills': _map(_STORE, _record(_STORE, 'skill_id', 'level')),
    })),
})

ROOTS = {ROOT: ZONGMEN, OBJ: ZONGMEN_OBJ}
# The controller adds these children to the tasks_data instance rule.
TASK_FIELDS = {TASK_FIELD: _ints(_OWNER)}


def blank():
    return {'has_zongmen': 0, 'zongmen_create_ts': 0, **{name: [] for name in _LISTS}}


def building_levels(obj):
    return {no: info['level'] for no, info in obj.get('buildings', {}).items() if info['level'] > 0}


def disciple_levels(obj):
    return {no: {'level': info['level']} for no, info in obj.get('disciples', {}).items()}


def initialize(data, tw):
    """Fill defaults only. The two OWN_CLIENT maps are absent after a load and are derived here."""
    root = data.setdefault(ROOT, {})
    for key, value in blank().items():
        root.setdefault(key, value)
    obj = data.setdefault(OBJ, {})
    root.setdefault('zongmen_building', building_levels(obj))
    root.setdefault('zongmen_disciple', disciple_levels(obj))

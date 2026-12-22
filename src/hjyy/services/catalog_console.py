"""Read-only queries for the operator terminal. Never forwarded to in-game chat."""
from dataclasses import asdict
import re

from .tables import TableError

QUERIES = frozenset(('lookup', 'rpc', 'point', 'scene', 'task', 'skill', 'panel', 'goods',
                     'view', 'suit', 'variant', 'button', 'chain', 'start'))


def _key(value):
    # Never coerce numeric-looking string keys when an explicit s: prefix is used.
    return int(value) if re.fullmatch(r'-?(0|[1-9][0-9]{0,18})', value) else value.removeprefix('s:')


def _rpc(catalog, key):
    method = catalog.get(key) if catalog else None
    if method is None:
        raise TableError('rpc_catalog', key if type(key) is int else None)
    return {**catalog.describe(key), 'declarations': [asdict(d) for d in method.s2c_decls],
            'callers': [asdict(c) for c in method.c2s_sample_callers]}


def query(world, name, args):
    if name == 'lookup' and len(args) >= 2:
        table, *keys = args
        key = _key(keys[0]) if len(keys) == 1 else tuple(map(_key, keys))
        return world.tw.describe(table, key)
    if name == 'rpc' and len(args) == 1:
        return _rpc(world.app.rpc_catalog, _key(args[0]))
    if name == 'button' and len(args) == 1:
        return world.opening.button(args[0])
    if name == 'start' and len(args) == 1:
        return world.opening.start(args[0])
    if name == 'chain' and len(args) == 1:
        return world.opening.chain(int(args[0]))
    if name in ('view', 'suit') and len(args) == 1:
        number = int(args[0])
        if name == 'view':
            return asdict(world.outfits.info(number))
        return dict(suit=number, views=[asdict(world.outfits.info(k))
                                        for k in world.outfits.suit(number)])
    if name == 'variant' and len(args) == 3:
        view, school, body = map(int, args)
        if body not in world.tw.schools().get(school, {}):
            raise TableError('school_show', school, 'bodytype')
        row = world.tw.get('equip_view_change_data', view)
        column = f'school_{school}_{body}'
        target = row.get(column)
        if target is not None:
            world.tw.get('equip_views', target)
        return dict(view=view, column=column, candidate=target,
                    frozen=row.get(f'if_{column}_frozen'))
    calls = {'scene': (1, world.scenes.scene), 'point': (2, world.scenes.point),
             'task': (1, world.scenes.task), 'panel': (2, world.gameplay.panel),
             'skill': (2, world.gameplay.skill), 'goods': (1, world.gameplay.goods)}
    if name in calls and len(args) == calls[name][0]:
        return calls[name][1](*map(int, args))
    raise ValueError('Invalid TW data query')

"""TW 63.1.1.79 sect fields. server-only draft.

avatar/zongmen.ZongMenProperty: shop_buy_cnt and finish_attr_transform (10).
common/zongmen_components/imp_zongmen_{book,disciple,team,random_event} read
book.study_task[pos], book.cg_task, yanwu[pos], book_data, teams_info.team_N
and random_event.events. These are owner callback data, never AOI properties.
The deadlines, limits and authoritative state live inside the P4 sect document.
"""
from dataclasses import replace

from .avatar import PRIVATE, KEEP, SERVER
from .schema import Rule
from .zongmen import OBJ, ROOT

ROOTS = {}  # Extends existing roots only.
PERMISSIONS_GROUPS = {}
_STORE = SERVER | KEEP
_OWN = PRIVATE | KEEP
_I = Rule(int, _STORE)
_S = Rule(str, _STORE)
_SEQ = Rule(list, _STORE, item=_I)


def _map(rule, key=int):
    return Rule(dict, _STORE, keys=(key,), item=rule)


def _record(numbers='', **fields):
    return Rule(dict, _STORE, children={**dict.fromkeys(numbers.split(), _I), **fields})


_TASK = _record('start_ts disciple_no study_exp book_no is_lg study_show_time '
                'study_time from_disciple_no to_disciple_no cg_time cnt cur_level',
                task_id=_S)
_TEAM = _record('state fmn_use', eid=_S, mem=_SEQ,
                formations=_map(_map(_SEQ)), buffs=_map(_SEQ))
_EVENT = _record('e_type no state ts team_no march_time expire event_no')
_EXTRA = {
    'study': _map(_TASK), 'cg': _TASK, 'yanwu': _map(_TASK),
    'teams': _map(_TEAM), 'events': _map(_EVENT, str),
    'npc_events': _map(_record('disciple_no event_type ts state'), str),
    'event_cd': _map(_I), 'shop_day': _I, 'event_day': _I, 'r_num': _I,
    'towers': _map(_record('passed sweep_day')),
}


def extend(schema):
    root, obj = schema.children[ROOT], schema.children[OBJ]
    ds = obj.children['disciples']
    record = replace(ds.item, children={
        **ds.item.children, 'book_exp_data': _map(_I), 'use_book': _map(_I),
        **dict.fromkeys(('school', 'mood', 'power', 'power_ts', 'hp'), _I)})
    obj = replace(obj, children={**obj.children, **_EXTRA, 'disciples': replace(ds, item=record)})
    root = replace(root, children={
        **root.children, 'shop_buy_cnt': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
        'finish_attr_transform': Rule(bool, _OWN)})
    return replace(schema, children={**schema.children, ROOT: root, OBJ: obj})


def restore(data):
    if ROOT in data:
        data[ROOT].setdefault('shop_buy_cnt', {})
    return data


def occupied(obj):
    """imp_zongmen_disciple:330 and zongmen_disciple_consts.IDLE..YANWU."""
    result = {n: (2, 0) for b in obj['buildings'].values() for n in b.get('worker', {})}
    for number, team in obj.get('teams', {}).items():
        for n in team['mem']:
            if n:
                result[n] = (team['state'] or 1, number)
    for key, code in (('study', 7), ('yanwu', 9)):
        for task in obj.get(key, {}).values():
            result[task['disciple_no']] = (code, 0)
    cg = obj.get('cg')
    if cg:
        for key in ('from_disciple_no', 'to_disciple_no'):
            result[cg[key]] = (8, 0)
    return result


def power(tw, number, record, now):
    cap = tw.rows['disciple_attrs'][number]['POWER']
    period, step = tw.rows['disciple_prop_misc'][1]['power_rev']
    delta = max(0, now - record.get('power_ts', now))
    return min(cap, record.get('power', cap) + int(delta * step / period))


def project(raw, tw, obj, now, bag=None):
    """Enrich the P4 __cc_zongmen__ view, without persisting calculated stock twice."""
    busy = occupied(obj)
    learned = {}
    for n, rec in obj['disciples'].items():
        info = raw['disciples_info'][f'disciple_{n}']
        info['state'], number = busy.get(n, (0, 0))
        if number:
            info['team_no'] = number
        if 'school' in rec:
            info['school'] = rec['school']
        if 'mood' in rec:
            info['mood'] = rec['mood']
        if 'power' in rec:
            info['attrs']['POWER'] = power(tw, n, rec, now)
        if 'hp' in rec:
            info['attrs']['HP'] = rec['hp']
        for key in ('use_book', 'book_exp_data'):
            info['book_data'][key] = dict(rec.get(key, {}))
        for book, exp in rec.get('book_exp_data', {}).items():
            if exp:
                learned.setdefault(book, {})[n] = 1
    raw['book'] = dict(study_task=obj.get('study', {}), cg_task=obj.get('cg', {}),
                       learn_status=learned)
    raw['yanwu'] = obj.get('yanwu', {})
    raw['teams_info'] = {}
    for number, team in obj.get('teams', {}).items():
        info = {k: team[k] for k in ('eid', 'state', 'mem', 'fmn_use') if k in team}
        for fmn, positions in team.get('formations', {}).items():
            info[f'fmn_{fmn}'] = positions
        raw['teams_info'][f'team_{number}'] = info
    events = {eid: {k: v for k, v in row.items() if k not in ('expire', 'event_no')}
              for eid, row in obj.get('events', {}).items()}
    raw['random_event'] = dict(events=events, cd=obj.get('event_cd', {}), r_num=obj.get('r_num', 0))
    npc = raw['npc_event'] = {'events': {}}
    for eid, row in obj.get('npc_events', {}).items():
        group = npc['events'].setdefault(str(row['disciple_no']), {})
        group.setdefault(row['event_type'], {})[eid] = dict(ts=row['ts'], state=row['state'])
    # zongmen_gongfa_book_select_float:222 looks up books in cangku.stock.
    if bag:
        stock = raw['buildings_info']['cangku']['stock']
        for item in bag.values():
            if isinstance(item, dict) and item.get('No') in tw.rows['zongmen_gongfa_book_items']:
                n = item['No']
                stock[n] = stock.get(n, 0) + item['wrap_count']

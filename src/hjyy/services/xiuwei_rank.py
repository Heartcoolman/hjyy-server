"""Local xiuwei boards: wei_total and wei_school1..10. server-only draft.

Client evidence (TW 63.1.1.79, archive bytecode and locked tables):
- gameplay_opening_rule[32]: button_id 'rank', level 45. Below it a character
  is neither listed nor served.
- rank_data[7]: real_tag 'xiuwei', num 100, real_sub_tag wei_total and
  wei_school1..wei_school10. Each name is looked up in rank_name_to_config:
  num 100, offset 0..10, hostnum_type 0 (this server only), no data_type and
  no no_my_data. school_show 1..10 matches sub_name 华山..关山 in that order.
- rank_service.py:29 sends rank_get_ranklist(rank_name, page). RankHandler
  starts at _cur_page = 1, sizes pages with rank_consts.PAGE_RANK_NUM = 20
  (hexm/client/consts/rank_consts.py), keeps the reply only when r == 1 and
  rank_name/page match, and asks for the next page while len(rank) >= 20.
  The 100-row cap is therefore five full pages. Later pages are empty.
- get_ranklist_back (rank_service.py:156) reads rank[*].ud.hostnum, pid and
  score, my_rank (-1 means not listed, then it sends rank_get_my_data with an
  IdManager.genid request id) and my_data. get_my_data_back merges the dict
  of rank_rpc_get_my_data(data, request_id) into the saved list reply.
- list_data_helper has no xiuwei handler and falls back to
  _parse_data_guild_score: user.base.nickname (UTF-8 bytes), user.guild.name
  (default 暫無) and the row score. self_data_helper shows my_rank + 1 and
  reads the owner's own cached XIUWEI.
- rpc_get_rank_idx(rank_name, rank_key, rank_index) and the GET_RANK_BY_KEY
  branch use a 0-based index and -1 when the key is not listed.
- rank_main._rank_get_server_max_level_back reads data.get('level', 1).

Server policy, not archive rules: equal scores keep avatars.rowid (creation)
order so pages are repeatable. That order settles no reward. Gaps kept
exactly: private guild data is omitted (the client
shows 暫無). The meaning of rank_get_server_max_level is not in the archive;
this draft reports the highest committed level on this server.
"""
from dataclasses import dataclass

from .level_cap import cap_level
from .tables import TableError, positive

RANK_NO = 7
OPEN_RULE = 32
PAGE_SIZE = 20
FIRST_PAGE = 1
NOT_LISTED = -1

RANKLIST = 'rank_rpc_get_ranklist'
MY_DATA = 'rank_rpc_get_my_data'
RANK_IDX = 'rank_rpc_get_rank_idx'
MAX_LEVEL = 'rank_rpc_get_max_level'


class Rejected(ValueError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Board:
    name: str
    school: int | None
    limit: int


def boards(tw):
    """Return the 11 boards from rank_data[7], checked row by row."""
    group = tw.get('rank_data', RANK_NO)
    names = group.get('real_sub_tag')
    if (group.get('real_tag') != 'xiuwei' or not positive(group.get('num'))
            or type(names) is not tuple or len(names) != 11):
        raise TableError('rank_data', RANK_NO, reason='xiuwei_contract')
    result = {}
    for offset, name in enumerate(names):
        row = tw.get('rank_name_to_config', name)
        if (row.get('rank_name') != name or row.get('real_tag') != 'xiuwei'
                or row.get('offset') != offset or row.get('hostnum_type') != 0
                or row.get('num') != group['num'] or row.get('data_type') or row.get('no_my_data')):
            raise TableError('rank_name_to_config', reason='xiuwei_contract')
        school = None
        if offset:
            if name != f'wei_school{offset}' or offset not in tw.rows['school_show']:
                raise TableError('rank_name_to_config', reason='xiuwei_school')
            school = offset
        elif name != 'wei_total':
            raise TableError('rank_name_to_config', reason='xiuwei_total')
        result[name] = Board(name, school, row['num'])
    return result


def known_board(tw, name):
    """Other TW boards declared by rank_name_to_config are not served here."""
    if type(name) is not str:
        return False
    row = tw.rows['rank_name_to_config'].get(name)
    return (row is not None and hasattr(row, 'get') and row.get('rank_name') == name
            and positive(row.get('num')))


def open_level(tw):
    row = tw.get('gameplay_opening_rule', OPEN_RULE)
    if row.get('button_id') != 'rank' or not positive(row.get('level')):
        raise TableError('gameplay_opening_rule', OPEN_RULE, reason='rank_contract')
    return row['level']


def _eligible(row, gate, level_cap):
    return row['forbid'] == 0 and cap_level(row['level'], level_cap) >= gate


def standings(tw, rows, name, *, level_cap=None):
    """Committed rows of one board, best first, cut to the table limit."""
    board = boards(tw).get(name)
    if board is None:
        raise Rejected('unknown_board')
    gate = open_level(tw)
    listed = [r for r in rows if _eligible(r, gate, level_cap)
              and (board.school is None or r['school'] == board.school)]
    listed.sort(key=lambda r: (-r['xiuwei'], r['order']))
    return listed[:board.limit]


def entry(row, host, wire):
    """The only fields another player receives. No rank root, account or position."""
    return {'pid': wire(row['pid']), 'score': row['xiuwei'], 'ud': {'hostnum': host},
            'user': {'base': {'nickname': row['nickname']}}}


def _requester(tw, rows, pid, level_cap):
    me = next((r for r in rows if r['pid'] == pid), None)
    if me is None:
        raise Rejected('missing_character')
    if cap_level(me['level'], level_cap) < open_level(tw):
        raise Rejected('locked')
    return me


def _index(listed, pid):
    return next((i for i, r in enumerate(listed) if r['pid'] == pid), NOT_LISTED)


def ranklist(tw, rows, pid, name, page, *, host, wire, level_cap=None):
    me = _requester(tw, rows, pid, level_cap)
    if not positive(page):
        raise Rejected('invalid_page')
    listed = standings(tw, rows, name, level_cap=level_cap)
    start = (page - FIRST_PAGE) * PAGE_SIZE
    data = dict(r=1, rank_name=name, page=page,
                rank=[entry(r, host, wire) for r in listed[start:start + PAGE_SIZE]],
                my_rank=_index(listed, pid), my_data=entry(me, host, wire))
    return RANKLIST, data


def my_data(tw, rows, pid, name, request_id, *, host, wire, level_cap=None):
    me = _requester(tw, rows, pid, level_cap)
    if not request_id or len(request_id) > 64:
        raise Rejected('invalid_request_id')
    listed = standings(tw, rows, name, level_cap=level_cap)
    return MY_DATA, dict(my_rank=_index(listed, pid), my_data=entry(me, host, wire)), request_id


def rank_index(tw, rows, pid, name, key, *, host, wire, parse, level_cap=None):
    _requester(tw, rows, pid, level_cap)
    try:
        target = parse(key)
    except ValueError:
        raise Rejected('invalid_key') from None
    listed = standings(tw, rows, name, level_cap=level_cap)
    return RANK_IDX, name, key, _index(listed, target)


def max_level(tw, rows, pid, *, level_cap=None):
    _requester(tw, rows, pid, level_cap)
    return MAX_LEVEL, dict(level=max([1, *(cap_level(r['level'], level_cap) for r in rows if not r['forbid'])]))

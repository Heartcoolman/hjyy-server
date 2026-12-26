"""Local xiuwei, level, wealth, achievement, career and duel boards. server-only draft.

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
- rank_data[6/8/9/22/35], list_data_helper.py:171,182,231,326,352.
  exp shows score minus rebirth_level, currency and achievement are numbers,
  both duels read score[0]. Fair duel reads ud.nickname and ud.map_level.
  self_data_helper.py:151,180,297,513 adds bank principal to silver and
  treats last_finish_time == 0 as unplayed. rank_service._get_rank_pid:222
  resolves fair duel by battle team ID, not by each roster slot.

- career_config[1].rankinglist_no = 207. career_service.py:327,342,351
  uses rank_data[207].real_sub_tag[school_id - 1], my_rank + 1 and bucket.
  rank_name_to_config: shengya_1..10, hostnum_type 2, is_allserver 1.
  career_consts.py:69,94 averages integer-keyed career.score_data scores,
  caps at career_max_score[1].max_score (200000, HD/bin_table/index124#48,
  equal to the locked bucket upper bound), reads str((score-1)//size) counts.
  Local projection only: include positive averages in the distribution before
  clipping to PE_limit_num. No trial scores are inferred from combat power.

Server policy, not archive rules: equal scores keep avatars.rowid (creation)
order so pages are repeatable. That order settles no reward. Gaps kept
exactly: private guild data is omitted (the client
shows 暫無). The meaning of rank_get_server_max_level is not in the archive;
this draft reports the highest committed level on this server.
"""
from dataclasses import dataclass
import re

from .level_cap import cap_level
from .tables import TableError, positive

RANK_NO = 7
CAREER_NO = 207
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
    metric: str = 'xiuwei'
    levels: tuple = (1, 129)
    bucket: tuple = ()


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
    """Declared board, including retired and cross-server groups."""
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


def _board(tw, name):
    if not known_board(tw, name):
        raise Rejected('unknown_board')
    conf = tw.get('rank_name_to_config', name)
    number = conf.get('rank_no')
    if number == RANK_NO:
        return boards(tw)[name]
    if (number not in (6, 8, 9, 22, 35, CAREER_NO)
            or conf.get('hostnum_type') != (2 if number == CAREER_NO else 0)
            or conf.get('no_my_data') or conf.get('data_type', 0) != (14 if number == 22 else 0)):
        raise Rejected('unavailable_board')
    group = tw.get('rank_data', number)
    tags = group.get('real_sub_tag', (group['real_tag'],))
    offset = conf.get('offset', 0)
    limit = conf.get('PE_limit_num')
    if (not positive(limit) or limit > group['num'] or offset not in range(len(tags))
            or tags[offset] != name or conf['real_tag'] != group['real_tag']):
        raise TableError('rank_name_to_config', reason='local_board_contract')
    if number == CAREER_NO:
        school = offset + 1
        bucket = group.get('bucket')
        if (group['real_tag'] != 'shengya' or conf.get('is_allserver') != 1
                or len(tags) != 10 or name != f'shengya_{school}' or school not in tw.rows['school_show']
                or bucket != (1000, 200000) or conf.get('bucket') != bucket):
            raise TableError('rank_name_to_config', reason='career_contract')
        return Board(name, school, limit, 'shengya', bucket=bucket)
    if number == 9:
        if name.startswith('lunjian_school_'):
            school = int(name.removeprefix('lunjian_school_'))
            if school in tw.rows['school_show']:
                return Board(name, school, limit, 'lunjian')
        else:
            match = re.fullmatch(r'(\d+)-(\d+)级', group['sub_name'][offset])
            if match:
                levels = tuple(map(int, match.groups()))
                if levels[1] <= 129:
                    return Board(name, None, limit, 'lunjian', levels)
    elif name in ('exp', 'gold', 'silver', 'black_coin', 'achievement_point',
                  'fair_lunjian1v1', 'fair_lunjian3v3'):
        return Board(name, None, limit, 'level' if name == 'exp' else name)
    raise Rejected('unavailable_board')


def _project(tw, board, row, level_cap):
    if board.metric == 'xiuwei':
        return row
    level = cap_level(row['level'], level_cap)
    metric = board.metric
    score = level if metric == 'level' else row.get(metric)
    stage = None
    pid, nickname = row['pid'], row['nickname']
    if metric == 'shengya' and type(score) is int:
        score = min(score, board.bucket[1])
    if metric.startswith('fair_lunjian'):
        stage = row.get('stage_' + metric[-3:])
        if stage not in tw.rows['fair_lunjian_stage']:
            score, stage = None, min(tw.rows['fair_lunjian_stage'])
        if metric == 'fair_lunjian3v3':
            team = row.get('team')
            if team:
                pid, nickname, leader = team
                # SERVER_DRAFT_POLICY: one leader checkpoint per active team.
                # A dissolved team's rating never follows a new roster.
                if row['pid'] != leader or pid != row.get('played_team'):
                    score = None
            else:
                score = None
    return dict(row, pid=pid, nickname=nickname, level=level, metric=metric,
                points=score, stage=stage)


def standings(tw, rows, name, *, level_cap=None):
    """Committed rows of one board, best first, cut to the table limit."""
    return _listing(tw, rows, _board(tw, name), level_cap)[0]


def _listing(tw, rows, board, level_cap):
    bucket = {}
    gate = open_level(tw)
    listed = []
    for row in rows:
        if (not _eligible(row, gate, level_cap)
                or board.school is not None and row['school'] != board.school
                or not board.levels[0] <= row['level'] <= board.levels[1]):
            continue
        item = _project(tw, board, row, level_cap)
        value = item.get('points', item['xiuwei'])
        if type(value) is int and value >= 0:
            if board.bucket:
                if not value:
                    continue
                key = str((value - 1) // board.bucket[0])
                bucket[key] = bucket.get(key, 0) + 1
            listed.append(item)
    listed.sort(key=lambda r: (-r.get('points', r['xiuwei']), r['order']))
    return listed[:board.limit], bucket


def entry(row, host, wire):
    """The only fields another player receives. No rank root, account or position."""
    metric = row.get('metric')
    score = row.get('points', row['xiuwei']) or 0
    ud, base = {'hostnum': host}, {'nickname': row['nickname']}
    if metric:
        base['level'] = row['level']
        if metric == 'level':
            ud['rebirth_level'] = 0
        if metric.startswith('fair_lunjian'):
            ud.update(nickname=row['nickname'], map_level=row['stage'])
        if metric == 'lunjian' or metric.startswith('fair_lunjian'):
            score = [score]
    return {'pid': wire(row['pid']), 'score': score, 'ud': ud, 'user': {'base': base}}


def _own(tw, board, me, listed, host, wire, level_cap):
    item = _project(tw, board, me, level_cap)
    position = _index(listed, item['pid'])
    return position, entry(listed[position] if position >= 0 else item, host, wire)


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
    board = _board(tw, name)
    listed, bucket = _listing(tw, rows, board, level_cap)
    start = (page - FIRST_PAGE) * PAGE_SIZE
    position, mine = _own(tw, board, me, listed, host, wire, level_cap)
    data = dict(r=1, rank_name=name, page=page,
                rank=[entry(r, host, wire) for r in listed[start:start + PAGE_SIZE]],
                my_rank=position, my_data=mine)
    if board.bucket:
        data['bucket'] = bucket
    return RANKLIST, data


def my_data(tw, rows, pid, name, request_id, *, host, wire, level_cap=None):
    me = _requester(tw, rows, pid, level_cap)
    if not request_id or len(request_id) > 64:
        raise Rejected('invalid_request_id')
    board = _board(tw, name)
    listed, _ = _listing(tw, rows, board, level_cap)
    position, mine = _own(tw, board, me, listed, host, wire, level_cap)
    return MY_DATA, dict(my_rank=position, my_data=mine), request_id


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

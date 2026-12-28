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

- self_data_helper.py:201 reads school_play.week_build_exp[int(suffix)],
  NOT gongxun. Use the same refresh boundary as cycled_tasks.refresh_school_play.
  :227 indexes sub_rank_config[1..4].real_sub_param, then character_values,
  with 0 for the positive sign and 1 for the negative sign, shown as abs.
  :180 requires arena.last_finish_time and season_score. rank_data[10]
  and list_data_helper._parse_data_level_score:182 use a scalar score.
  SERVER_DRAFT_POLICY: earlier finishes break ties, then creation order.
- dummy_stat_service.py DUMMY_MODE, start_dummy_stat:73 and rank_data[51]
  real_sub_tag/sub_name select school, timed mode and damage (1) or heal
  (2, 云梦 only). Keep only completed, server-measured personal bests in a
  local table. A live dummy_stat_data snapshot can be interrupted or manual.

Server policy, not archive rules: equal scores keep avatars.rowid (creation)
order so pages are repeatable. That order settles no reward. Gaps kept
exactly: private guild data is omitted (the client
shows 暫無). The meaning of rank_get_server_max_level is not in the archive;
this draft reports the highest committed level on this server.
"""
from dataclasses import dataclass
import json
import re
import time

from hjyy.storage import xiuwei_rank as store
from hjyy.sync.store import _unpack
from .day_play import game_day, week_of

from .level_cap import cap_level
from .tables import TableError, positive

RANK_NO = 7
CAREER_NO = 207
OPEN_RULE = 32
PAGE_SIZE = 20
FIRST_PAGE = 1
NOT_LISTED = -1

# rank_data.real_sub_tag + rank_name_to_config (real_tag, hostnum_type,
# data_type). These families have no local score source. RankService:156,214
# accepts a successful empty page and then asks for the unlisted owner's data.
EMPTY_FAMILIES = {
    14: ('chip', 0, 0),
    23: ('forces', 3, 2),
    191: ('arena_new', 1, 0),
    231: ('rank_shenchu', 1, 0),
}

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
    params: tuple = ()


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
    construction = conf.get('real_tag', '').startswith('feats_')
    if number in EMPTY_FAMILIES:
        if (conf.get('real_tag'), conf.get('hostnum_type'), conf.get('data_type', 0)) != EMPTY_FAMILIES[number]:
            raise TableError('rank_name_to_config', reason='empty_board_contract')
    elif (not construction and number not in (6, 8, 9, 10, 15, 22, 35, 51, CAREER_NO)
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
    if number in EMPTY_FAMILIES:
        return Board(name, None, limit, 'empty')
    if construction:
        school, = group['school']
        if (school not in tw.rows['school_show'] or len(tags) != 6
                or name != f'feats_{school}_{offset + 1}'):
            raise TableError('rank_name_to_config', reason='construction_contract')
        return Board(name, school, limit, 'construction', params=(offset + 1,))
    if number == 10 and name == 'arena':
        return Board(name, None, limit, 'arena')
    if number == 15:
        if name != f'CHARACTER{offset + 1}':
            raise TableError('rank_name_to_config', reason='character_contract')
        params = tuple(map(int, tw.get('sub_rank_config', offset + 1)['real_sub_param']))
        if params[0] not in tw.rows['character_attr'] or params[1:] not in ((), (0,), (1,)):
            raise TableError('sub_rank_config', offset + 1, reason='character_contract')
        return Board(name, None, limit, 'character', params=params)
    if number == 51:
        match = re.fullmatch(r'wood_pile_(\d+)_([1-4])_([12])', name)
        if not match:
            raise TableError('rank_name_to_config', reason='dummy_contract')
        school, mode, kind = map(int, match.groups())
        if school not in tw.rows['school_show'] or kind == 2 and school != 3:
            raise TableError('rank_name_to_config', reason='dummy_school')
        return Board(name, school, limit, 'wood_pile', params=(mode, kind))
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


DUMMY_MODES = {(30, 1): 1, (30, 0): 2, (60, 1): 3, (60, 0): 4}


def save_trial(db, pid, school, stat):
    """Run only on Dummies._finish(manual=False), in the character transaction."""
    mode = DUMMY_MODES.get((stat['time_limit'], stat['pv_type']))
    if not mode or stat['ts_end'] - stat['ts_start'] != stat['time_limit']:
        return
    db.execute("""CREATE TABLE IF NOT EXISTS local_dummy_best (
        pid BLOB NOT NULL, school INTEGER NOT NULL, mode INTEGER NOT NULL,
        damage INTEGER NOT NULL, heal INTEGER NOT NULL, PRIMARY KEY(pid, school, mode))""")
    db.execute("""INSERT INTO local_dummy_best VALUES (?,?,?,?,?)
        ON CONFLICT(pid,school,mode) DO UPDATE SET
        damage=max(damage,excluded.damage),heal=max(heal,excluded.heal)""",
        (pid, school, mode, stat['sum_damage'], stat['sum_heal']))


def trial_scores(db, host, school, mode):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_dummy_best'").fetchone():
        return {}
    return {pid: (damage, heal) for pid, damage, heal in db.execute("""
        SELECT b.pid,b.damage,b.heal FROM local_dummy_best b JOIN avatars a ON a.id=b.pid
        WHERE a.server_id=? AND a.remove_ts=0 AND b.school=? AND b.mode=?""", (host, school, mode))}


def _points(board, saved, tw, week):
    if board.metric == 'construction':
        school = saved.get('school_play', {})
        stamp = school.get('day_play_refresh_time')
        if not positive(stamp) or week_of(game_day(tw, stamp)) != week:
            return None
        value = school.get('week_build_exp', {}).get(board.params[0])
    else:
        value = saved.get('character', {}).get('character_values', {}).get(board.params[0])
        if type(value) is int and board.params[1:] == (1,):
            value = -value
    return value if positive(value) else None


def committed(db, host, name, tw):
    """Read the selected score and public columns in one SQLite worker turn."""
    if name != 'arena' and (not name or not name.startswith(('feats_', 'CHARACTER', 'wood_pile_'))):
        return store.committed(db, host, name)
    try:
        board = _board(tw, name)
    except Rejected:
        return store.committed(db, host)
    scores = {}
    if board.metric == 'wood_pile':
        mode, kind = board.params
        scores = trial_scores(db, host, board.school, mode)
    week = week_of(game_day(tw, time.time()))
    rows = []
    for order, pid, nickname, school, level, document in db.execute("""
            SELECT a.rowid,a.id,a.nickname,a.school,a.level,s.document
            FROM avatars a JOIN sync_state s ON s.entity=a.id
            WHERE a.server_id=? AND a.remove_ts=0 ORDER BY a.rowid""", (host,)):
        saved = _unpack(json.loads(document))
        base = saved.get('base', {})
        school = base.get('school', school)
        item = dict(pid=pid, order=order, nickname=nickname, school=school,
                    level=base.get('level', level), xiuwei=saved.get('attr', {}).get('XIUWEI'),
                    forbid=saved.get('rank', {}).get('forbid_rank', 0))
        points = None
        if board.metric == 'arena':
            arena = saved.get('arena', {})
            points = arena.get('season_score')
            item['last_finish_time'] = arena.get('last_finish_time', 0)
        elif board.school is None or school == board.school:
            if board.metric == 'wood_pile':
                if pid in scores and positive(scores[pid][kind - 1]):
                    points = scores[pid][kind - 1]
            else:
                points = _points(board, saved, tw, week)
        item[board.metric] = points
        rows.append(item)
    return rows


def _project(tw, board, row, level_cap):
    if board.metric == 'xiuwei':
        return row
    level = cap_level(row['level'], level_cap)
    metric = board.metric
    score = level if metric == 'level' else row.get(metric)
    stage = None
    pid, nickname = row['pid'], row['nickname']
    if metric == 'arena' and not positive(row.get('last_finish_time')):
        score = None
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
    if board.metric == 'empty':
        return [], {}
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
    if board.metric == 'arena':
        listed.sort(key=lambda r: (-r['points'], r['last_finish_time'], r['order']))
    else:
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
    if board.metric == 'empty':
        return NOT_LISTED, {}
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

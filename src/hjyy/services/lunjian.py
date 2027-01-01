"""Ordinary 华山论剑 rules from TW 63.1.1.79 tables and client bytecode. server-only draft.

Client evidence:
- hexm/common/consts/lunjian_consts.py: ERR_* and E_* below.
- hexm/client/service/lunjian/lunjian_service.py
  - lunjian_do_event(d) reads d['event'], d['errcode'], d['data'].
  - get_match_enable: not worldm.is_normal_world() -> ERR_NOT_IN_MAIN_WORLD,
    not is_in_challenge_time() -> ERR_NOT_IN_CHALLENGE_TIME, in team ->
    ERR_IN_TEAM. Later checks overwrite earlier ones, so team wins.
  - is_in_challenge_time uses lunjian[1].begin_time/end_time (hour, minute).
  - get_reward_enable: day_finish_num < lunjian[1].reward_num ->
    ERR_FINISH_NUM_LIMIT, has_reward -> ERR_HAS_REWARD.
  - E_REMOVE_MATCH data['reason'] == 'team' shows ERR_TEAM_CANCEL_MATCH.
- space_common.is_main_world: scene_info.space_type in SPACE_TYPE_WORLD (0, 11).
- play_index[24] (华山论剑) open_level = require_level = 19. The hidden
  gameplay_opening_rule[25] button level 46 is deliberately not the gate.
- lunjian keys 1, 1005, 1066 share every rule column. 1005 and 1066 are
  scene_info space_type 6 arenas; key 1 is configuration only. P4 uses
  lunjian_map[1] from 1 to 69; higher tiers require separate review.
- hexm/common/property_define/avatar/lunjian.py set_lunjian_score:80 and
  get_level_by_score:102: Ea = 1 / (1 + 10 ** ((other - own) / 400)) from both
  pre-match scores, K/K_lose = lunjian_level[own band], default 32; winner
  min(3000, int(own + K * (1 - Ea))), loser max(0, int(own - K_lose * Ea)).
- lunjian_main.py:222,260,315 read delta_score, is_score_level_up and
  score_level; E_GET_FIRST_SCORE_LEVEL_REWARD carries data['reward_no'].
- property_define/avatar/arena.py add_arena_score:55 with limit_sid 2: weekly
  cap top_limit_wanfa[2].max, counters cleared Monday 05:00. lunjian[1].
  week_limit is not that cap.
- Inference: day_finish_num/has_reward restart on the refresh_config[1] 05:00
  game day; win_1..win_10 are counted by the opponent's school.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from hjyy.sync.lunjian import ROOT
from .day_play import game_day
from .tables import TableError

TW = ZoneInfo('Asia/Taipei')

ERR_OK = 1
ERR_IN_MAP = 2
ERR_NOT_IN_MAP = 3
ERR_FINISH_NUM_LIMIT = 4
ERR_HAS_REWARD = 5
ERR_IN_TEAM = 6
ERR_NOT_IN_MAIN_WORLD = 10
ERR_NOT_IN_CHALLENGE_TIME = 11

E_REMOVE_MATCH = 1
E_MATCH = 2
E_ENTER_BATTLE = 3
E_REWARD = 4
E_GET_FIRST_SCORE_LEVEL_REWARD = 5

# Literals of set_lunjian_score:80.
SCORE_CAP = 3000
DEFAULT_K = 32
# top_limit_wanfa key of arena.lunjian_week_arena_score.
WEEK_LIMIT_SID = 2
SCHOOLS = range(1, 11)  # win_1..win_10

CONFIG = 1
PLAY_INDEX = 24
ARENA_SPACE_TYPE = 6
MAIN_WORLD_TYPES = (0, 11)
WIN, LOSE = 'win', 'lose'

# Facts that this branch could not verify. Each is left undone rather than guessed.
GAPS = {
    'prepare_deadline': 'Use arena[1].prepare_during for ordinary 1v1 from pair creation. '
                        'Both peers must land before damage is enabled.',
    'season_settlement': 'season reset, season_reward, reward_mail and max_score/last_score '
                         'are not settled',
    'reward_experience': 'rewards 2021 exp_id 2014 has no archived curve; no duel experience',
    'reward_full_bag': 'a full bag skips that duel reward but keeps the verdict; an unclaimed '
                       'first-tier reward is retried after the next duel',
    'queue_timeout': 'no_map_time/random_match_num/check_interval unknown; queue ends on cancel',
    'reward_extra': 'rewards 2014 extra_reward_list/reward_level_limit/buff_reward not applied',
    'reward_failure_code': 'no lunjian errcode for a full bag; nothing is sent or committed',
    'daily_reset': 'the 05:00 reset of day_finish_num/has_reward is inference',
    'win_rate_school': 'counting win_n by the opponent school is inference',
    'week_display': 'lunjian_service.py:278 shows week_limit - arena.week_arena_score; not the cap',
    'disconnect_verdict': 'not archived: SERVER_DRAFT_POLICY lunjian.disconnect, default void',
    'battle_timeout': 'no verified duel limit; scene_info duration closes the arena space',
    'arena_start_hp': 'no verified arena heal; battle HP starts from attr HP, never written back',
    'pvp_death_property': 'validate_live accepts only monster killers; PvP death stays in memory',
    'observer_fields': 'other_avatar score_level/is_in_lunjian are not projected',
    'hangup_penalty': 'a_times/b_times/down_rate semantics unknown; idle seconds are only logged',
    'below_open_level': 'no client errcode for level < 19; the request is dropped and recorded',
    'bucket_semantics': 'xiuwei_range band and map tier widening follow the dialog text only',
    'ask_timing': 'ask_to_add_wei after xiuwei_wait_time_server, add_map after map_time_next_level',
    'result_world_entities': 'client display report, never a verdict; recorded and ignored',
}


def config(tw):
    return tw.get('lunjian', CONFIG)


def arenas(tw):
    """Arena keys whose own scene_info row is a space_type 6 arena. Key 1 is not a scene."""
    scenes = tw.rows.get('scene_info', {})
    result = tuple(sorted(key for key in tw.rows['lunjian'] if key != CONFIG
                          and scenes.get(key, {}).get('space_type') == ARENA_SPACE_TYPE))
    if not result:
        raise TableError('lunjian', reason='no_arena')
    return result


def spawn_points(tw, arena):
    row = tw.get('lunjian', arena)
    return (tuple(map(float, row['pos_1'])), tuple(map(float, row['pos_2'])))


def open_level(tw):
    return tw.get('play_index', PLAY_INDEX)['require_level']


def level_map(tw, level):
    for key, row in sorted(tw.rows['lunjian_map'].items()):
        if row['min_level'] <= level <= row['max_level']:
            return key
    return None


def score_level(tw, score):
    """lunjian_score_level display tier. Only the panel and result use this."""
    for key, row in sorted(tw.rows['lunjian_score_level'].items()):
        if row['score_min'] <= score <= row['score_max']:
            return key
    return None


def k_row(tw, score):
    """lunjian_level (key, K, K_lose) for new_score. Not the lunjian_score_level display tier."""
    for key, row in sorted(tw.rows['lunjian_level'].items()):
        if row['min_score'] <= score <= row['max_score']:
            return key, row['K'], row['K_lose']
    return None


def is_main_world(tw, scene):
    return tw.rows.get('scene_info', {}).get(scene, {}).get('space_type') in MAIN_WORLD_TYPES


def in_challenge_time(tw, now):
    """Today's begin <= now < today's end, the same as the client's next-time test."""
    row = config(tw)
    local = datetime.fromtimestamp(now, TW)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    begin = day + timedelta(hours=row['begin_time'][0], minutes=row['begin_time'][1])
    end = day + timedelta(hours=row['end_time'][0], minutes=row['end_time'][1])
    return begin <= local < end


def match_error(tw, scene, in_team, now):
    """Same order as LunjianService.get_match_enable; later errors overwrite earlier ones."""
    code = ERR_OK
    if not is_main_world(tw, scene):
        code = ERR_NOT_IN_MAIN_WORLD
    if not in_challenge_time(tw, now):
        code = ERR_NOT_IN_CHALLENGE_TIME
    if in_team:
        code = ERR_IN_TEAM
    return code


def reward_error(tw, root):
    if root['day_finish_num'] < config(tw)['reward_num']:
        return ERR_FINISH_NUM_LIMIT
    if root['has_reward']:
        return ERR_HAS_REWARD
    return ERR_OK


def event(number, errcode=ERR_OK, data=None):
    return dict(event=number, errcode=errcode, data=dict(data or {}))


def new_score(tw, own, other, won):
    """LunjianProp.set_lunjian_score:80. Both scores are the pre-match ones."""
    expected = 1.0 / (1 + pow(10, (other - own) / 400.0))
    band = k_row(tw, own)
    k, k_lose = band[1:] if band else (DEFAULT_K, DEFAULT_K)
    if won:
        return min(SCORE_CAP, int(own + k * (1.0 - expected)))
    return max(0, int(own - k_lose * expected))


def settle_score(root, tw, opponent_score, won):
    """score and the fields the main panel animates from."""
    before = root['score']
    after = new_score(tw, before, opponent_score, won)
    tier = score_level(tw, after)
    root['score'] = after
    root['delta_score'] = after - before
    root['is_score_level_up'] = tier > score_level(tw, before)
    root['score_level'] = tier


def settle_season(arena, root):
    """SERVER_DRAFT_POLICY: use the signed lunjian_level delta on this board.

    ArenaProp.add/dec_season_score:107,124 starts at arena[1].season_score
    and never goes negative. The fixed win/fail awards there describe 天下会武.
    No archived rule connects that tournament to ordinary 华山论剑.
    """
    arena['season_score'] = max(0, arena['season_score'] + root['delta_score'])
    arena['last_finish_time'] = max(arena.get('last_finish_time', 0), root['last_finish_time'])


def record_school(root, school, won):
    if school in SCHOOLS:
        name = f'win_{school}'
        info = root[name]
        root[name] = {'total': info.get('total', 0) + 1, 'win': info.get('win', 0) + int(won)}


def pending_first_rewards(tw, root):
    """(tier, rewards id) for every reached tier whose first_reward was never granted."""
    return [(tier, row['first_reward'])
            for tier, row in sorted(tw.rows['lunjian_score_level'].items())
            if 'first_reward' in row and row['score_min'] <= root['score']
            and tier not in root['score_level_reward']]


def refresh_day(root, tw, now, end=''):
    """Advance the persisted daily boundary, including a login before the next duel."""
    field = 'last_finish_time' + end
    last = root[field]
    if last:
        previous, today = game_day(tw, last), game_day(tw, now)
        if today < previous:
            return False
        if today > previous:
            root['day_finish_num' + end] = root['has_reward' + end] = 0
            root[field] = int(now)
    return True


def reward_operation(tw, pid, mode, now):
    return f'lunjian:reward:{pid.hex()}:{mode}:{game_day(tw, now).isoformat()}'


def next_week(now):
    """DateTimeManager.get_next_week_time(0, 5, 0, 0): the next Monday 05:00."""
    local = datetime.fromtimestamp(now, TW)
    monday = (local - timedelta(days=local.weekday())).replace(
        hour=5, minute=0, second=0, microsecond=0)
    if monday <= local:
        monday += timedelta(days=7)
    return int(monday.timestamp())


def add_arena_score(arena, tw, value, now):
    """ArenaProp.add_arena_score(value, reason, limit_sid=2). Returns what was added."""
    if now >= arena['arena_score_refresh_time']:
        arena['arena_score_refresh_time'] = next_week(now)
        for name in ('week_arena_score', 'lunjian_week_arena_score',
                     'fair_lunjian_week_arena_score', 'buy_week_arena_score'):
            arena[name] = 0
    limit = tw.get('top_limit_wanfa', WEEK_LIMIT_SID)['max']
    value = max(0, min(value, limit - arena['lunjian_week_arena_score']))
    arena['lunjian_week_arena_score'] += value
    arena['arena_score'] += value
    return value


def settle_root(root, won, now, *, current=None):
    """Match counters. Only refresh_day can authorize an out-of-order same-day result."""
    if current is None:
        current = int(now) >= root['last_finish_time']
    if current:
        root['day_finish_num'] += 1
    root['last_finish_time'] = max(root['last_finish_time'], int(now))
    root['is_win'] = bool(won)
    if won:
        root['continuous_win'] += 1
        root['continuous_lose'] = 0
    else:
        root['continuous_lose'] += 1
        root['continuous_win'] = 0
    root['is_in_map'] = 0
    root['match_time'] = 0
    return root


def result_params(side_win, side_lose, *, tie=False):
    """LunjianResultUI.update_data input for the shared arena_do_event entry.

    Each side is one settled battle record entry: pid, school, body_type,
    nickname, wei and the begin/end pairs of score and arena_score.
    """
    keys = ('pid', 'school', 'body_type', 'nickname', 'begin_score', 'end_score',
            'begin_arena_score', 'end_arena_score', 'wei')

    def side(info):
        return {key: info[key] for key in keys}
    return dict(tie=bool(tie), is_fair_lunjian_1v1=False, win=side(side_win), lose=side(side_lose))


def root_of(state):
    return state[ROOT]

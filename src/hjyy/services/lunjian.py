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
- lunjian_service.py:411 uses refresh_config[1] for the season offset.
  No daily reset of has_reward/day_finish_num is shown there.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from hjyy.sync.lunjian import ROOT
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

CONFIG = 1
PLAY_INDEX = 24
ARENA_SPACE_TYPE = 6
MAIN_WORLD_TYPES = (0, 11)
WIN, LOSE = 'win', 'lose'

# Facts that this branch could not verify. Each is left undone rather than guessed.
GAPS = {
    'score_formula': 'lunjian_level K/K_lose have no server formula; score kept, delta pending',
    'result_display': 'LunjianResultUI opens from arena_do_event E_BATTLE_END (STATE_LUNJIAN), '
                      'outside P4-F RPCs; only result_params() is provided',
    'arena_score': 'win_arena_score 10 / fail_arena_score 1 have no verified target field',
    'queue_timeout': 'no_map_time/random_match_num/check_interval unknown; queue ends on cancel',
    'win_lose_reward': 'rewards 46371/46372 hold only level-limited extra_reward_list; not granted',
    'reward_extra': 'rewards 2014 extra_reward_list/reward_level_limit/buff_reward not applied',
    'reward_failure_code': 'no lunjian errcode for a full bag; nothing is sent or committed',
    'daily_reset': 'no verified reset hour for day_finish_num/has_reward',
    'disconnect_verdict': 'no verified forfeit rule; an abandoned battle ends without a result',
    'battle_timeout': 'no verified duel limit; scene_info duration closes the arena space',
    'arena_start_hp': 'no verified arena heal; battle HP starts from attr HP, never written back',
    'pvp_death_property': 'validate_live accepts only monster killers; PvP death stays in memory',
    'observer_fields': 'other_avatar score_level/is_in_lunjian are not projected',
    'hangup_penalty': 'a_times/b_times/down_rate semantics unknown; idle seconds are only logged',
    'below_open_level': 'no client errcode for level < 19; the request is dropped and recorded',
    'bucket_semantics': 'xiuwei_range band and map tier widening follow the dialog text only',
    'ask_timing': 'ask_to_add_wei after xiuwei_wait_time_server, add_map after map_time_next_level',
    'return_rpc': 'arena_return_to_enter_battle_space is out of scope; return after back_time',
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
    """lunjian_level K/K_lose. Kept apart from the display tier and never turned into a formula."""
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


def settle_root(root, won, now):
    """Verifiable counters only. score and every score-derived field stay untouched."""
    root['day_finish_num'] += 1
    root['last_finish_time'] = int(now)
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

    Each side is a mapping with pid, school, body_type, nickname, score,
    arena_score and wei. Both pairs stay equal until a server rule for
    lunjian_level K and win_arena_score/fail_arena_score is verified.
    """
    def side(info):
        score, arena = info['score'], info['arena_score']
        return dict(pid=info['pid'], school=info['school'], body_type=info['body_type'],
                    nickname=info['nickname'], begin_score=score, end_score=score,
                    begin_arena_score=arena, end_arena_score=arena, wei=info['wei'])
    return dict(tie=bool(tie), is_fair_lunjian_1v1=False, win=side(side_win), lose=side(side_lose))


def root_of(state):
    return state[ROOT]

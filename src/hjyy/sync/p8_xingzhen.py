"""Owner property roots for 浮生星阵 (renwuzhi) and 紫微斗数 (ziwei) at TW 63.1.1.79.

server-only draft. Every declaration below mirrors the archived TW property
definitions (hexm/common/property_define/avatar/):
- ziwei.ZiweiProp: stage, level (map of ``d_o_s`` -> node), upgrade_daily_times,
  dunwu_daily_times; all OWN_CLIENT|PERSISTENT (flag 10).
- renwuzhi_card.RenWuZhiCards: equip_plans, current_plan, current_buffs,
  current_passive_skills, diy_is_saving, can_diy_card_nos (mask 4106/8/1) and
  the 16-char base64 card map. RenWuZhiCard fields are all flag 10.
  RenWuZhiCardEquipPlans.last_switch_ts is SERVER_ONLY (flag 1) on the client.
  The server keeps it as SERVER|KEEP (hidden, persisted) so the plan switch
  cooldown survives a store round trip and stays visible to trial previews
  (SERVER_DRAFT_POLICY: TW does not mark it PERSISTENT).
- renwuzhi_draw_card.RenWuZhiDrawCardProp: CardPool is a map of pool_index ->
  pool. pool_index and draw_times_today are PERSISTENT|SERVER_ONLY (flag 8);
  the remaining CardPool, RewardItem, MonthlyRewards, BaodiReward and
  RwzXyLotteryProp fields are OWN_CLIENT|PERSISTENT (flag 10).
- renwuzhi_task.RenWuZhiTaskProp: stories / back maps flag 10;
  cycle_start_num_refresh_ts and back_node_route PERSISTENT|SERVER_ONLY (8).
- renwuzhi_poker.RenWuZhiPokerProp: signature, token_purchase_day_times,
  token_game_delta, renwuzhi_couple (flag 10).

Hidden server bookkeeping fields (``daily_reset_day``, ``draw_reset_day``,
``purchase_reset_day``, ``token_balance``) are SERVER_ONLY|PERSISTENT and are
never projected to the owner; the client never reads them.

``PERMISSIONS_GROUPS`` maps each root to its TW declaration reference in the
same shape as ``tw_permissions._GROUPS``. The shared allowlist in
``tw_permissions.py`` is intentionally not edited; merging
``PERMISSIONS_GROUPS`` into it (or running the root check as
``verify_permissions`` already does for unlisted roots) keeps every root on the
TW OWN_CLIENT|PERSISTENT flag. ``BASE_FIELDS`` exports the one base field this
track writes (``festival_coins``, PlayerBase flag 10) separately so the live
schema merge can opt in; this module never patches ``base`` itself.

SERVER_DRAFT_POLICY: root defaults are the client's property defaults (empty
maps, stage 0, four ``{d}_1_0`` ziwei nodes at level 0 / exp 0). ``restore``
only fills missing keys and never overwrites stored progress.
"""
import copy
import re

from .avatar import KEEP, PRIVATE, SERVER
from .schema import Flag, Rule

_OWN = PRIVATE | KEEP
_HIDDEN = SERVER | KEEP

# 16-character standard base64 strings: 12 random bytes -> 96 bits.
CARD_ID_PATTERN = re.compile(r'[A-Za-z0-9+/]{16}')
ZIWEI_NODE_PATTERN = re.compile(r'[1-4]_[1-3]_[0-2]')

ZIWEI_ROOT = 'ziwei_info'
CARDS_ROOT = 'renwuzhi_cards'
DRAW_ROOT = 'renwuzhi_draw_card'
TASK_ROOT = 'renwuzhi_task'
POKER_ROOT = 'renwuzhi_poker'
ROOT_NAMES = (ZIWEI_ROOT, CARDS_ROOT, DRAW_ROOT, TASK_ROOT, POKER_ROOT)

ZIWEI_DIRECTIONS = (1, 2, 3, 4)
ZIWEI_ORDER = (1, 2, 3)


def _int_map(flags=_OWN):
    return Rule(dict, flags, keys=(int,), item=Rule(int, flags))


def _int_list(flags=_OWN):
    return Rule(list, flags, item=Rule(int, flags))


_ZIWEI_NODE = Rule(dict, _OWN, children={
    'level': Rule(int, _OWN),
    'exp': Rule(int, _OWN),
})

ZIWEI_INFO = Rule(dict, _OWN, children={
    'stage': Rule(int, _OWN),
    'level': Rule(dict, _OWN, keys=(str,), string_key=ZIWEI_NODE_PATTERN, item=_ZIWEI_NODE),
    'upgrade_daily_times': Rule(int, _OWN),
    'dunwu_daily_times': Rule(int, _OWN),
    'daily_reset_day': Rule(int, _HIDDEN),
})

_STR_INT_MAP = Rule(dict, _OWN, keys=(str,), item=Rule(int, _OWN))

_REFINE = Rule(dict, _OWN, children={
    'attr': _STR_INT_MAP,
    'No': Rule(str, _OWN),
    'candidate_attr': _STR_INT_MAP,
    'candidate_No': Rule(str, _OWN),
})

_CARD = Rule(dict, _OWN, children={
    'ID': Rule(str, _OWN),
    'No': Rule(int, _OWN),
    'namesake': Rule(int, _OWN),
    'power': Rule(int, _OWN),
    'enhance_level': Rule(int, _OWN),
    'rank': Rule(int, _OWN),
    'custom_wuzhi': Rule(int, _OWN),
    'refine_info': Rule(dict, _OWN, keys=(str,), item=_REFINE),
})

_PLAN = Rule(dict, _OWN, keys=(str,), string_key=CARD_ID_PATTERN, children={
    'miaowu': Rule(int, _OWN),
    'miaowu_link': Rule(int, _OWN),
    'link_category': Rule(int, KEEP),
}, item=Rule(int, _OWN))

EQUIP_PLANS = Rule(dict, _OWN | Flag.SOUL_NEED, keys=(int,), string_key=None, children={
    'last_switch_ts': Rule(int, _HIDDEN),
}, item=_PLAN)

RENWUZHI_CARDS = Rule(dict, _OWN, keys=(str,), string_key=CARD_ID_PATTERN, children={
    'equip_plans': EQUIP_PLANS,
    'current_plan': Rule(int, _OWN | Flag.SOUL_NEED),
    'current_buffs': _int_map(KEEP),
    'current_passive_skills': _int_map(KEEP),
    'diy_is_saving': Rule(int, SERVER),
    'can_diy_card_nos': _int_list(),
}, item=_CARD)

_REWARD_ITEM = Rule(dict, _OWN, children={
    'ts': Rule(int, _OWN),
    'received': Rule(int, _OWN),
    'received_times': Rule(int, _OWN),
    'random_reward': _int_map(),
    'selected_stuff': Rule(int, _OWN),
    'selected_stuffs': _int_map(),
})

_MONTHLY = Rule(dict, _OWN, keys=(int,), children={
    'pool_index': Rule(int, KEEP),
    'refresh_id': Rule(int, KEEP),
    'group_id': Rule(int, KEEP),
    'draw_times': Rule(int, _OWN),
}, item=_REWARD_ITEM)

_BAODI = Rule(dict, _OWN, children={
    'pool_index': Rule(int, KEEP),
    'draw_times': Rule(int, _OWN),
    'ts': Rule(int, _OWN),
    'received': Rule(int, _OWN),
    'selected_stuffs': _int_map(),
    'rewards': _int_map(),
    'selects': _int_map(),
    'fanli_reward': _int_map(),
    'ck_cnt': Rule(int, _OWN),
})

_THEME = Rule(dict, _OWN, children={
    'cards': _int_map(),
    'rewards': _int_map(),
})

_XY_LOTTERY = Rule(dict, _OWN, children={
    'pool_index': Rule(int, KEEP),
    'reward_pool_inited': Rule(int, KEEP),
    'reward_pool': _int_map(),
    'reward_records': _int_map(),
})

_POOL = Rule(dict, _OWN, children={
    'pool_index': Rule(int, KEEP),
    'draw_times_today': Rule(int, KEEP),
    'no_rarity_times': Rule(int, _OWN),
    'rarity_extra_reward': Rule(int, _OWN),
    'rarity_extra_reward_ls': _int_list(),
    'monthly_rewards': _MONTHLY,
    'exchanged_stuffs': _int_map(),
    'theme_collection': _THEME,
    'total_draw_times_reward': _BAODI,
    # RwzXyLotteryProp.VALUE_TYPE (renwuzhi_draw_card_xy.py:130–136).
    # Accept the old flattened keys for STORE validation before repair only.
    'xy_lottery': Rule(dict, _OWN, keys=(int,), item=_XY_LOTTERY, children={
        'pool_index': Rule(int, KEEP), 'reward_pool_inited': Rule(int, KEEP),
        'reward_pool': _int_map(KEEP), 'reward_records': _int_map(KEEP),
    }),
    'draw_reset_day': Rule(int, _HIDDEN),
})

RENWUZHI_DRAW = Rule(dict, _OWN, keys=(int,), item=_POOL)

# Server-side state immediately before accepting a save_point task. The
# visible now_route list and back_node_* maps retain their TW wire shapes.
_CHECKPOINT = Rule(dict, _HIDDEN, children={
    'route': _int_list(_HIDDEN), 'ending': _int_map(_HIDDEN),
    'variables': Rule(dict, _HIDDEN, keys=(str,), item=Rule(int, _HIDDEN)),
})
_STORY = Rule(dict, _OWN, children={
    'checkpoints': Rule(dict, _HIDDEN, keys=(int,), item=_CHECKPOINT),
    'ending': _int_map(_HIDDEN), 'completed': _int_list(_HIDDEN),
    'variables': Rule(dict, _HIDDEN, keys=(str,), item=Rule(int, _HIDDEN)),
    'answers': _int_map(_HIDDEN),
    'ID': Rule(int, _OWN),
    'finish_task': _int_list(),
    'stage_reward': _int_map(),
    'continue_task_no': Rule(int, _OWN),
    'now_route': _int_list(),
})

RENWUZHI_TASK = Rule(dict, _OWN, children={
    'cycle_start_num': Rule(int, _OWN),
    'cycle_start_num_refresh_ts': Rule(int, KEEP),
    'stories': Rule(dict, _OWN, keys=(int,), item=_STORY),
    'back_node_ending_value': _int_map(),
    'back_node_task_var': _int_map(),
    'back_node_route': Rule(dict, KEEP, keys=(int,), item=Rule(int, KEEP)),
})

_COUPLE = Rule(dict, _OWN, children={
    'team_id': Rule(str, _OWN),
    'leader_id': Rule(str, _OWN),
    'members': Rule(list, _OWN, item=Rule(str, _OWN)),
    'card_times': Rule(int, _OWN),
    'self_card_times': Rule(int, _OWN),
    'card_bless_time': Rule(int, _OWN),
    'star_nums': Rule(int, _OWN),
    'self_star_times': Rule(int, _OWN),
    'bless_nums': Rule(int, _OWN),
    'invite_token': Rule(int, _OWN),
})

RENWUZHI_POKER = Rule(dict, _OWN, children={
    'signature': Rule(str, _OWN),
    'token_purchase_day_times': Rule(int, _OWN),
    'token_game_delta': Rule(int, _OWN),
    'renwuzhi_couple': _COUPLE,
    'token_balance': Rule(int, _HIDDEN),
    'purchase_reset_day': Rule(int, _HIDDEN),
})

ROOTS = {
    ZIWEI_ROOT: ZIWEI_INFO,
    CARDS_ROOT: RENWUZHI_CARDS,
    DRAW_ROOT: RENWUZHI_DRAW,
    TASK_ROOT: RENWUZHI_TASK,
    POKER_ROOT: RENWUZHI_POKER,
}

# Root -> TW property declaration module.Class, same shape as
# tw_permissions._GROUPS, for the p8 roots not yet listed in the shared table.
PERMISSIONS_GROUPS = {
    ZIWEI_ROOT: ('avatar/ziwei.ZiweiProp',),
    CARDS_ROOT: ('avatar/renwuzhi_card.RenWuZhiCards',),
    DRAW_ROOT: ('avatar/renwuzhi_draw_card.RenWuZhiDrawCardProp',),
    TASK_ROOT: ('avatar/renwuzhi_task.RenWuZhiTaskProp',),
    POKER_ROOT: ('avatar/renwuzhi_poker.RenWuZhiPokerProp',),
}

# Optional base field used by the poker token exchange. PlayerBase declares
# festival_coins as OWN_CLIENT|PERSISTENT (flag 10); live.LIVE.base does not
# list it yet, so the merge layer decides whether to add these children.
BASE_FIELDS = {
    'festival_coins': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
}


def ziwei_default_nodes():
    return {'%d_1_0' % direction: {'level': 0, 'exp': 0} for direction in ZIWEI_DIRECTIONS}


def defaults():
    return {
        ZIWEI_ROOT: {
            'stage': 0,
            'level': ziwei_default_nodes(),
            'upgrade_daily_times': 0,
            'dunwu_daily_times': 0,
            'daily_reset_day': 0,
        },
        CARDS_ROOT: {
            'equip_plans': {},
            'current_plan': 0,
            'current_buffs': {},
            'current_passive_skills': {},
            'can_diy_card_nos': [],
        },
        DRAW_ROOT: {},
        TASK_ROOT: {
            'cycle_start_num': 0,
            'cycle_start_num_refresh_ts': 0,
            'stories': {},
            'back_node_ending_value': {},
            'back_node_task_var': {},
            'back_node_route': {},
        },
        POKER_ROOT: {
            'signature': '',
            'token_purchase_day_times': 0,
            'token_game_delta': 0,
            'renwuzhi_couple': {},
        },
    }


def _fill(target, preset):
    changed = False
    for name, value in preset.items():
        if isinstance(value, dict):
            node = target.get(name)
            if not isinstance(node, dict):
                node = {}
                target[name] = node
                changed = True
            changed |= _fill(node, value)
        elif isinstance(value, list):
            if not isinstance(target.get(name), list):
                target[name] = copy.deepcopy(value)
                changed = True
        elif name not in target:
            target[name] = value
            changed = True
    return changed


def fill_draw_pool(pool, index, *, xy=False):
    # CardPool:216–234 and BaodiReward:25–33. Preserve the counters when
    # restoring an older pool, including a previously claimed reward.
    changed = _fill(pool, {
        'pool_index': index, 'draw_times_today': 0, 'no_rarity_times': 0,
        'rarity_extra_reward': 0, 'rarity_extra_reward_ls': [],
        'monthly_rewards': {'pool_index': index, 'draw_times': 0, 'refresh_id': 0, 'group_id': 0},
        'exchanged_stuffs': {}, 'theme_collection': {'cards': {}, 'rewards': {}},
        'total_draw_times_reward': {
            'pool_index': index, 'draw_times': 0, 'ts': 0, 'received': 0,
            'selected_stuffs': {}, 'rewards': {}, 'selects': {}, 'fanli_reward': {}, 'ck_cnt': 0,
        },
        'xy_lottery': {},
    })
    # CardPool.check_and_update:270–271; persona_xy_lottery.py:101
    # directly indexes lottery 1 for type 5 pools.
    lottery = pool['xy_lottery']
    legacy = {key: lottery.pop(key) for key in _XY_LOTTERY.children if key in lottery}
    if xy or legacy.keys() - {'pool_index'}:
        changed |= _fill(lottery, {1: legacy})
        changed |= _fill(lottery, {1: dict(pool_index=index, reward_pool_inited=0,
                                          reward_pool={}, reward_records={})})
    return changed or bool(legacy)


def restore_draw_pools(data, rows):
    # RenWuZhiDrawCardProp.update_card_pool:1005–1010 visits all indices,
    # independently of event opening dates. See persona_drawcard_main.py:
    # 608, 627 and 1811 (direct subscripts into the owner's CustomMapType).
    pools = data.setdefault(DRAW_ROOT, {})
    changed = False
    for index, row in rows.items():
        changed |= fill_draw_pool(pools.setdefault(index, {}), index, xy=row.get('type') == 5)
    return changed


def restore(data):
    """Restore missing roots without reviving nodes replaced by a breakthrough."""
    if not isinstance(data, dict):
        raise TypeError('restore expects the root state dict')
    for root, preset in defaults().items():
        current = data.get(root)
        if not isinstance(current, dict):
            current = {}
            data[root] = current
        if root == ZIWEI_ROOT and isinstance(current.get('level'), dict):
            # zwds_util.check_inner_break iterates every node. Older restore()
            # reinserted zero-level d_1_0 entries alongside the migrated d_o_s.
            levels = current['level']
            for initial, empty in list(preset['level'].items()):
                if any(key != initial and key.startswith(initial[:2]) and entry.get('level', 0)
                       for key, entry in levels.items()):
                    del preset['level'][initial]
                    if levels.get(initial) == empty:
                        del levels[initial]
        _fill(current, preset)
    return data

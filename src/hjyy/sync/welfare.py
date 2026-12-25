"""P6-C welfare growth roots (level gifts, funds, beginner treasury, green hand).

server-only draft.

Evidence: TW 63.1.1.79 avatar property schema (roots and field flags) and
common/property_define/avatar/{benefit,level_gift,fund,green_hand_task_opt,
beginner_treasury_reward}.py. Flag 10 is OWN_CLIENT|PERSISTENT, flag 8 is
PERSISTENT only. `beginner_treasury` has no TW root, so it is server-only and
never projected to the client. Only fields this branch writes are declared, so
an undeclared key is rejected rather than published.

Integration (main controller): merge ROOTS into sync/live.CATALOG, merge
BASE_FIELDS into its `base` children, merge BANK_EXTRA_FIELDS into
sync/gifts.py `silver_bank_data`, and call initialize() on login.
"""
from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

BENEFIT = 'benefit_data'
LEVEL_GIFT = 'level_gift'
FUND = 'fund'
TREASURY = 'beginner_treasury'
TREASURY_REWARD = 'beginner_treasury_reward'
LOGIN = 'login_reward'
GREEN_HAND = 'green_hand'
BANK = 'silver_bank_data'

OWN = PRIVATE | KEEP  # flag 10
HIDDEN = SERVER | KEEP  # server bookkeeping, never projected
NUMBER = Rule(int, OWN)
COUNTERS = Rule(dict, OWN, keys=(int,), item=NUMBER)
HIDDEN_NUMBER = Rule(int, HIDDEN)
HIDDEN_COUNTERS = Rule(dict, HIDDEN, keys=(int,), item=HIDDEN_NUMBER)

# benefit_data.level_gift_data (benefit.LevelGift): idx -> {'got': 0/1, 'idx': idx}.
GIFT_ENTRY = Rule(dict, OWN, children={'idx': NUMBER, 'got': NUMBER})

GREEN_TASK = Rule(dict, OWN, children={
    field: NUMBER for field in ('id', 'status', 'exec_progress')})
GREEN_STAGE = Rule(dict, OWN, children={
    'stage_id': NUMBER, 'stage_status': NUMBER,
    'task': Rule(dict, OWN, keys=(int,), item=GREEN_TASK),
})

ROOTS = {
    # avatar/benefit.py BenefitProp; the client reads level_gift_data[idx]['got'].
    BENEFIT: Rule(dict, OWN, children={
        'level_gift_data': Rule(dict, OWN, keys=(int,), item=GIFT_ENTRY),
    }),
    # avatar/level_gift.py LevelGiftData.level_free_gifts.
    LEVEL_GIFT: Rule(dict, OWN, children={'level_free_gifts': COUNTERS}),
    # avatar/fund.py FundProp: level fund, reset (login fund unlock) and login fund.
    FUND: Rule(dict, OWN, children={
        'fund_type': NUMBER, 'funds': COUNTERS, 'buy_time': NUMBER,
        'finish_time': COUNTERS, 'reset_fund': Rule(bool, OWN),
        'login_fund': Rule(bool, OWN), 'login_fund_day': NUMBER,
        'login_fund_day_time': NUMBER, 'login_fund_reward': COUNTERS,
        'login_fund_money': NUMBER, 'level_rewards': HIDDEN_COUNTERS,
        'login_rewards': HIDDEN_COUNTERS,
    }),
    # Local bookkeeping and the TW projection read by BeginnerTreasuryMain.
    TREASURY: Rule(dict, HIDDEN, children={
        'tasks': HIDDEN_COUNTERS, 'rewarded': HIDDEN_COUNTERS,
        'token_rewarded': HIDDEN_COUNTERS, 'integral': HIDDEN_NUMBER,
    }),
    TREASURY_REWARD: Rule(dict, OWN, children={
        'id_to_reward': COUNTERS, 'current_token': NUMBER, 'total_token': NUMBER,
        'token_reward': COUNTERS, 'qiyu_task_idx': COUNTERS,
    }),
    # GrowUpJHZL._init_listview:86, _refresh_tasklist:137, refresh_page:167.
    LOGIN: Rule(dict, OWN, children={'login_days': NUMBER, 'last_login_time': NUMBER}),
    GREEN_HAND: Rule(dict, OWN, children={
        'received': HIDDEN_COUNTERS, 'login_count': NUMBER,
        'task_stage': Rule(dict, OWN, keys=(int,), item=GREEN_STAGE),
        'all_finished_stages': Rule(list, OWN, item=NUMBER),
    }),
}

# Merged into sync/live.py `base` (TW flag 10: OWN_CLIENT|PERSISTENT).
BASE_FIELDS = {'welfare_reward': COUNTERS}

# Merged into sync/gifts.py `silver_bank_data` (TW flag 10 for the counters;
# `drawwith_lock` has no TW declaration and stays server-only).
BANK_EXTRA_FIELDS = {
    'day_exchanged': NUMBER,
    'ts_day_refresh': NUMBER,
    'day_exchanged_jy': NUMBER, 'ts_day_refresh_jy': NUMBER,
    'drawwith_lock': Rule(int, HIDDEN),
}

_EMPTY = {
    BENEFIT: dict(level_gift_data={}),
    LEVEL_GIFT: dict(level_free_gifts={}),
    FUND: dict(fund_type=0, funds={}, buy_time=0, finish_time={}, reset_fund=False,
               login_fund=False, login_fund_day=0, login_fund_day_time=0,
               login_fund_reward={}, login_fund_money=0, level_rewards={},
               login_rewards={}),
    TREASURY: dict(tasks={}, rewarded={}, token_rewarded={}, integral=0),
    GREEN_HAND: dict(received={}, task_stage={}, all_finished_stages=[], login_count=0),
    LOGIN: dict(login_days=0, last_login_time=0),
    TREASURY_REWARD: dict(id_to_reward={}, current_token=0, total_token=0,
                          token_reward={}, qiyu_task_idx={}),
}
_BANK_EMPTY = dict(day_exchanged=0, day_exchanged_jy=0, ts_day_refresh=0, drawwith_lock=0)


def _fill(current, defaults):
    for key, value in defaults.items():
        if key not in current:
            current[key] = type(value)()


def _merge_claims(left, right):
    """A claimed reward in either saved representation must remain claimed."""
    for key in left.keys() | right.keys():
        if left.get(key) or right.get(key):
            left[key] = right[key] = 1


def fund_state(data):
    """Restore both representations before the owner sees the first snapshot."""
    fund = data.setdefault(FUND, {})
    _fill(fund, _EMPTY[FUND])
    _merge_claims(fund['level_rewards'], fund['funds'])
    _merge_claims(fund['login_rewards'], fund['login_fund_reward'])
    return fund


def _bank_fields(data):
    bank = data.setdefault(BANK, {})
    _fill(bank, _BANK_EMPTY)
    # Early local saves shared a clock. Never overwrite a separate account stamp.
    bank.setdefault('ts_day_refresh_jy', bank['ts_day_refresh'])


def _gift_markers(data, tw):
    gifts = data[BENEFIT]['level_gift_data']
    free = data[LEVEL_GIFT]['level_free_gifts']
    for idx in tw.rows['level_gift_conf']:
        marker = gifts.setdefault(idx, {'idx': idx, 'got': 0})
        if marker['got'] == 1 or free.get(idx):
            marker['got'] = free[idx] = 1
        else:
            free.setdefault(idx, 0)


def project_treasury(data, tw):
    state = data[TREASURY]
    view = data.setdefault(TREASURY_REWARD, {})
    _fill(view, _EMPTY[TREASURY_REWARD])
    _merge_claims(state['rewarded'], view['id_to_reward'])
    _merge_claims(state['token_rewarded'], view['token_reward'])
    for idx in state['tasks']:
        if tw.rows['beginner_treasury_task'].get(idx, {}).get('adventure_trigger'):
            view['qiyu_task_idx'][idx] = 1
    # No token spending in this draft. Preserve a pre-existing balance difference.
    gained = max(0, state['integral'] - view['total_token'])
    view['current_token'] += gained
    view['total_token'] += gained


def initialize(data, tw=None, now=None):
    """Add missing roots and fields to a stored character without replacing values.

    With `tw`, every reviewed level_gift_conf tier gets a zero `got` marker so
    the client can list the free level gifts from benefit_data.
    """
    for root, defaults in _EMPTY.items():
        if root != FUND:
            _fill(data.setdefault(root, {}), defaults)
    fund_state(data)
    _fill(data.setdefault('base', {}), {'welfare_reward': {}})
    _bank_fields(data)
    if tw is not None:
        from hjyy.services import beginner_treasury, day_play

        _gift_markers(data, tw)
        state, view = data[TREASURY], data[TREASURY_REWARD]
        state['integral'] = max(state['integral'], view['total_token'])
        project_treasury(data, tw)
        # SERVER_DRAFT_POLICY: one actual login per Taipei game day. No offline days.
        login = data[LOGIN]
        login['login_days'] = max(login['login_days'], data[GREEN_HAND]['login_count'])
        last = login['last_login_time']
        if now is not None and (not last or day_play.game_day(tw, now) > day_play.game_day(tw, last)):
            login['login_days'] += 1
            login['last_login_time'] = int(now)
        data[GREEN_HAND]['login_count'] = login['login_days']
        beginner_treasury.refresh_green_hand(data, tw)


def prepare(data, tw, root):
    """Fill only the slice a handler is about to write (pre-merge safe)."""
    if root == 'base':
        _fill(data.setdefault('base', {}), {'welfare_reward': {}})
    elif root == BANK:
        _bank_fields(data)
    elif root in _EMPTY:
        _fill(data.setdefault(root, {}), _EMPTY[root])
        if root == BENEFIT:
            data.setdefault(LEVEL_GIFT, {}).setdefault('level_free_gifts', {})
            if tw is not None:
                _gift_markers(data, tw)

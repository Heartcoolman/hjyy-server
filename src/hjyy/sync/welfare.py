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
        'login_fund_money': NUMBER, 'level_rewards': COUNTERS,
        'login_rewards': COUNTERS,
    }),
    # No TW root exists: beginner_treasury_reward declares other field names,
    # the client reads no avatar root for this activity. Keep local bookkeeping.
    TREASURY: Rule(dict, HIDDEN, children={
        'tasks': HIDDEN_COUNTERS, 'rewarded': HIDDEN_COUNTERS,
        'token_rewarded': HIDDEN_COUNTERS, 'integral': HIDDEN_NUMBER,
    }),
    # avatar/green_hand_task_opt.py GreenHandTaskOpt; `received` is local and
    # sets the owner-visible root, so it uses the same flag-10 owner channel.
    GREEN_HAND: Rule(dict, OWN, children={'received': COUNTERS}),
}

# Merged into sync/live.py `base` (TW flag 10: OWN_CLIENT|PERSISTENT).
BASE_FIELDS = {'welfare_reward': COUNTERS}

# Merged into sync/gifts.py `silver_bank_data` (TW flag 10 for the counters;
# `drawwith_lock` has no TW declaration and stays server-only).
BANK_EXTRA_FIELDS = {
    'day_exchanged': NUMBER,
    'ts_day_refresh': NUMBER,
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
    GREEN_HAND: dict(received={}),
}
_BANK_EMPTY = dict(day_exchanged=0, ts_day_refresh=0, drawwith_lock=0)


def _fill(current, defaults):
    for key, value in defaults.items():
        if key not in current:
            current[key] = type(value)()


def _gift_markers(data, tw):
    gifts = data[BENEFIT]['level_gift_data']
    free = data[LEVEL_GIFT]['level_free_gifts']
    for idx in tw.rows['level_gift_conf']:
        gifts.setdefault(idx, {'idx': idx, 'got': 0})
        free.setdefault(idx, 0)


def initialize(data, tw=None, now=None):
    """Add missing roots and fields to a stored character without replacing values.

    With `tw`, every reviewed level_gift_conf tier gets a zero `got` marker so
    the client can list the free level gifts from benefit_data.
    """
    for root, defaults in _EMPTY.items():
        _fill(data.setdefault(root, {}), defaults)
    _fill(data.setdefault('base', {}), {'welfare_reward': {}})
    _fill(data.setdefault(BANK, {}), _BANK_EMPTY)
    if tw is not None:
        _gift_markers(data, tw)


def prepare(data, tw, root):
    """Fill only the slice a handler is about to write (pre-merge safe)."""
    if root == 'base':
        _fill(data.setdefault('base', {}), {'welfare_reward': {}})
    elif root == BANK:
        _fill(data.setdefault(BANK, {}), _BANK_EMPTY)
    elif root in _EMPTY:
        _fill(data.setdefault(root, {}), _EMPTY[root])
        if root == BENEFIT:
            data.setdefault(LEVEL_GIFT, {}).setdefault('level_free_gifts', {})
            if tw is not None:
                _gift_markers(data, tw)

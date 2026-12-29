"""TW avatar private roots used by the gift and balance screens. See docs/tw_gifts.md."""
from .avatar import KEEP, PRIVATE
from .mall import BIND, BIND_BAG, MALL, MALL_EXTRA_FIELDS
from . import replace_effects
from .schema import Rule
from .welfare import BANK, BANK_EXTRA_FIELDS

ONLINE = 'online_gift_data'
RED = 'hongbao'
OWN = PRIVATE | KEEP
NUMBER = Rule(int, OWN)
COUNTERS = Rule(dict, OWN, keys=(int,), item=NUMBER)

ROOTS = {
    replace_effects.ROOT: replace_effects.RULE,
    BIND: BIND_BAG,
    MALL: Rule(dict, OWN, children={'ts_gift_fetch': COUNTERS, **MALL_EXTRA_FIELDS}),
    ONLINE: Rule(dict, OWN, children={
        'ts_day_refresh': NUMBER, 'ts_last_cal': NUMBER,
        'online_time': NUMBER, 'fetched_gifts': COUNTERS,
    }),
    BANK: Rule(dict, OWN, children={
        **BANK_EXTRA_FIELDS,
        'principal': NUMBER, 'interest': NUMBER, 'principal_jy': NUMBER,
        'interest_jy': NUMBER, 'open_jieyuan_fund': Rule(bool, OWN),
    }),
    RED: Rule(dict, OWN, children={
        'hongbao_refresh_time': NUMBER, 'hongbao_current_get': COUNTERS,
        'hongbao_current_send': COUNTERS,
    }),
}

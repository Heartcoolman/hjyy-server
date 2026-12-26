"""TW avatar/__init__.py:648 and avatar/drug.py:21,23,28,30."""
from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

DATA, TIMERS = 'drug_data', 'recovery_timers'
COOLDOWNS = {13: 'food_hp_cd', 14: 'food_mp_cd', 15: 'drug_hp_cd', 16: 'drug_mp_cd'}
ROOTS = {
    DATA: Rule(dict, PRIVATE, children={key: Rule(int, PRIVATE) for key in COOLDOWNS.values()}),
    # Internal checkpoint only. A client sees remaining cooldown, never the schedule.
    TIMERS: Rule(dict, SERVER | KEEP, keys=(int,), item=Rule(
        dict, SERVER | KEEP, children={key: Rule(int, SERVER | KEEP)
                                      for key in ('No', 'start_ms', 'ticks')})),
}

"""SERVER_DRAFT_POLICY. Private level curves, server-only draft.

TW 63.1.1.79 common/reward_pack/reward_pack.py:1183–1246 looks up
reward_exp, reward_silver, reward_yueli and reward_money by (id, level).
None is in HD/bin_table/MANIFEST (MTableReader), data/manifest, MHexData
py2cpp or either split index, or the module index including spaces/s*.
Never install fallback tables or use these estimates for consumable boxes.
"""
from hjyy.sync.b1_bag_daily import LOCAL
from . import draft_policy, level_cap
from .tables import positive


def amount(config, field, curve, level):
    """None means unpaid. A missing realm or switch is always closed."""
    if (getattr(config, 'draft_kill_rewards', False) is not True or not positive(level)
            or level > level_cap.HARD_CAP or not positive(curve)):
        return None
    policy = draft_policy.load()['reward_curves']
    if not policy['enabled']:
        return None
    if field == 'exp_id' and 47201 <= curve <= 47225:
        rate = policy['exp_47201_per_level'] + (curve - 47201) * policy['exp_47201_to_47225_step']
    elif curve == 14120 and field in ('exp_id', 'silver_id', 'yueli_id'):
        rate = policy[field.removesuffix('_id') + '_14120_per_level']
    elif field == 'token_id' and curve == 58003:
        rate = policy['token_58003_per_level']
    else:
        return None
    value = level * rate
    return value if 0 < value < 2**31 else None


def grant_routine(state, tw, config, row):
    """Share the 05:00 ledger with boxes; count only EXP actually credited.

    reward_pack:1223–1230 uses add_richang_exp for these rows (no exp_mode).
    The realm seal and rebirth guard still apply. No draft XP goes into mail.
    """
    base = state['base']
    level = base['level']
    value = amount(config, 'exp_id', row.get('exp_id'), level)
    if value is None or row.get('exp_mode'):
        return None
    limit = tw.get('player_max_exp', level)['routine_exp_max_init'] + base.get('today_max_server_exp', 0)
    earned = state.get(LOCAL, {}).get('events', {}).get('today_richang_exp', 0)
    before = base['exp']
    level_cap.grant_exp_capped(tw, base, min(value, max(0, limit - earned)),
                               level_cap.realm_cap(tw, config))
    credited = base['exp'] - before
    if credited:
        state.setdefault(LOCAL, {}).setdefault('events', {})['today_richang_exp'] = earned + credited
    return credited

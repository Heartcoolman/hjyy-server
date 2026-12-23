"""Global world level seal. Pure helpers around tw_data experience tables."""
from .tables import TableError, positive


def cap_level(level: int, level_cap: int | None) -> int:
    """Return level bounded by level_cap when the seal is active."""
    if level_cap is not None and level > level_cap:
        return level_cap
    return level


def effective_level(state, level_cap: int | None) -> int:
    """Character level seen by level-gated checks (capped only when sealed)."""
    return cap_level(state['base']['level'], level_cap)


def exp_ceiling(tw, level_cap: int) -> int:
    """Largest exp whose level_for_exp is still level_cap."""
    if not positive(level_cap):
        raise TableError('player_exp_level', reason='invalid_level')
    try:
        return tw.level_start(level_cap + 1) - 1
    except TableError:
        row = tw.get('player_exp_level', level_cap)
        return row['total_need_exp'] - 1


def grant_exp_capped(tw, base, amount, level_cap=None):
    """Grant positive EXP while keeping level_for_exp(base['exp']) == base['level'].

    Without level_cap this delegates to tw.grant_exp. With a seal, exp never
    reaches level_start(level_cap + 1), so a character at or above the seal
    keeps level and exp consistent for growth.formula_inputs.
    """
    if not positive(amount):
        return base
    if base.get('rebirth_level', 0) > 0 and level_cap is not None:
        # Rebirth characters sit on a separate exp curve; leave untouched under seal.
        return base
    current_exp = base['exp']
    if tw.level_for_exp(current_exp) != base['level']:
        raise TableError('player_exp_level', reason='inconsistent_experience')
    # Exclusive table cap: the last total_need_exp is not a valid exp value.
    table_ceiling = tw.get('player_exp_level', len(tw.rows['player_exp_level']))['total_need_exp'] - 1
    ceiling = min(exp_ceiling(tw, level_cap), table_ceiling) if level_cap is not None else table_ceiling
    target = min(current_exp + amount, ceiling)
    if target < current_exp:
        # A character already above the seal never loses its saved exp.
        return base
    level = tw.level_for_exp(target)
    if level_cap is not None and base['level'] >= level_cap:
        base['exp'] = target
    else:
        base.update(level=level, exp=target)
    return base

"""帮派 rewards rows paid to a character and its guild. server-only draft.

Evidence (63.1.1.79):
* rewards[7004/7008] are tasks.reward_table_no of the guild ring tasks;
  rewards[230094/230102] are guild_sit_config[588].reward_id and
  sit_numeber_reward.
* common/consts/money_consts.py: MONEY2ATTR_NAME 1=black_coin, 2=silver,
  3=gold; TOKEN_TAG_ATTR_NAME_DICT 7=guild_dkp, 1255=guild_building_score.
  9 (guild_consts.GUILD_FOUND_TYPE) and 1254 (guild prosperity) are the guild's.
* property_define/avatar/guild.py: add_found keeps base.found within
  guild_level[level].fortune_storage_max, guild_add_token_by_type stores other
  tokens in guild_token[type].
* Item numbers above 10000000 are bound copies (day_play.split_bound).

Gaps: the gold_id/exp_id/silver_id curves are not in the archive, so only the
fixed columns are paid (loop_ratio scales the curve part only);
reward_limit_time windows are the 2020 events; buff_reward needs buffs this
server never grants; per-member contribution statistics are not recorded.
"""
from random import SystemRandom

from hjyy.storage import guild as store
from .day_play import Unsupported, grant as grant_items

RANDOM = SystemRandom()
PLAYER_TOKENS = {1: 'black_coin', 2: 'silver', 3: 'gold', 7: 'guild_dkp',
                 1255: 'guild_building_score'}
FUNDS, PROSPERITY = 9, 1254
_PAID = ('fixed_stuff', 'random_stuff_list', 'extra_reward_list', 'reward_level_limit',
         'gamescore', 'gold', 'silver')
# Metadata, the unarchived curve ids, and the event or buff pools listed above.
_SKIPPED = ('id', 'source_no', 'skip', 'is_random', 'if_xiayuanjijin', 'paomadeng_no',
            'paomadeng_stuff_no', 'gold_id', 'exp_id', 'silver_id', 'reward_limit_time',
            'reward_limit_time_reward', 'buff_reward',
            *(f'{name}_{n}' for name in ('extra_reward_list', 'reward_level_limit')
              for n in range(1, 6)))
_COLUMNS = frozenset(_PAID + _SKIPPED)


def roll(tw, reward_id, level, rng=RANDOM):
    """({item number, bound ones unchanged: count}, {token: amount}) of one row."""
    items, tokens = {}, {}
    _roll(tw, reward_id, level, rng, items, tokens, 0)
    return items, tokens


def _add(into, key, amount):
    if key and amount > 0:
        into[key] = into.get(key, 0) + amount


def _roll(tw, reward_id, level, rng, items, tokens, depth):
    row = tw.get('rewards', reward_id)
    if set(row) - _COLUMNS or depth > 1:
        raise Unsupported('unsupported_guild_reward')
    for number, *amounts in row.get('fixed_stuff', ()):
        _add(items, number, amounts[0] if len(amounts) == 1 else rng.randint(*amounts))
    for pool in row.get('random_stuff_list', ()):
        number, count, _ = rng.choices(pool, weights=[entry[2] for entry in pool])[0]
        _add(items, number, count)
    amounts = list(row.get('gamescore', ()))
    amounts += [(token, *row[key]) for token, key in ((3, 'gold'), (2, 'silver')) if key in row]
    for token, low, high in amounts:
        if token not in PLAYER_TOKENS and token not in (FUNDS, PROSPERITY):
            raise Unsupported('unsupported_guild_token')
        _add(tokens, token, rng.randint(low, high))
    for (low, high), extras in zip(row.get('reward_level_limit', ()),
                                   row.get('extra_reward_list', ()), strict=True):
        if low <= level <= high:
            for extra in extras:
                _roll(tw, extra, level, rng, items, tokens, depth + 1)


def can_bind(player):
    """Whether this character's bag schema keeps the bind flag."""
    bag = player.actor.properties.schema.children['normal_stuffs_data']
    return 'bind' in bag.item.children


def apply(state, tw, items, tokens, *, bound):
    """The character's share on a detached copy. A full bag raises FieldError."""
    if items:
        grant_items(state, tw, items, bound=bound)
    base = state['base']
    for token, amount in tokens.items():
        if token in PLAYER_TOKENS:
            field = PLAYER_TOKENS[token]
            base[field] = base.get(field, 0) + amount


def guild_commit(tw, pid, gid, tokens, *, score=0):
    """An extra_commit writing the guild's share in the character transaction."""
    def commit(db, entity, saved):
        member = store.membership(db, pid)
        if entity != pid or member is None or member[0] != gid:
            # Rolls the character grant back as well.
            raise Unsupported('guild_changed')
        level = store.guild(db, gid)['level']
        store.add_assets(db, gid, tokens.get(FUNDS, 0), tokens.get(PROSPERITY, 0), score,
                         tw.get('guild_level', level)['fortune_storage_max'])

    return commit

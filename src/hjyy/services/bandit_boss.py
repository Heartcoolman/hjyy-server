"""江湖匪患 for TW 63.1.1.79. server-only draft.

Client evidence:
- imp_bandit_boss.bandit_boss_do_event(event, e_c, data) passes data['data'] to
  bandit_boss_service.do_event. C2S: bandit_boss_get_current_state(),
  bandit_boss_get_boss_info(), bandit_boss_get_damage_info(boss_id).
- 'e_get_stage_info': {'stage'} (0 ready, 1 juniors, 2 senior), optional 'gameplay_no'.
- 'e_get_boss_info': the payload is the list; items hold boss_no, line, space_no,
  pos, status (0 peace, 1 fighting, 2 killed) and an optional space_id.
- 'e_get_damage_info': the payload is the list (bandit_boss_guild_rank reads each
  item's guild_name, percent 0..100 and damage).

Tables: bandit_boss_junior / _senior (boss, scene, spawn points), bandit_boss_config[1]
(lifetimes), monsters[no].HP_MAX, bandit_boss_reward. shuaxin_changjing_pos names trap
serials of the scene: those traps are annotated as wild-boss / bandit spawn points.
Item names tie reward rows 1 / 2 to the junior / senior chests, and
senior.rank_bangpai_member_reward = rows 4..6 to the three guild chests. The auction
row 3 names templates this archive does not have, so no auction is paid.

ScheduledBandits reads play_index[62] and boss_group. create_top_feishou=(28,1)
selects bandit_boss_rsenior[1], whose monster_no joins bandit_boss_senior.
PublicBosses snapshots the first team, dealers and awards in SQLite. The client
asks for the first team by entity id but damage percentages are per guild.
"""
from collections import Counter
from dataclasses import dataclass, field
import logging
import time
from uuid import uuid4

from . import mail
from .consumables import roll_reward
from .movement import movement_delivery
from .tables import TableError

LOG = logging.getLogger(__name__)

# consts/bandit_boss_consts
JUNIOR_READY, JUNIOR_ALREADY, SENIOR_ALREADY = 0, 1, 2
PEACE, FIGHTING, KILLED = 0, 1, 2
ERR_OK = 0
E_STAGE, E_BOSSES, E_DAMAGE = 'e_get_stage_info', 'e_get_boss_info', 'e_get_damage_info'
GAMEPLAY_NO = 1
JUNIOR_REWARD_ROW, SENIOR_REWARD_ROW = 1, 2
MAIL_TITLE = '江湖匪患獎勵'

SERVER_DRAFT_POLICY = {
    'rounds': 'Only the standalone manager opens on query. The live manager uses play_index[62].',
    'senior': 'the senior boss appears when every junior of the round is dead',
    'lines': 'one line',
    'personal_reward': 'every player who dealt damage gets the chest',
    'guild_reward': 'only members who dealt damage get the guild chest',
    'storage': 'PublicBosses persists the active round and rewards. The standalone manager is volatile.',
}


@dataclass(frozen=True, slots=True)
class Dealer:
    nickname: str
    damage: int
    guild: tuple | None  # (guild id, guild name)


@dataclass(slots=True)
class Boss:
    no: int
    senior: bool
    space_no: int
    pos: tuple
    hp_max: int
    hp: int
    dealers: dict = field(default_factory=dict)  # character id -> Dealer

    @property
    def status(self):
        if not self.hp:
            return KILLED
        return FIGHTING if self.dealers else PEACE


@dataclass(frozen=True, slots=True)
class Kill:
    key: str
    boss_no: int
    awards: tuple  # (character id, bandit_boss_reward row)


def _spawn(tw, no, row, senior, index):
    """index spreads the bosses that share one scene over its spawn points."""
    points = row['shuaxin_changjing_pos']
    point = tw.get(f'spaces.s{row["shuaxin_scene"]}.trap', points[index % len(points)])
    hp = int(tw.get('monsters', no)['HP_MAX'])
    return Boss(no, senior, row['shuaxin_scene'], tuple(point['position']), hp, hp)


class BanditBoss:
    def __init__(self, tw, clock=time.time):
        self.tw, self.clock = tw, clock
        self.round_id, self.stage = '', JUNIOR_READY
        self.bosses = {}
        self.opens_at = self.ends_at = 0.0

    def _config(self):
        return self.tw.get('bandit_boss_config', GAMEPLAY_NO)

    def _start(self, stage, table, lifetime, now):
        config = self._config()
        rows = self.tw.rows[table]
        if stage == SENIOR_ALREADY:
            scene, index = config['create_top_feishou']
            senior = self.tw.get('bandit_boss_rsenior', index)
            no = senior['monster_no']
            if senior['shuaxin_scene'] != scene or rows.get(no) != senior:
                raise TableError(table, no, reason='senior_spawn_mismatch')
            rows = {no: senior}
        self.stage, self.ends_at = stage, now + config[lifetime]
        placed = Counter()
        for no, row in rows.items():
            scene = row['shuaxin_scene']
            self.bosses[no] = _spawn(self.tw, no, row, stage == SENIOR_ALREADY, placed[scene])
            placed[scene] += 1

    def _close(self, now):
        self.stage, self.bosses = JUNIOR_READY, {}
        self.opens_at = now + self._config()['max_life_time']

    def refresh(self):
        """Apply expiry and opening. Returns the current stage."""
        now = self.clock()
        if self.stage != JUNIOR_READY and now >= self.ends_at:
            self._close(now)
        if self.stage == JUNIOR_READY and now >= self.opens_at:
            self.round_id, self.bosses = uuid4().hex, {}
            self._start(JUNIOR_ALREADY, 'bandit_boss_junior', 'max_life_time', now)
        return self.stage

    def boss_infos(self):
        self.refresh()
        return [{'boss_no': boss.no, 'line': 1, 'space_no': boss.space_no,
                 'pos': list(boss.pos), 'status': boss.status}
                for boss in self.bosses.values()]

    def _guild_rank(self, boss):
        totals = {}
        for dealer in boss.dealers.values():
            if dealer.guild is not None:
                gid, name = dealer.guild
                previous = totals.get(gid, (name, 0))[1]
                totals[gid] = name, previous + dealer.damage
        return sorted(totals.items(), key=lambda item: -item[1][1])

    def damage_rank(self, boss_no=None):
        """Never return the senior ranking for a stale junior id."""
        self.refresh()
        boss = self.bosses.get(boss_no) if boss_no is not None else next(
            (b for b in self.bosses.values() if b.senior), None)
        if boss is None:
            return []
        return [{'guild_name': name, 'percent': damage * 100 / boss.hp_max, 'damage': damage}
                for _, (name, damage) in self._guild_rank(boss)]

    def record_damage(self, boss_no, player_id, nickname, dmg, guild=None):
        """Credit damage to a living boss. Returns a Kill when this hit ends it.

        Only the health actually removed counts. The caller pays the Kill with
        settle_kill once no character lock is held.
        """
        self.refresh()
        boss = self.bosses.get(boss_no)
        if (boss is None or not boss.hp or type(dmg) is not int or dmg <= 0
                or type(player_id) is not bytes):
            return None
        dmg = min(dmg, boss.hp)
        boss.hp -= dmg
        previous = boss.dealers.get(player_id)
        boss.dealers[player_id] = Dealer(nickname, dmg + (previous.damage if previous else 0),
                                         guild)
        if boss.hp:
            return None
        kill = Kill(f'{self.round_id}:{boss_no}', boss_no, self._awards(boss))
        now = self.clock()
        if boss.senior:
            self._close(now)
        elif not any(b.hp for b in self.bosses.values()):
            self.bosses = {}
            self._start(SENIOR_ALREADY, 'bandit_boss_senior', 'max_life_time_senior', now)
        return kill

    def _awards(self, boss):
        row = SENIOR_REWARD_ROW if boss.senior else JUNIOR_REWARD_ROW
        awards = [(player_id, row) for player_id in boss.dealers]
        if boss.senior:
            rows = self.tw.get('bandit_boss_senior', boss.no)['rank_bangpai_member_reward']
            for (gid, _), guild_row in zip(self._guild_rank(boss), rows):
                awards += [(player_id, guild_row) for player_id, dealer in boss.dealers.items()
                           if dealer.guild is not None and dealer.guild[0] == gid]
        return tuple(awards)


def manager_for(world):
    manager = getattr(world, 'bandit_boss', None)
    if manager is None:
        manager = world.bandit_boss = BanditBoss(world.tw)
    return manager


async def settle_kill(world, kill):
    """Mail a kill's chests. Idempotent per kill, row and character.

    Call without any character lock: mail delivery takes the recipient's.
    """
    tw, sent = world.tw, 0
    for player_id, row_no in kill.awards:
        reward_no, = tw.get('bandit_boss_reward', row_no)['reward_no']
        try:
            await mail.send_mail(
                world.app, player_id, title=MAIL_TITLE, content='擊敗匪患首領的獎勵。',
                reward=roll_reward(tw, tw.get('rewards', reward_no), 1), source='bandit_boss',
                idempotency_key=f'bandit:{kill.key}:{row_no}:{player_id.hex()}')
            sent += 1
        except Exception as exc:  # One bad recipient must not cost the others.
            LOG.warning('Bandit boss %s reward failed: %s', kill.boss_no, exc)
            world.app.gaps.error(exc, None)
    return sent


async def request(world, player, name, args):
    """One C2S query. Caller holds player.lock."""
    manager = manager_for(world)
    if name == 'bandit_boss_get_current_state':
        event, payload = E_STAGE, {'stage': manager.refresh(), 'gameplay_no': GAMEPLAY_NO}
    elif name == 'bandit_boss_get_boss_info':
        event, payload = E_BOSSES, manager.boss_infos()
    else:
        event, payload = E_DAMAGE, manager.damage_rank(args[0] if type(args[0]) is int else None)
    async with movement_delivery(player.session):
        await player.session.reply('bandit_boss_do_event', event, ERR_OK, {'data': payload})

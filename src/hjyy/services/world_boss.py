"""世界首领 for TW 63.1.1.79. server-only draft.

Client evidence:
- imp_world_boss.worldboss_change_state(data): the service keeps data['delta_time'] as
  notice_time, and the rank panels take notice_time + tip_time as the start of the fight
  and + during_time as its end. So it is the epoch second the notice period starts.
- worldboss_sync_score_and_rank(self_score, personal_ranks, team_rank, guild_rank,
  guild_score, total_damage, dead_times): own rank is the first personal entry whose
  'pid' contains main_player_id; team and guild entries are {'ud': {'nickname'}, 'score'}.
- worldboss_broadcast_boss_id(id) / _boss_pos(reservation serial); worldboss_boss_killed()
  says the rewards arrive by mail.
- new_map_boss_auction_service sends world_boss_auction_bid(eid, price, count, money_type)
  to buy at the shown price, reads world_boss.auction_allowed / auction_deadline, and is
  answered through auction_rpc_event(err, {'event': 1, 'data': {'auction'}}) with a flag
  starting 'world_boss_'.

Tables: world_boss (row key is the scene; begin_time, tip_time, during_time, boss_pos),
spaces.s5.reservation[1] -> monsters[81052] -> proto_monsters[23104].
formula_monster target 833 uses monster_attrs[level], prototype, template and
MO_X4_HP_MAX. world_boss[5].rate_mode=3 has no resolved coefficient table.
monsters.skill_list + skill_cd_list and ai_SM=2022_shijie_boss_fsm name the
skills, not their scripted rotation. _mob uses _attack (311544, hit 31154401).

play_index[7].gameplay_reward, world_boss_auction / _auction_misc,
worldboss_xbb_config[1].

The listing query get_auction_bid_with_flag('world_boss_') is answered by imp_gifts
using auction_entries() after restoration of the shared state.
"""
from dataclasses import dataclass
from datetime import datetime
import logging
import random
import time

from hjyy.protocol.entity_id import new_id
from hjyy.sync.live import FieldError
from hjyy.sync.p7_pve import ROOT
from hjyy.sync.schema import View
from . import battle_math, mail, trade
from .day_play import TZ
from .movement import movement_delivery
from .tables import TableError
from .piaomiaolu import announce_mail, post_mail

LOG = logging.getLogger(__name__)

# common/consts/world_boss_consts
BEFORE_NOTICE, BEFORE_BEGIN, DURING, END, TOTAL_END = 1, 2, 3, 4, 5
TYPE_NORMAL = 1
# new_map_const ERR_C_WORLD_BOSS_AUCTION_*
ERR_OK = 0
MONEY_NOT_ENOUGH, EXCEEDED_LIMIT, NO_QUALIFIED = 304030, 304033, 304035
AUCTION_END, PRICE_CHANGED, SOLD_OUT = 304036, 304037, 304038
EVENT_BID = 1  # auction_consts
FLAG = 'world_boss_'
PLAY_INDEX = 7
XBB_GIFT = 500135  # 玩具大礼包, one of worldboss_xbb_config.stuff_id

SERVER_DRAFT_POLICY = {
    'boss_health': 'Use the uncorrected 64-bit formula until the server rate_mode table is known.',
    'spawn': 'PublicBosses supplies actual HP loss and persists the shared encounter and lots.',
    'kill_reward': 'one of each play_index[7].gameplay_reward item per damage dealer, once a day',
    'auction': 'a kill opens total_item lots of one piece at the table starting price, '
               'for end_time seconds, to the damage dealers',
    'auction_bid': 'the first buyer at the shown price wins; no outbidding or dividends',
    'xbb': 'one 玩具大礼包 per character per day',
    'ranking': 'no team ranking; ranks are pushed only when the client asks',
    'storage': 'The standalone manager is in memory. PublicBosses snapshots it in SQLite.',
}


@dataclass(slots=True)
class Dealer:
    nickname: str
    damage: int = 0
    guild: tuple | None = None  # (guild id, guild name)


@dataclass(slots=True)
class Lot:
    eid: str
    serial_id: int
    item: int
    money_type: int
    price: int
    left: int = 1

    def entry(self):
        return {'id': self.eid, 'flag': FLAG, 'serial_id': self.serial_id, 'price': self.price,
                'money_type': self.money_type, 'count': self.left}


def _owner(player, name):
    return player.actor.properties.snapshot_root(name, View.OWNER)


def _guild(player):
    if not player.actor.properties.has_root('guild'):
        return None
    guild = _owner(player, 'guild')
    return (guild['gid'], guild['name']) if guild.get('gid') else None


def base_health(tw, number):
    """Same unadjusted formula as timed _mob, without the ordinary 32-bit cap."""
    row = tw.get('monsters', number)
    inputs = dict(sys_d_name='monsters', monster_id=number, monster_level=row['level'],
                  MO_X4_HP_MAX=1)
    maximum = int(battle_math.evaluate(tw, 'monster', ('HP_MAX',), inputs)['HP_MAX'])
    if not 0 < maximum < 2**63:
        raise TableError('monsters', number, 'HP_MAX', 'invalid_health')
    return maximum


class WorldBoss:
    def __init__(self, tw, clock=time.time):
        self.tw, self.clock = tw, clock
        rows = tw.rows['world_boss']
        self.space_no = min((no for no, row in rows.items() if row['boss_type'] == TYPE_NORMAL),
                            key=lambda no: rows[no]['begin_time'])
        self.row = rows[self.space_no]
        self.boss_pos = self.row['boss_pos'][0]
        spawn = tw.get(f'spaces.s{self.space_no}.reservation', self.boss_pos)
        self.boss_no = spawn['monsters_No'][0]
        self.day = None

    def set_day(self, day):
        self.day = day
        hour, minute = self.row['begin_time']
        self.begin_ts = int(datetime.combine(day, datetime.min.time(), TZ).replace(
            hour=hour, minute=minute).timestamp())

    def _roll(self):
        """Start a fresh event only on a later local day. Returns now."""
        now = self.clock()
        local = datetime.fromtimestamp(now, TZ)
        if self.day is None or local.date() > self.day:
            self.set_day(local.date())
            self.hp = self.hp_max = base_health(self.tw, self.boss_no)
            self.boss_id = new_id()
            self.killed_at = None
            self.dealers, self.lots, self.notified = {}, {}, set()
            self.auction_ends = 0
        elif local.date() == self.day and self.killed_at is None and 0 < self.hp < self.hp_max:
            # Legacy PublicBosses snapshots stored HP and credited losses but
            # no maximum. Rebase an unfinished legacy fight exactly once.
            old = int(self.tw.get('monsters', self.boss_no)['HP_MAX'])
            if self.hp <= old and self.hp + sum(d.damage for d in self.dealers.values()) == old:
                self.hp += self.hp_max - old
        return now

    @property
    def notice_ts(self):
        return self.begin_ts - self.row['tip_time']

    def state(self):
        now = self._roll()
        if now < self.notice_ts:
            return BEFORE_NOTICE
        over = self.begin_ts + self.row['during_time']
        if self.killed_at is None and now < over:
            return BEFORE_BEGIN if now < self.begin_ts else DURING
        ended = over if self.killed_at is None else self.killed_at
        return END if now < ended + self.row['UI_destroy_time'] else TOTAL_END

    # -- damage and settlement ------------------------------------------------

    def record_hit(self, player, dmg):
        """Credit one hit while the fight is on. True when this hit kills the boss.

        The caller then runs settle_kill once it holds no character lock.
        """
        if self.state() != DURING or type(dmg) is not int or dmg <= 0 or not self.hp:
            return False
        cid = player.session.char.id
        dealer = self.dealers.get(cid)
        if dealer is None:
            dealer = self.dealers[cid] = Dealer(_owner(player, 'base')['nickname'])
        dealer.guild = _guild(player)
        dmg = min(dmg, self.hp)
        dealer.damage += dmg
        self.hp -= dmg
        if self.hp:
            return False
        self._open_auction(int(self.clock()))
        return True

    def _open_auction(self, now):
        misc = self.tw.get('world_boss_auction_misc', 1)
        rows = self.tw.rows['world_boss_auction']
        self.killed_at, self.auction_ends = now, now + misc['end_time']
        for serial in random.Random(self.day.toordinal()).sample(sorted(rows), misc['total_item']):
            money_type, price = rows[serial]['starting_price']
            eid = new_id().hex()
            self.lots[eid] = Lot(eid, serial, rows[serial]['item'], money_type, price)

    async def settle_kill(self, world):
        """Mail the kill reward and tell online dealers. Safe to repeat.

        Call without any character lock: mail delivery takes the recipient's.
        Returns how many dealers have their reward.
        """
        self._roll()
        if self.killed_at is None:
            return 0
        day, dealers = self.day, list(self.dealers)
        items = self.tw.get('play_index', PLAY_INDEX)['gameplay_reward']
        reward = {'stuffs': [[number, 1] for number in items]}
        paid = 0
        for cid in dealers:
            try:
                await mail.send_mail(
                    world.app, cid, title='世界首領獎勵', content='參與擊退世界首領的獎勵。',
                    reward=reward, source='world_boss',
                    idempotency_key=f'worldboss:{day}:{cid.hex()}')
                paid += 1
                await self._announce_kill(world, cid)
            except Exception as exc:  # One bad recipient must not cost the others.
                LOG.warning('World boss reward failed: %s', exc)
                world.app.gaps.error(exc, None)
        return paid

    async def _announce_kill(self, world, cid):
        for player in list(world.players.values()):
            if player.session.char.id == cid and cid not in self.notified:
                async with player.lock:
                    async with movement_delivery(player.session):
                        await player.session.reply('worldboss_boss_killed')
                self.notified.add(cid)

    # -- queries ----------------------------------------------------------------

    def ranks(self, world, cid):
        """Arguments of worldboss_sync_score_and_rank for one character."""
        ordered = sorted(self.dealers.items(), key=lambda item: -item[1].damage)
        personal = [{'pid': [world.app.codec.wire(pid)], 'ud': {'nickname': dealer.nickname},
                     'score': dealer.damage} for pid, dealer in ordered[:self.row['top_num']]]
        guilds = {}
        for _, dealer in ordered:
            if dealer.guild is not None:
                gid, name = dealer.guild
                guilds[gid] = name, guilds.get(gid, (name, 0))[1] + dealer.damage
        ranked = sorted(guilds.values(), key=lambda item: -item[1])[:self.row['top_num']]
        own = self.dealers.get(cid)
        own_guild = 0
        if own is not None and own.guild is not None:
            own_guild = guilds[own.guild[0]][1]
        return (own.damage if own else 0, personal, [],
                [{'ud': {'nickname': name}, 'score': score} for name, score in ranked],
                own_guild, sum(d.damage for d in self.dealers.values()), 0)

    async def _sync_root(self, world, player, state):
        """Publish the fields the client reads from its own world_boss property."""
        if not player.actor.properties.has_root(ROOT):
            return  # The root is not wired into the live schema yet.
        cid = player.session.char.id
        own = self.dealers.get(cid)
        fighting = state == DURING
        values = {'state': state, 'boss_id': world.app.codec.wire(self.boss_id) if fighting else b'',
                  'boss_pos': self.boss_pos if fighting else 0,
                  'auction_allowed': bool(self.lots) and own is not None,
                  'auction_deadline': self.auction_ends if own is not None else 0,
                  'score': own.damage if own else 0}
        current = _owner(player, ROOT)
        if all(current.get(name) == value for name, value in values.items()):
            return
        operation = f'world_boss:sync:{new_id().hex()}'

        def mutate(data):
            data[ROOT].update(values)
            return operation.encode()

        receipt = await world.change_locked(player, operation, mutate)
        await world.app.db.delivered(receipt)
        async with movement_delivery(player.session):
            await world.flush_owner(player)

    async def fetch_boss_info(self, world, player):
        """Caller holds player.lock."""
        session, state = player.session, self.state()
        await self._sync_root(world, player, state)
        async with movement_delivery(session):
            await session.reply('worldboss_change_state',
                                {'state': state, 'delta_time': self.notice_ts})
            if state == DURING:
                await session.reply('worldboss_broadcast_boss_id',
                                    world.app.codec.wire(self.boss_id))
                await session.reply('worldboss_broadcast_boss_pos', self.boss_pos)
                await session.reply('worldboss_sync_score_and_rank',
                                    *self.ranks(world, session.char.id))

    async def interact_xbb(self, world, player):
        """Daily NPC gift. The dated operation key makes it once per character per day."""
        config = self.tw.get('worldboss_xbb_config', 1)
        if XBB_GIFT not in config['stuff_id']:
            raise ValueError('xbb gift is not in the table')
        self._roll()
        operation = f'world_boss:xbb:{self.day}'
        granted = []

        def mutate(state):
            mail.apply_reward(world, state, {'stuffs': [[XBB_GIFT, 1]]})
            granted.append(True)
            return operation.encode()

        try:
            receipt = await world.change_locked(player, operation, mutate)
        except FieldError as exc:
            if exc.reason not in ('bag_full', 'over_limit'):
                raise
            return _gap(player.session, 'rpc_world_boss_xbb_interact_with_npc', exc.reason)
        await world.app.db.delivered(receipt)
        if not granted:
            return _gap(player.session, 'rpc_world_boss_xbb_interact_with_npc', 'already_claimed')
        async with movement_delivery(player.session):
            await world.flush_owner(player)

    # -- auction ----------------------------------------------------------------

    def auction_entries(self):
        now = self._roll()
        if now >= self.auction_ends or not self.killed_at or now < self.killed_at:
            return []
        return [lot.entry() for lot in self.lots.values() if lot.left]

    def bid_error(self, cid, lot, price, count, money_type):
        now = self._roll()
        if not self.killed_at or not self.killed_at <= now < self.auction_ends or lot is None:
            return AUCTION_END
        if cid not in self.dealers:
            return NO_QUALIFIED
        if not lot.left:
            return SOLD_OUT
        if type(count) is not int or not 1 <= count <= lot.left:
            return EXCEEDED_LIMIT
        if price != lot.price or money_type != lot.money_type:
            return PRICE_CHANGED
        return ERR_OK

    async def bid(self, world, player, eid, price, count, money_type):
        """Buy a lot at its shown price. The piece arrives by mail. Caller holds player.lock."""
        session, cid = player.session, player.session.char.id
        if type(eid) is bytes:
            eid = eid.decode('ascii', 'replace')
        self._roll()
        lot = self.lots.get(eid) if type(eid) is str else None
        code = self.bid_error(cid, lot, price, count, money_type)
        if code != ERR_OK:
            return await _bid_reply(session, code)
        lot.left -= count  # Reserved before the first await, so nobody buys it twice.
        operation = f'world_boss:bid:{lot.eid}:{lot.left}'
        sent = []

        def mutate(state):
            trade.debit(state, lot.money_type, lot.price * count)
            sent.append(mail.prepare_record(
                world.tw, cid, title='首領拍賣', content='競拍成功，物品請查收。',
                reward={'stuffs': [[lot.item, count]]}, source='world_boss',
                idempotency_key=operation))
            return operation.encode()

        def extra(db, entity, saved):
            post_mail(db, sent[-1])

        try:
            receipt = await world.change_locked(player, operation, mutate, extra_commit=extra)
        except trade.Refused:
            lot.left += count
            return await _bid_reply(session, MONEY_NOT_ENOUGH)
        except BaseException:
            lot.left += count
            raise
        await world.app.db.delivered(receipt)
        if not sent:  # This order was already committed; the piece stays sold.
            return await _bid_reply(session, SOLD_OUT)
        async with movement_delivery(session):
            await world.flush_owner(player)
            await announce_mail(world, session, sent[-1])
        await _bid_reply(session, ERR_OK, {'auction': lot.entry()})


async def _bid_reply(session, code, data=None):
    async with movement_delivery(session):
        await session.reply('auction_rpc_event', code, {'event': EVENT_BID, 'data': data or {}})


def _gap(session, name, reason):
    session.app.gaps.record('world_boss', name, reason, session=session)


def manager_for(world):
    manager = getattr(world, 'world_boss', None)
    if manager is None:
        manager = world.world_boss = WorldBoss(world.tw)
    return manager


async def request(world, player, name, args):
    """One C2S request. Caller holds player.lock."""
    manager = manager_for(world)
    if name == 'rpc_world_boss_fetch_boss_info':
        await manager.fetch_boss_info(world, player)
    elif name == 'rpc_world_boss_xbb_interact_with_npc':
        await manager.interact_xbb(world, player)
    else:
        await manager.bid(world, player, *args)

"""Local world runtime. One event-loop owner per character, a snapshot per viewer."""
import asyncio
from dataclasses import dataclass, field, replace
from itertools import count
import math
import time

from hjyy.entities.base import Entity
from hjyy.protocol.area_props import assignments
from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE, LIVE_VERSION, NPC, FieldError, defaults, validate_live
from hjyy.sync.schema import View
from hjyy.sync.snapshot import creation_props
from hjyy.sync.store import Conflict
from .airborne import Airborne
from .chat import Chat, TariffRejected
from .movement import Limits, MoveError, Travel, movement_delivery
from .tables import Tables, TableError
from .tw_data import TwData
from .task_items import BAG, TaskItems
from .visibility import Actor, Stationary, Visibility
from .visits import Visits
from .wardrobe import Wardrobe


@dataclass(slots=True)
class Player:
    session: object
    view: Visibility
    travel: Travel | None = None
    arrival_deadline: float = 0.0
    return_unconfirmed: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    task: asyncio.Task | None = None
    air: Airborne = field(default_factory=Airborne)

    @property
    def actor(self):
        return self.view.owner.actor

    @property
    def pending(self):
        return bool(self.arrival_deadline) or self.return_unconfirmed


class World:
    def __init__(self, app):
        self.app = app
        self.players = {}
        self.npcs = {}
        self._automatic = set()
        self.epochs = count(1)
        self.visits = Visits(self)
        self.chat = Chat()
        self.tables = None
        self._wardrobe = None
        self.reload_tables()

    @property
    def wardrobe(self):
        """Only simulator sessions and explicit training commands need these fixtures."""
        if self._wardrobe is None:
            self._wardrobe = Wardrobe.load(tables=self.tables)
        return self._wardrobe

    def reload_tables(self):
        tables = Tables.load(self.app.config.world_table)
        tw = TwData.load(index=self.app.config.table_index)
        tables = replace(tables, schools=tw.schools())
        wardrobe = Wardrobe.load(tables=tables) if self._wardrobe is not None else None
        if self.app.space.occupants and self.tables and self._wardrobe != wardrobe:
            raise TableError('items', reason='players_in_scene')
        scene = tables.get('scenes', self.app.space.number)
        config = replace(self.app.config, spawn=scene['spawn'], yaw=scene['yaw'])
        tariff = tw.chat_price(tables.get('world_chat', 1)) if config.chat_tariff else None
        task_items = TaskItems.load(tw) if config.catalog_items else None
        if self.app.space.occupants and self.tables and (
                tariff != self.chat_tariff or tables.schools != self.tables.schools
                or task_items and (task_items.slots != self.task_items.slots
                                   or tw.rows.get('task_stuffs') != self.tw.rows.get('task_stuffs'))):
            raise TableError('facts', reason='players_in_scene')
        limits = None
        if config.travel_checks:
            limits = Limits.from_row(tables.get('movement', scene['id']))
            if self.app.space.occupants and limits != self.limits:
                raise TableError('movement', scene['id'], reason='players_in_scene')
            if (self.app.space.occupants and self.tables
                    and self.visits.routes(self.tables) != self.visits.routes(tables)):
                raise TableError('visits', reason='players_in_scene')
        # A table row can turn an automatic spawn off or replace it. A manual
        # placement belongs to the console until explicitly removed.
        planned = {}
        automatic = set()
        for key, actor in self.npcs.items():
            if key in self._automatic:
                continue
            row = tables.get('placements', key)
            if row != self.tables.get('placements', key):
                raise TableError('placements', key, reason='remove_before_reload')
            planned[key] = actor
        for row in tables.placements(scene['id']):
            key = row['id']
            if key in planned:
                continue
            automatic.add(key)
            if key in self._automatic and row == self.tables.get('placements', key):
                planned[key] = self.npcs[key]
            else:
                planned[key] = self._npc(tables, row, None)
        self.app.config, self.tables, self.scene, self.npcs = config, tables, scene, planned
        self.tw, self.chat_tariff = tw, tariff
        self.task_items = task_items
        self.limits = limits
        self._wardrobe = wardrobe
        self._automatic = automatic

    def _npc(self, tables, row, anchor):
        if row['scene'] != self.app.space.number or row['source'] != 'server':
            raise TableError('placements', row['id'], 'source', 'not_owned_here')
        template = tables.get('npcs', row['npc'])
        position, yaw = row['position'], row['yaw']
        if anchor is not None:
            # Temporary lab placement. The source table is never edited.
            x, y, z, heading = anchor.pose
            position = (x + 3.5*math.sin(heading), y, z + 3.5*math.cos(heading))
            yaw = (heading + math.pi) % (2*math.pi)
        entity = self.app.entity(template['kind'], new_id())
        data = {'No': template['id'], 'serial_id': row['serial'], 'base': {'GraphParameters': {}}}
        state = Properties(entity.guid, NPC, LIVE_VERSION, data)
        return Actor(entity, state, Stationary(position, yaw), row['id'], template['id'])

    def spawn(self, placement, anchor=None):
        row = self.tables.get('placements', placement)
        if placement in self.npcs:
            return self.npcs[placement]
        actor = self._npc(self.tables, row, anchor)
        self.npcs[placement] = actor
        return actor

    def remove(self, placement):
        self._automatic.discard(placement)
        return self.npcs.pop(placement, None)

    async def prepare(self, session, char, avatar):
        if self.limits:
            if char.spaceno != self.scene['id']:
                raise MoveError('wrong_scene')
            self.limits.destination(char.position, char.yaw)
        actions = self.tables.rows.get('actions', {}).get(char.spaceno) if self.limits else None
        data = defaults(char, avatar.guid, self.app.config.server_id,
                        stamina=actions['stamina'] if actions else None)
        try:
            restore = self.wardrobe.restore if session.is_simulator else None
            state = await self.app.db.load_properties(char.id, avatar.guid, LIVE, LIVE_VERSION,
                                                      data, post_restore=restore)
        except Conflict as exc:
            raise FieldError((), 'storage_conflict') from exc
        restored = state.snapshot(View.OWNER)
        validate_live(restored)
        self._validate_task_items(restored)
        if not session.is_simulator and ('wardrobe' in restored or restored['normal_stuffs_data']):
            raise FieldError(('wardrobe',), 'simulator_only')
        if restored['base']['level'] != char.level:
            raise FieldError(('base', 'level'), 'storage_conflict')
        epoch = next(self.epochs)
        owner = state.join(session.session_id, epoch, avatar.guid)
        delivery = state.prepare(owner)
        peer = Entity('Avatar', avatar.wire_id, avatar.guid)
        actor = Actor(peer, state, char)
        view = Visibility(session, epoch, actor, owner)
        props = creation_props(state, delivery, position=actor.transform())
        # Opaque appearance is attached only to the verified owner's login.
        props.props.extend(assignments({'appearance': char.appearance}))
        travel = Travel.start(self.limits, time.monotonic()) if self.limits else None
        return Player(session, view, travel), delivery, props

    async def relocate(self, player, args):
        """Local console only. Ordinary movement uses the same lock and scene."""
        actor, session = player.actor, player.session
        async with player.lock:
            if (self.players.get(actor.guid) is not player or session.state != 'IN_GAME'
                    or actor is not player.actor):
                raise MoveError('expired_player')
            if player.pending:
                raise MoveError('awaiting_arrival')
            scene_id = actor.body.spaceno
            if len(args) == 1:
                xyz, yaw = self.tables.marker(scene_id, args[0])
            elif len(args) in (3, 4) and player.travel:
                try:
                    xyz = tuple(map(float, args[:3]))
                    yaw = float(args[3]) if len(args) == 4 else actor.body.yaw
                except ValueError as exc:
                    raise MoveError('invalid_coordinates') from exc
            else:
                raise MoveError('invalid_destination')
            if player.travel:
                player.travel.limits.destination(xyz, yaw)
            async with movement_delivery(session, reversible=True):
                await session.reply('on_transform_updated', list(map(float, xyz)), float(yaw))
            if self.players.get(actor.guid) is not player or session.state != 'IN_GAME':
                raise MoveError('expired_player')
            now = time.monotonic()
            player.air.cancel(player, now)
            actor.activity.finish(cancelled=True)
            actor.body.position, actor.body.yaw = xyz, yaw
            actor.stop_run(now, landing=True)
            if player.travel:
                player.travel.relocate(now)
            session.log('protocol', event='local_relocation', scene=scene_id,
                        position=xyz, yaw=yaw, source='marker' if len(args) == 1 else 'coordinates')
            return dict(map=scene_id, position=xyz, yaw=yaw)

    def activate(self, player):
        key = player.actor.guid
        self.chat.remember(player.session.char.id)
        self.players[key] = player
        player.task = asyncio.create_task(self._watch(player), name=f'world-view-{key}')

    def candidates(self, scene_id=None, *, simulator=None):
        scene_id = self.scene['id'] if scene_id is None else scene_id
        result = ({npc.guid: npc for npc in self.npcs.values()}
                  if scene_id == self.scene['id'] else {})
        if self.app.config.share_avatars:
            result.update({key: p.actor for key, p in self.players.items()
                           if not p.pending and p.actor.body.spaceno == scene_id
                           and (simulator is not False or not p.actor.properties.has_root('wardrobe'))})
        return result

    async def _watch(self, player):
        session = player.session
        try:
            while session.state == 'IN_GAME':
                async with player.lock, asyncio.timeout(5):
                    now = time.monotonic()
                    await player.air.tick(player, now)
                    player.actor.activity.tick(now)
                    if player.arrival_deadline and now >= player.arrival_deadline:
                        await self.visits.failed(player, 'arrival_timeout')
                    if not player.pending:
                        number = player.actor.body.spaceno
                        scene = self.tables.get('scenes', number)
                        candidates = self.candidates(number, simulator=session.is_simulator)
                        await player.view.flush(candidates, scene)
                await asyncio.sleep(self.app.config.tick_seconds)
        except (ConnectionError, TimeoutError):
            await session.conn.close()
        except Exception as exc:
            self.app.gaps.error(exc, session)
            session.log('errors', event='world_delivery', reason=type(exc).__name__)
            await session.conn.close()

    async def leave(self, session):
        player = self.players.pop(session.entity.guid, None)
        if player is None:
            return
        player.task.cancel()
        await asyncio.gather(player.task, return_exceptions=True)
        player.view.release()
        # Keep the character reserved until any in-progress commit completes.
        async with player.lock:
            pass

    def _validate_task_items(self, state):
        if BAG in state:
            if self.task_items is None:
                raise FieldError((BAG,), 'catalog_required')
            self.task_items.validate(state)

    async def change(self, guid, operation, mutate):
        """A synchronous handler edits a plain dict on a detached transaction copy."""
        player = self.players.get(guid)
        if player is None:
            raise ValueError('Player is offline')
        async with player.lock:
            return await self.change_locked(player, operation, mutate)

    async def change_locked(self, player, operation, mutate):
        """Keep validation, debit and publication under the caller's character lock."""
        if not player.lock.locked():
            raise RuntimeError('Character lock required')
        guid = player.actor.guid
        if self.players.get(guid) is not player or player.session.state != 'IN_GAME':
            raise ValueError('Expired character session')

        def checked(state):
            result = mutate(state)
            validate_live(state)
            self._validate_task_items(state)
            if not player.session.is_simulator and ('wardrobe' in state or state['normal_stuffs_data']):
                raise FieldError(('wardrobe',), 'simulator_only')
            if 'wardrobe' in state:
                self.wardrobe.validate(state)
            return result

        state = player.actor.properties
        async def commit():
            try:
                receipt = await self.app.db.commit_properties(state, operation, checked)
            except TariffRejected:
                raise
            except Exception as exc:
                self.app.gaps.error(exc, player.session)
                raise
            player.actor.body.level = state.snapshot(View.OWNER)['base']['level']
            player.session.char.level = player.actor.body.level
            return receipt

        # SQLite may already have committed when the caller is cancelled.
        # Finish publishing under the same character lock before allowing a
        # new operation or reconnect. Repeated cancellation cannot skip this.
        pending = asyncio.create_task(commit(), name=f'world-commit-{guid}')
        cancelled = False
        while not pending.done():
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                cancelled = True
        receipt = pending.result()
        if cancelled:
            raise asyncio.CancelledError
        return receipt

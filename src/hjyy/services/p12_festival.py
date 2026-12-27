"""Local GM festival orchestration. TW 63.1.1.79, server-only draft.

SERVER_DRAFT_POLICY: absolute Taipei windows and explicit batch identities.
One world lock serializes plan changes and finite realm stock. Never take a
player lock while holding this lock. Character work always takes player first.
"""
import asyncio
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import time
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import encode_args
from hjyy.storage import p12_festival as store
from hjyy.sync import p12_festival as sync
from hjyy.sync.engine import Properties
from hjyy.sync.live import FieldError, LIVE_VERSION, NPC
from . import day_play, mail, mall, p12_festival_plan as plans, p12_festival_rules as rules
from .p12_festival_catalog import Catalog, InvalidPlan
from .chapter_rules import NPC_RADIUS
from .tables import TableError
from .visibility import Actor, Stationary


@dataclass(frozen=True, slots=True)
class Active:
    pub: store.Publication
    slot: plans.Window
    phase: str

    @property
    def key(self):
        return self.pub.instance, self.pub.revision, self.slot.start_ts


class FestivalEngine:
    def __init__(self, world, *, catalog=None, clock=None, plugins=(), rpc_names=(), rng=rules.RNG):
        self.world = world
        self.clock = clock or (lambda: time.time())
        self.rng = rng
        self.lock = asyncio.Lock()
        self.catalog = catalog or Catalog(world.tw, plugins, rpc_names=rpc_names)
        self.publications = {}
        self.plans = {}
        self._objects = {}
        self._states = {}
        self._seen = ()
        self._retry = False

    @property
    def db(self):
        return self.world.app.db

    def now(self):
        return int(self.clock())

    def _active(self, now):
        for name, plan in self.plans.items():
            for slot in plan:
                phase = slot.phase(now)
                if phase in ('running', 'exchange_only'):
                    yield Active(self.publications[name], slot, phase)

    def rebind(self, catalog):
        # A live table reload must not mix validation and commit generations.
        if self.lock.locked():
            raise TableError('festival_activity_table', reason='festival_busy')
        checked = plans.decode(catalog, self.publications)
        self.catalog, self.plans = catalog, checked

    async def start(self):
        async with self.lock:
            current = await self.db.chat(store.current)
            self.plans = plans.decode(self.catalog, current)
            self.publications = current
            self._reconcile(self.now())

    async def close(self):
        async with self.lock:
            for key in tuple(self._states):
                self._remove(key)
            self._objects.clear()
            self._seen = ()

    def status(self, instance=None, *, matrix=False):
        now = self.now()
        result = {}
        for key, pub in self.publications.items():
            if instance is not None and instance != key:
                continue
            windows = self.plans[key]
            current = next((w for w in windows if now < w.exchange_until), None)
            result[key] = dict(instance=key, revision=pub.revision, batch_id=pub.batch,
                               state=current.phase(now) if current else 'ended',
                               festival_id=current.festival_id if current else None,
                               stopped=pub.action == 'stop', rotation=json.loads(pub.plan))
        if instance is not None and not result:
            raise InvalidPlan('找不到节日实例')
        return dict(now=now, instances=result, matrix=self.catalog.matrix(details=matrix))

    async def administer(self, payload):
        """Authenticated Web GM or local console only. Never a player RPC."""
        if type(payload) is not dict:
            raise InvalidPlan('请提供节日操作')
        fields = dict(payload)
        operation = fields.pop('action', None)
        instance = fields.pop('instance', None)
        revision = fields.pop('revision', None)
        plans.identity(instance, revision)
        if operation == 'stop' and not fields:
            return await self.stop(instance, revision)
        if operation != 'publish' or fields.keys() - {'new_batch', 'rotation', 'festival_id', 'modes',
                                                      'start_ts', 'end_ts', 'exchange_until', 'npc_batch',
                                                      'server_limits', 'dynamic_limits'}:
            raise InvalidPlan('仅支持发布或停止，停止时只需实例名和修订号')
        return await self.publish(instance, revision, **fields)

    async def command(self, args):
        if not args or args[0] == 'status' and len(args) <= 2:
            return self.status(args[1] if len(args) == 2 else None)
        if args[0] == 'matrix' and len(args) <= 2:
            if len(args) == 1:
                return self.catalog.matrix()
            number = int(args[1])
            if number not in self.catalog.entrances:
                raise InvalidPlan('节日入口不存在')
            report = self.catalog.matrix(details=True)
            entry = report['entries'][number]
            return dict(entry=entry, activities={n: report['activities'].get(n)
                                                 for n in entry['modes']})
        if args[0] == 'stop' and len(args) == 3:
            return await self.stop(args[1], int(args[2]))
        if args[0] == 'publish' and 8 <= len(args) <= 10:
            mode = args[8] if len(args) > 8 else 'restore'
            if mode not in ('restore', 'new'):
                raise InvalidPlan('请选择 restore 或 new')
            return await self.publish(
                args[1], int(args[2]), festival_id=int(args[3]),
                modes=[int(k) for k in args[4].split(',')], start_ts=int(args[5]),
                end_ts=int(args[6]), exchange_until=int(args[7]), new_batch=mode == 'new',
                npc_batch=int(args[9]) if len(args) == 10 else None)
        raise InvalidPlan('@festival status [实例] / matrix [入口] / stop 实例 修订 / '
                          'publish 实例 修订 入口 子活动列表 开始秒 结束秒 兑换截止秒 [restore|new] [NPC批次]')

    async def publish(self, instance, revision, *, new_batch=False, rotation=None, **slot):
        plans.identity(instance, revision)
        if type(new_batch) is not bool or rotation is not None and slot:
            raise InvalidPlan('请选择一个时段或一份轮播计划，注明是否新建批次')
        plan = plans.rotation(self.catalog, rotation if rotation is not None else [slot])
        return await self._publish(instance, revision, 'new' if new_batch else 'restore', plan)

    async def stop(self, instance, revision):
        plans.identity(instance, revision)
        return await self._publish(instance, revision, 'stop', '')

    async def _publish(self, instance, revision, action, plan):
        # A disconnected GM cannot cancel an already submitted SQLite write.
        # Keep the live calendar and its NPCs in step with the durable revision.
        task = asyncio.create_task(self._install(instance, revision, action, plan))
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        result = task.result()
        if cancelled:
            raise asyncio.CancelledError
        return result

    async def _install(self, instance, revision, action, plan):
        async with self.lock:
            def validate(current):
                plans.decode(self.catalog, current)

            active, changed = await self.db.chat(store.publish, instance, revision, action, plan,
                                                 self.now(), validate)
            self.plans = plans.decode(self.catalog, active)
            self.publications = active
            update = self._reconcile(self.now())
            result = self.status(instance)['instances'][instance] | {'published': changed}
        if update or self._retry:
            await self._refresh_players()
        return result

    def _spawn(self, event):
        """guren_zhisi_service:16–19,34 reads Npc.No, never a local map override."""
        scenes = defaultdict(dict)
        batch = event.slot.npc_batch
        if batch is None:
            return scenes
        for template, point in self.catalog.spawns[batch]:
            entity = self.world.app.entity('Npc', new_id())
            data = dict(No=template, serial_id=point['id'], base={'GraphParameters': {}})
            actor = Actor(entity, Properties(entity.guid, NPC, LIVE_VERSION, data),
                          Stationary(point['position'], point['orientation']), point['id'], template)
            scenes[point['space_no']][entity.guid] = actor
        return scenes

    def _remove(self, key):
        # Only these GUIDs belong to this activation. The world's permanent
        # spawn dictionary and other live instances are never edited here.
        self._retire(self._objects.pop(key, {}))
        for mode, state in self._states.pop(key, {}).items():
            self.catalog.plugins[mode].cleanup(state)

    def _stamp(self, active, now):
        if not active:
            return ()
        day = day_play.game_day(self.catalog.tw, now)
        return tuple((v.key, v.phase, day) for v in active)

    def _reconcile(self, now):
        active = tuple(self._active(now))
        stamp = self._stamp(active, now)
        if stamp == self._seen:
            return False
        running = {v.key: v for v in active if v.phase == 'running'}
        for key in self._states.keys() - running.keys():
            self._remove(key)
        for key, item in running.items():
            if key in self._states:
                continue
            self._states[key] = {}
            try:
                self._objects[key] = self._spawn(item)
                for mode in item.slot.modes:
                    if plugin := self.catalog.plugins.get(mode):
                        self._states[key][mode] = plugin.start(item.slot)
            except BaseException:
                self._remove(key)
                raise
        self._seen = stamp
        return True

    @staticmethod
    def _retire(scenes):
        # Visibility.flush emits destroy_entity for retired instance objects.
        # Set this only after the entire batch is excluded from candidates,
        # never while active (that would bypass distance filtering).
        for actors in scenes.values():
            for actor in actors.values():
                actor.instance_wide = True

    def candidates(self, scene):
        current = {v.key for v in self._active(self.now()) if v.phase == 'running'}
        # A client tick may cross the phase boundary before the scheduler.
        for key in self._objects.keys() - current:
            self._retire(self._objects[key])
        return {guid: actor for key, scenes in self._objects.items() if key in current
                for guid, actor in scenes.get(scene, {}).items()}

    async def tick(self):
        if not self.publications:
            return
        async with self.lock:
            changed = self._reconcile(self.now())
        if changed or self._retry:
            await self._refresh_players()

    async def _ledgers(self, owner, now):
        active = list(self._active(now))
        if not active:
            return []
        windows = [(v.pub, v.slot.festival_id,
                    [m for m in v.slot.modes if 'signin' in self.catalog.mode_info[m].components]
                    if v.phase == 'running' else []) for v in active]
        day = day_play.game_day(self.catalog.tw, now).toordinal()
        ledgers = await self.db.chat(store.attend, windows, owner, day)
        return list(zip(active, ledgers, strict=True))

    def _view(self, ledgers, now):
        view = sync.blank()
        for active, ledger in ledgers:
            rules.add_projection(view, self.catalog, active.slot, ledger, now)
        return view

    async def login_view(self, owner):
        async with self.lock:
            now = self.now()
            ledgers = await self._ledgers(owner, now)
            view = self._view(ledgers, now)
            # Local only. A GM publication can land after loading the role
            # but before the login frame has been sent and the role activated.
            view['_stamp'] = self._stamp([item for item, _ in ledgers], now)
            return view

    async def on_relogin(self, player):
        if player.festival_stamp != self._seen:
            await self._refresh_players(player)

    async def _refresh_players(self, joining=None):
        if joining is None:
            self._retry = False
        players = (joining,) if joining is not None else tuple(self.world.players.values())
        for player in players:
            try:
                async with player.lock:
                    if (self.world.players.get(player.actor.guid) is not player
                            or player.session.state != 'IN_GAME'):
                        continue
                    async with self.lock:
                        stamp = self.now()
                        generation = self._stamp(tuple(self._active(stamp)), stamp)
                        if getattr(player, 'festival_stamp', None) == generation:
                            continue
                        view = self._view(await self._ledgers(player.session.char.id, stamp), stamp)

                        def update(data):
                            sync.install(data, view)
                            return b'festival_view'

                        receipt = await self.world.change_locked(
                            player, 'p12.view.' + uuid4().hex, update)
                    await self.world.flush_owner(player)
                    await self.db.delivered(receipt)
                    player.festival_stamp = generation
            except (ConnectionError, asyncio.TimeoutError):
                # A fresh snapshot reconstructs this projection on reconnect.
                continue
            except Exception as exc:
                self._retry = True
                self.world.app.gaps.error(exc, player.session)

    def _select(self, name, args, now):
        rejected = None
        matches = []
        for event in self._active(now):
            try:
                request = rules.resolve(self.catalog, event.slot, name, args, now)
            except rules.Refused as exc:
                if rejected is None or rejected.reason == 'inactive_selector':
                    rejected = exc
            else:
                matches.append((event, request))
        if not matches:
            raise rejected or rules.Refused(rules.CLOSED, 'no_active_festival')
        rules.require(len(matches) == 1, mall.FORBIDDEN, 'ambiguous_instance')
        return matches[0]

    async def settle_locked(self, player, name, args, operation):
        """Return a committed result, and an optional pending delivery receipt.

        Operation is the server's frame identity. Fixed entitlement keys are
        additionally scoped by batch and role. A replay never runs the RNG.
        """
        if not player.lock.locked():
            raise RuntimeError('Festival settlement requires the character lock')
        owner = player.session.char.id
        async with self.lock:
            now = self.now()
            event, request = self._select(name, args, now)
            pub, slot = event.pub, event.slot
            key = request.once or operation
            fingerprint = ''
            if name not in rules.RING_ACTIONS:
                message = encode_args(list(args)).SerializeToString()
                fingerprint = sha256(message).hexdigest()
            prefix = f'p12.play.{pub.batch}.{slot.festival_id}.'
            # No client transaction ID on view_lottery or immediate_use. A
            # lost notification is keyed by the actual batch and exact
            # arguments. Never replay a different role's or another pool's win.
            retry = getattr(player.session, '_p12_retry', {})
            retry_key = (owner, prefix, name, fingerprint)
            if retry_key in retry:
                receipt = retry[retry_key][0]
                return json.loads(receipt.result), receipt
            prior = await self.db.chat(store.prior, pub, slot.festival_id, owner, key)
            if prior is not None:
                rules.require(prior['name'] == name and prior['ref'] == request.ref
                              and (request.once or prior['fingerprint'] == fingerprint),
                              mall.INVALID, 'receipt_mismatch')
                return prior, None
            ledgers = await self._ledgers(owner, now)
            ledger = next(l for e, l in ledgers if e.key == event.key)
            plugin = self.catalog.plugins.get(request.mode)
            plugin_state = self._states.get(event.key, {}).get(request.mode)
            day = day_play.game_day(self.catalog.tw, now)
            checkpoint = prefix + key

            payload = None

            def apply(data):
                nonlocal payload
                transaction = rules.Transaction(self.world, self.catalog, slot, ledger, request,
                                                now, data, self.rng)
                if plugin:
                    plugin.apply(plugin_state, transaction, name, args)
                    result = transaction.result()
                else:
                    result = transaction.execute()
                sync.install(data, self._view(ledgers, now))
                result['fingerprint'] = fingerprint
                payload = json.dumps(result, separators=(',', ':'), allow_nan=False).encode()
                return payload

            def commit(db, pid, saved):
                stamp = self.now()
                if slot.phase(stamp) != event.phase or day_play.game_day(self.catalog.tw, stamp) != day:
                    raise InvalidPlan('请求期间活动时段或游戏日已改变')
                ledger.commit(db, pid, key, name, request.ref, stamp, payload.decode())

            receipt = await self.world.change_locked(player, checkpoint, apply, extra_commit=commit)
            return json.loads(receipt.result), receipt

    async def perform_locked(self, player, name, args):
        from hjyy.entities.avatar_members.imp_p12_festival import acknowledge
        session = player.session
        frame = getattr(session, 'frame_number', 0)
        operation = f'{session.session_id}.{frame}' if frame > 0 else uuid4().hex
        result, receipt, code = None, None, 0
        before = len(getattr(player, 'pending_reward_toasts', ()))
        try:
            result, receipt = await self.settle_locked(player, name, args, operation)
        except rules.Refused as exc:
            code = exc.code
        except InvalidPlan:
            code = rules.CLOSED
        except FieldError as exc:
            code = consumable_error(exc)
        except (TableError, mail.MailError) as exc:
            code = mall.FORBIDDEN
            self.world.app.gaps.error(exc, session)
        draw = name in (rules.DRAW, rules.SUBPOOL)
        if receipt:
            if draw:
                # A generic balance delta omits festival points. Replace only
                # this action's toast with the full, committed RewardPack.
                del player.pending_reward_toasts[before:]
            await self.world.flush_owner(player)
        if draw and not code:
            # imp_reward._reward_dispatch_func:22 and
            # festival_cloth_lottery_service.cloth_lottery_pop:169–172.
            reward = dict(tokens=[], stuffs=[], special_stuffs=[])
            reward.update(result['reward'])
            await session.reply('rpc_reward_recieve', dict(reason='view_lottery', reward=reward))
        await acknowledge(session, name, args, code, result)
        if receipt:
            await self.db.delivered(receipt)
            pending = getattr(session, '_p12_retry', {})
            prefix = '.'.join(receipt.operation.split('.', 4)[:4]) + '.'
            key = (receipt.entity, prefix, name, result['fingerprint'])
            if key in pending and pending[key][0] == receipt:
                pending[key].pop(0)
                if not pending[key]:
                    del pending[key]
        return code

    def _worship(self, player, number):
        # guren_zhisi_service:15–34 sends Npc.No. guren_zhisi_consts:
        # ACTIVITY_NO=148, TASK_NO=20079. Its task is not in TW tasks.
        # The navigation table contains positions only. guren_zhisi_share
        # rewards are for another RPC and must never be paid on worship.
        body = player.actor.body
        batch = self.world.tw.get('activity_npc_refresh_npc_batch', 1)
        if type(number) is not int or number not in batch['npc_id']:
            return 125430  # ERR_NO_GRAVESTONE
        current = self.candidates(body.spaceno)
        if not any(m.actor.template == number and current.get(guid) is m.actor
                   and math.dist(body.position, m.actor.body.position) <= NPC_RADIUS
                   for guid, m in player.view.members.items()):
            return 125430
        party = self.world.teams.by_member.get(player.actor.entity.wire_id)
        if party and party.leader != player.actor.entity.wire_id:
            return 125425  # ERR_NOT_LEADER
        rows = self.world.tw.rows
        nav = rows.get('guren_zhisi')
        if nav and not any(r['npc_id'] == number and r['space_no'] == body.spaceno for r in nav.values()):
            return 125430
        if 20079 not in rows['tasks'] or not any(148 in v.slot.modes and v.phase == 'running'
                                               for v in self._active(self.now())):
            return 125427  # ERR_NOT_HAVE_TASK
        return 125428  # ERR_TASK_FAILED: no verified task-to-reward transition

    async def request(self, session, name, args):
        player = self.world.players.get(session.entity.guid)
        if not player or player.session is not session:
            return
        async with player.lock:
            if (session.state != 'IN_GAME' or player.pending
                    or self.world.players.get(player.actor.guid) is not player):
                return
            if name == 'rpc_guren_zhisi_worship':
                # imp_guren_zhisi:12 and worship_callback:21 read nested errcode.
                code = self._worship(player, args[0])
                return await session.reply('guren_zhisi_do_event',
                                           dict(event='e_worship', data=dict(errcode=code)))
            return await self.perform_locked(player, name, args)

    async def use_box_locked(self, player, key, no, count):
        if no not in self.catalog.boxes.values() and self.catalog.box_shop(no) is None:
            return False
        await self.perform_locked(player, rules.BOX, (no, key, count))
        return True

    async def retry_empty_box_locked(self, player, key, count):
        """Recover a prior acknowledgement when the last box in this stack was consumed."""
        if not key or type(count) is not int or count <= 0:
            return False
        session = player.session
        for (owner, _, name, fingerprint), receipts in getattr(session, '_p12_retry', {}).items():
            if owner != session.char.id or name != rules.BOX:
                continue
            no = json.loads(receipts[0].result)['ref']
            message = encode_args([no, key, count]).SerializeToString()
            if sha256(message).hexdigest() == fingerprint:
                # settle_locked still requires the original batch to be active.
                return await self.use_box_locked(player, key, no, count)
        return False


def consumable_error(exc):
    return mall.BAG_FULL if exc.reason in ('bag_full', 'over_limit') else mall.FORBIDDEN

"""Local developer console. A lab operator can grant a session a small subset."""
import asyncio
from dataclasses import dataclass
from importlib.util import module_from_spec, spec_from_file_location
from inspect import iscoroutinefunction, signature
from pathlib import Path
import re
import time
from uuid import uuid4

from hjyy.gameplay import training
from hjyy.sync.schema import View
from . import actions, chapter, equipment, friends, growth, level_cap, stacks
from .catalog_console import QUERIES, query
from .chapter import CAN_TAKE, CURRENT, INSERT, Offer, TASKS, instances, notify_locked
from .chat import roster
from .tables import TableError
from . import diamonds
from .task_items import BAG, NORMAL_BAG, item_entries

# Terminal controls never become editable training actions.
CHAPTER_COMMANDS = frozenset(('offer', 'accept', 'track'))
STACK_COMMANDS = frozenset(('split', 'move', 'merge'))
CONTROLS = QUERIES | CHAPTER_COMMANDS | STACK_COMMANDS | frozenset((
    'as', 'gm', 'festival', 'chapter', 'trade', 'outfit', 'status', 'gaps', 'reload', 'despawn', 'spawn', 'dump',
    'equip', 'exp', 'tp', 'block', 'mute', 'action', 'map', 'wardrobe', 'preview', 'fixture'))


@dataclass
class CommandContext:
    """Filled by the dispatcher, so a caller never has to infer the selected player."""
    name: str = ''
    target_guid: int | None = None
    char_id_hex: str | None = None
    read_only: bool = False


def load_handlers():
    # This compatibility hook loads only local, synchronous property operations.
    path = Path(training.__file__)
    spec = spec_from_file_location(training.__name__, path)
    candidate = module_from_spec(spec)
    # Read the trusted source each time, even for two same-size edits in one second.
    exec(compile(path.read_bytes(), str(path), 'exec'), vars(candidate))
    handlers = candidate.HANDLERS
    if (type(handlers) is not dict or CONTROLS.intersection(handlers)
            or any(type(k) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,47}', k)
                   for k in handlers)):
        raise ValueError('Changed command interface')
    for fn in handlers.values():
        if iscoroutinefunction(fn):
            raise ValueError('A transaction handler must be synchronous')
        signature(fn).bind({}, None, ())
    return dict(handlers)


class Console:
    def __init__(self, world, *, test_inventory=False, test_actions=False, test_balances=False,
                 chat_controls=False, test_settlement=False):
        self.world = world
        writable = world is not None and world.app.config.debug_writes
        self.test_inventory = writable and test_inventory
        self.test_actions = writable and test_actions
        self.test_settlement = writable and test_settlement
        self.test_balances = writable and test_balances
        self.chat_controls = writable and chat_controls
        self.handlers = dict(training.HANDLERS)

    def _player(self, guid):
        if guid is None and len(self.world.players) == 1:
            return next(iter(self.world.players.values()))
        if guid not in self.world.players:
            raise ValueError('Select one online character with @as <guid> <command>')
        return self.world.players[guid]

    async def execute(self, line, *, guid=None, operation=None, context: CommandContext | None = None):
        """Report the actual primary actor before running any character command."""
        world = self.world
        if world is None:
            raise RuntimeError('未加载游戏世界，不能使用控制台')
        parts = line.strip().split()
        if len(parts) > 2 and parts[0] == '@as':
            inline = int(parts[1])
            if guid is not None and guid != inline:
                raise ValueError('表单 GUID 与 @as 指定的角色冲突')
            guid = inline
            parts = parts[2:]
        if not parts or not parts[0].startswith('@') or len(line) > 240:
            raise ValueError('Invalid local command')

        def select_player():
            player = self._player(guid)
            if context is not None:
                # Server.entity allocates a fresh wire GUID at each login.
                context.target_guid = player.actor.guid
                context.char_id_hex = player.actor.properties.entity_id.hex()
            return player

        name, args = parts[0][1:], parts[1:]
        read_only = (name in QUERIES or name in ('dump', 'status', 'outfit', 'gaps')
                     or name == 'chapter' and not args
                     or name == 'festival' and (not args or args[0] in ('status', 'matrix')))
        if context is not None:
            context.name = name
            context.read_only = read_only or name == 'preview' or name == 'chapter' and args == ['replay']
        if not read_only and not world.app.config.debug_writes:
            raise PermissionError('纯净模式只允许查看，不能执行调试命令')
        if name == 'status' and not args:
            return dict(runtime_mode=world.app.config.runtime_mode, timers=world.app.timer_status(),
                        players=[dict(guid=k, visible=sorted(p.view.members),
                                      map=p.actor.body.spaceno, pending=p.pending,
                                      position=p.actor.pose, speed=p.actor.motion(time.monotonic())[4],
                                      revision=p.actor.properties.revision)
                                 for k, p in world.players.items()],
                        npcs={k: dict(guid=v.guid, pose=v.pose) for k, v in world.npcs.items()})
        if name == 'festival':
            if not world.festivals:
                raise ValueError('需要启用台服实表的本机开发服')
            return await world.festivals.command(args)
        if name == 'gaps' and not args:
            return world.app.gaps.summary()
        if name in QUERIES:
            try:
                # The first read of a large typed table must not hold up the world tick.
                return await asyncio.to_thread(query, world, name, args)
            except TableError as exc:
                world.app.gaps.error(exc)
                raise
        if name == 'reload' and len(args) == 1:
            try:
                if args[0] == 'tables':
                    await world.refresh_tables()
                elif args[0] == 'training':
                    self.handlers = load_handlers()
                else:
                    routes = world.app.avatar_members.reload(args[0])
                    return dict(reloaded=args[0], generation=routes.generation,
                                methods=len(routes.modules[args[0]]))
            except Exception as exc:
                world.app.gaps.error(exc)
                raise
            return dict(reloaded=args[0])
        if (name in ('monster', 'unmonster', 'reservation', 'unreservation')
                and len(args) == 2 and world.app.config.catalog_items):
            scene, serial = map(int, args)
            if serial <= 0:
                raise ValueError('Expected a positive monster serial')
            reservation = name.endswith('reservation')
            if name.startswith('un'):
                key = (scene, -serial if reservation else serial)
                monster = world.monsters.get(key)
                if monster and monster.body.resolving:
                    raise TableError('monsters', serial, reason='combat_transaction_busy')
                return dict(removed=world.monsters.pop(key, None) is not None)
            mob = await world.spawn_monster(scene, serial, reservation=reservation)
            return dict(scene=scene, serial=serial, guid=mob.guid, template=mob.template, pose=mob.pose)
        if name == 'despawn' and len(args) == 1:
            return dict(removed=world.remove(int(args[0])) is not None)
        if name == 'spawn' and (len(args) == 1 or len(args) == 2 and args[1] == 'front'):
            anchor = select_player().actor if len(args) == 2 else None
            if anchor and anchor.body.spaceno != world.scene['id']:
                raise ValueError('NPC placement only available at home')
            try:
                actor = world.spawn(int(args[0]), anchor)
            except TableError as exc:
                world.app.gaps.error(exc)
                raise
            return dict(placement=actor.placement, guid=actor.guid, pose=actor.pose)
        player = select_player()
        actor = player.actor
        if name == 'gm' and self.chat_controls and args in (['0'], ['1']):
            player.session.lab_console = self if args[0] == '1' else None
            return dict(guid=actor.guid, chat_controls=player.session.lab_console is self)
        if name == 'dump' and not args:
            data = actor.properties.snapshot(View.OWNER)
            normal = list(item_entries(data[NORMAL_BAG]))
            tasks = list(item_entries(data.get(BAG, {})))
            details = {}
            if world.normal_items is not None:
                details = dict(equipment=growth.equipment_bonuses(data, world.tw), exp=data['base']['exp'],
                               attr=data['attr'], max_xiuwei=data['base']['max_xiuwei'],
                               normal_capacity=data[NORMAL_BAG]['capacity'],
                               diamond_items=[(s['No'], s['wrap_count'], s['index'])
                                              for _, s in item_entries(data[diamonds.BAG])],
                               task_capacity=data[BAG]['capacity'],
                               tracking=CURRENT in data[TASKS],
                               tasks=[(row['No'], row['state']) for _, row in instances(data[TASKS])])
                if totals := growth.source_totals(data, world.tw):
                    details['source_totals'] = totals
            return dict(level=data['base']['level'], hp=data['attr']['HP'],
                        hide_weapon=data['equip_views']['hide_weapon'],
                        stacks=len(normal), revision=actor.properties.revision, **details,
                        gold=data['base'].get('gold', 0),
                        normal_items=[(item['No'], item['wrap_count'], item['index'])
                                      for _, item in normal],
                        task_items=[(item['No'], item['wrap_count'], item['index'])
                                    for _, item in tasks])
        if name == 'trade' and len(args) == 1 and self.test_settlement and world.app.config.catalog_items:
            async with player.lock:
                session = player.session
                if args[0] == 'cancel':
                    session.trade_probe = None
                    return dict(armed=False)
                if (args[0] not in ('repeat', 'lost') or session.trade_probe is not None
                        or session.state != 'IN_GAME' or player.pending):
                    raise ValueError('Invalid trade test')
                session.trade_probe = args[0]
                return dict(armed=True, mode=args[0])
        if (name == 'chapter' and len(args) == 2 and args[0] == 'interrupt'
                and self.test_settlement and world.app.config.auto_chapter):
            async with player.lock:
                return chapter.arm_interrupt(player, args[1])
        if name == 'chapter' and world.normal_items and len(args) == 2 and args[0] == 'offer':
            from hjyy.gm.debug_presets import CHAPTER_OFFER
            if args[1] == str(CHAPTER_OFFER):
                async with player.lock:
                    await chapter.offer_side_locked(world, player)
                return dict(task=CHAPTER_OFFER)
        if name == 'chapter' and args in ([], ['replay']) and world.normal_items:
            async with player.lock:
                if args:
                    await chapter.replay_locked(world, player)
                data = player.actor.properties.snapshot(View.OWNER)
                return dict(completed=sorted(data[chapter.FINISHED]), active=[
                    {k: v for k, v in task.items() if k != 'ID'}
                    for _, task in instances(data[TASKS])], tracking=CURRENT in data[TASKS])
        if name == 'tp':
            return await world.relocate(player, args)
        if name == 'block' and len(args) == 2 and args[1] in ('0', '1'):
            target = self._player(int(args[0]))
            enabled = args[1] == '1'
            if world.chat.persistent:
                await friends.block(player.session, target.session.char.id, enabled)
            else:
                world.chat.block(roster(world), player.session.session_id, target.session.char.id, enabled)
            return dict(blocked=enabled)
        if name == 'mute' and args in (['0'], ['1']):
            world.chat.mute(player.session.char.id, args[0] == '1')
            return dict(muted=args[0] == '1')
        if name == 'action' and len(args) == 1 and self.test_actions:
            return await actions.simulate(world, player, args[0])
        if name == 'map' and len(args) == 1:
            async with player.lock:
                dest = world.scene['id'] if args[0] == 'home' else int(args[0])
                return await world.visits.change(player, dest)
        grant = name == 'add' and world.task_items is not None
        if name in CHAPTER_COMMANDS and len(args) == 1 and world.normal_items:
            opening = world.opening
            offer = await asyncio.to_thread(Offer.from_button, opening, args[0])
            async with player.lock:
                if player.pending or opening is not world.opening:
                    raise ValueError('Wait for a stable scene and table generation')
                scene = actor.body.spaceno

                def edit_opening(data):
                    return str(offer.apply(data, scene, name)).encode('ascii')

                before = actor.properties.revision
                receipt = await world.change_locked(player, operation or uuid4().hex, edit_opening)
                # Legacy console receipts used the command name for the first task.
                number = int(receipt.result) if receipt.result.isdigit() else offer.number
                if receipt.revision > before and name in ('offer', 'accept'):
                    (tid, _), = instances(actor.properties.snapshot_root(TASKS, View.OWNER))
                    await notify_locked(world, player, receipt, tid, number,
                                        CAN_TAKE if name == 'offer' else INSERT)
                else:
                    await world.app.db.delivered(receipt)
            return dict(command=name, task=number, revision=receipt.revision)
        if name == 'outfit' and world.normal_items and len(args) == 1:
            # Read-only candidate selection. No inferred client dress state or unlocks.
            data = actor.properties.snapshot(View.OWNER)
            members = world.outfits.suit(int(args[0]), base=data['base'])
            return dict(suit=int(args[0]), views=[
                dict(view=no, items=world.outfits.eligible_items(data['base'], no))
                for no in members])
        if name in ('add', 'wardrobe', 'preview') and not grant and not (
                self.test_inventory and player.session.is_simulator and not world.app.config.exported_world):
            raise ValueError('Synthetic inventory is limited to the Python simulator')
        if name == 'fixture' and self.test_balances and len(args) == 2:
            currency, amount = args[0], int(args[1])
            if currency not in ('gold', 'silver') or not 0 <= amount <= 100000:
                raise ValueError('Invalid local balance fixture')
        elif name in ('wardrobe', 'preview') and args:
            action, values = args[0], tuple(map(int, args[1:]))
            if name == 'preview':
                if action not in ('wear', 'off', 'dye', 'weapon', 'reset'):
                    raise ValueError('Expected a cosmetic preview')
                async with player.lock:
                    if world.players.get(actor.guid) is not player or player.session.state != 'IN_GAME':
                        raise ValueError('Expired character session')
                    return world.wardrobe.preview(player.actor.properties.snapshot(View.OWNER),
                                                  action, *values)
        elif name in ('equip', 'exp') and world.normal_items is not None and len(args) == 1:
            number = int(args[0])
        elif name in STACK_COMMANDS and world.normal_items is not None:
            if name == 'split':
                source, split, target = map(int, args)
            else:
                source, target = map(int, args)
                split = None
        elif grant:
            number, quantity = map(int, args)
        elif name not in self.handlers:
            raise ValueError('Unsupported local command')

        # Bind now. The lock/SQLite queue can outlive a concurrent reload.
        handler = self.handlers.get(name)

        def change(data):
            if name == 'fixture':
                data['base'][currency] = amount
            elif name == 'wardrobe':
                world.wardrobe.apply(data, action, *values)
            elif name == 'lv' and world.normal_items is not None:
                level, = map(int, args)
                # Preserve the table diagnostic for unknown levels. A TW row
                # being present does not authorize levels past the realm cap.
                start = world.tw.level_start(level)
                cap = level_cap.realm_cap(world.tw, world.app.config)
                if not 1 <= level <= cap:
                    raise ValueError('Level exceeds the realm limit')
                base = data['base']
                if level > base['level']:
                    level_cap.grant_exp_capped(world.tw, base, start - base['exp'], cap)
                elif level < base['level']:
                    base.update(level=level, exp=start)
            elif name == 'exp':
                if number <= 0:
                    raise ValueError('Experience must be positive')
                level_cap.grant_exp_capped(world.tw, data['base'], number,
                                           level_cap.realm_cap(world.tw, world.app.config))
            elif name == 'equip':
                equipment.grant(data, world.tw, number)
            elif name in STACK_COMMANDS:
                stacks.relocate(data, world.normal_items, source, target, split=split, merge=name == 'merge')
            elif grant:
                from .day_play import split_bound
                real, bind = split_bound(number, world.tw)
                if real not in world.tw.rows['stuff_items'] and real not in world.tw.rows['task_stuffs']:
                    raise TableError('items', number, reason='no_unique_template')
                world.normal_items.grant(data, real, quantity, bind=bind)
            elif name == 'add' and 'wardrobe' in data:
                item, count = map(int, args)
                world.tables.get('items', item)
                world.wardrobe.apply(data, 'grant', item, count)
            else:
                handler(data, world.tables, tuple(args))
            return name.encode('ascii')

        if name == 'move':
            receipt = await stacks.move_and_refresh(world, player, operation or uuid4().hex, change)
        else:
            receipt = await world.change(actor.guid, operation or uuid4().hex, change)
        # This receipt acknowledges a local console result, not a client-side update.
        await world.app.db.delivered(receipt)
        return dict(command=receipt.result.decode('ascii'), revision=receipt.revision)

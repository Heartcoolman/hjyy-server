"""Local developer console. A lab operator can grant a session a small subset."""
from importlib.util import module_from_spec, spec_from_file_location
from inspect import iscoroutinefunction, signature
from pathlib import Path
import re
import time
from uuid import uuid4

from hjyy.gameplay import training
from hjyy.sync.schema import View
from . import actions
from .chat import roster
from .tables import TableError

# Terminal controls never become editable training actions.
CONTROLS = frozenset(('as', 'gm', 'lookup', 'status', 'gaps', 'reload', 'despawn', 'spawn', 'dump',
                      'tp', 'block', 'mute', 'action', 'map', 'wardrobe', 'preview', 'fixture'))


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
                 chat_controls=False):
        self.world = world
        self.test_inventory = test_inventory
        self.test_actions = test_actions
        self.test_balances = test_balances
        self.chat_controls = chat_controls
        self.handlers = dict(training.HANDLERS)

    def _player(self, guid):
        if guid is None and len(self.world.players) == 1:
            return next(iter(self.world.players.values()))
        if guid not in self.world.players:
            raise ValueError('Select one online character with @as <guid> <command>')
        return self.world.players[guid]

    async def execute(self, line, *, guid=None, operation=None):
        world = self.world
        parts = line.strip().split()
        if len(parts) > 2 and parts[0] == '@as':
            guid = int(parts[1])
            parts = parts[2:]
        if not parts or not parts[0].startswith('@') or len(line) > 240:
            raise ValueError('Invalid local command')
        name, args = parts[0][1:], parts[1:]
        if name == 'status' and not args:
            return dict(players=[dict(guid=k, visible=sorted(p.view.members),
                                      map=p.actor.body.spaceno, pending=p.pending,
                                      position=p.actor.pose, speed=p.actor.motion(time.monotonic())[4],
                                      revision=p.actor.properties.revision)
                                 for k, p in world.players.items()],
                        npcs={k: dict(guid=v.guid, pose=v.pose) for k, v in world.npcs.items()})
        if name == 'gaps' and not args:
            return world.app.gaps.summary()
        if name == 'lookup' and len(args) == 2:
            table, raw = args
            key = int(raw) if re.fullmatch('0|[1-9][0-9]{0,17}', raw) else raw.removeprefix('s:')
            try:
                return world.tw.describe(table, key)
            except TableError as exc:
                world.app.gaps.error(exc)
                raise
        if name == 'reload' and len(args) == 1:
            try:
                if args[0] == 'tables':
                    world.reload_tables()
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
        if name == 'despawn' and len(args) == 1:
            return dict(removed=world.remove(int(args[0])) is not None)
        if name == 'spawn' and (len(args) == 1 or len(args) == 2 and args[1] == 'front'):
            anchor = self._player(guid).actor if len(args) == 2 else None
            if anchor and anchor.body.spaceno != world.scene['id']:
                raise ValueError('NPC placement only available at home')
            try:
                actor = world.spawn(int(args[0]), anchor)
            except TableError as exc:
                world.app.gaps.error(exc)
                raise
            return dict(placement=actor.placement, guid=actor.guid, pose=actor.pose)
        player = self._player(guid)
        actor = player.actor
        if name == 'gm' and self.chat_controls and args in (['0'], ['1']):
            player.session.lab_console = self if args[0] == '1' else None
            return dict(guid=actor.guid, chat_controls=player.session.lab_console is self)
        if name == 'dump' and not args:
            data = actor.properties.snapshot(View.OWNER)
            return dict(level=data['base']['level'], hp=data['attr']['HP'],
                        hide_weapon=data['equip_views']['hide_weapon'],
                        stacks=len(data['normal_stuffs_data']), revision=actor.properties.revision,
                        gold=data['base'].get('gold', 0),
                        task_items=[(item['No'], item['wrap_count'], item['index'])
                                    for item in data.get('task_stuffs_data', {}).values()])
        if name == 'tp':
            return await world.relocate(player, args)
        if name == 'block' and len(args) == 2 and args[1] in ('0', '1'):
            target = self._player(int(args[0]))
            enabled = args[1] == '1'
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
        if name in ('add', 'wardrobe', 'preview') and not grant and not (
                self.test_inventory and player.session.is_simulator):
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
            elif grant:
                world.task_items.grant(data, number, quantity)
            elif name == 'add' and 'wardrobe' in data:
                item, count = map(int, args)
                world.tables.get('items', item)
                world.wardrobe.apply(data, 'grant', item, count)
            else:
                handler(data, world.tables, tuple(args))
            return name.encode('ascii')

        receipt = await world.change(actor.guid, operation or uuid4().hex, change)
        # This receipt acknowledges a local console result, not a client-side update.
        await world.app.db.delivered(receipt)
        return dict(command=receipt.result.decode('ascii'), revision=receipt.revision)

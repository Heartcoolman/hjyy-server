"""Per-copy TW scene actors, shared by the copy's subscribers (63.1.1.79).

net/entities/npc.py:36–47 and battle_npc.py:32–57 resolve No via npcs.
entity_new/npc/{npc,battle_npc}.py:20–21,29–34 read the placement serial.
net/entities/trap.py:35–57 and entity/trap/heighttrap.py:21–65 instead
use the scene trap serial as No, resolving both effects on the client.
"""
from dataclasses import dataclass, field

from hjyy.protocol.entity_id import new_id
from hjyy.sync.avatar import PUBLIC
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION, NPC
from hjyy.sync.schema import Rule
from .visibility import Actor, Stationary


_HEIGHT_TRAP = Rule(dict, PUBLIC, children={'No': Rule(int, PUBLIC)})


def client_owns_npc(tw, row):
    """LocalNpcManager:548–589 and common/misc.check_npc_is_local:2283."""
    no = row['npc_no']
    npc = tw.get('npcs', no)
    return bool(tw.rows['local_npc_with_task'].get(no)
                or row.get('is_loaded') and npc.get('npc_show') is not None
                and npc.get('chang_task_1'))


def _spawn(world, row, kind, schema, data):
    entity = world.app.entity(kind, new_id())
    return Actor(entity, Properties(entity.guid, schema, LIVE_VERSION, data),
                 Stationary(row['position'], float(row.get('orientation', 0))),
                 row['serial_id'], data['No'], instance_wide=True)


def _npc(world, row):
    no = row['npc_no']
    spec = world.tw.get('npcs', no)
    data = dict(No=no, serial_id=row['serial_id'])
    if spec.get('is_battle_type') == 1:
        # NpcTalk:389,1147–1158 reads only positive, declared option keys.
        data['chat'] = {'avail_chat_options': {
            i: 1 for i in range(1, 6) if spec.get(f'button_{i}_function')}}
        return _spawn(world, row, 'BattleNpc', NPC, data)
    data['base'] = {'GraphParameters': {}}
    return _spawn(world, row, 'Npc', NPC, data)


@dataclass(slots=True)
class SceneActors:
    """Never reuse a retired wire ID or conflate parent and child serials."""
    npcs: dict = field(default_factory=dict)
    traps: dict = field(default_factory=dict)
    exits: dict = field(default_factory=dict)
    fields: dict = field(default_factory=dict)

    def parent(self, world, flow):
        for serial in self.npcs.keys() - flow.npcs_present:
            del self.npcs[serial]
        for serial in sorted(flow.npcs_present - self.npcs.keys()):
            row = flow.npcs.get(serial)
            if row and not client_owns_npc(world.tw, row):
                self.npcs[serial] = _npc(world, row)
        active = set(flow._active_trap_serials())
        for serial in self.traps.keys() - active:
            del self.traps[serial]
        for serial in sorted(active - self.traps.keys()):
            row = flow.traps[serial]
            if row.get('effect_id') or row.get('chuansong_effect'):
                self.traps[serial] = _spawn(world, row, 'HeightTrapEntity',
                                            _HEIGHT_TRAP, {'No': serial})
        yield from self.npcs.values()
        yield from self.traps.values()

    def candidates(self, world, inst, player):
        from . import dungeon_fields, dungeon_interactions
        scene, flow = player.actor.body.spaceno, inst.flow
        pid = player.session.entity.wire_id
        if scene == inst.spaceno:
            for actor in self.parent(world, flow):
                if (actor.entity.kind != 'HeightTrapEntity'
                        or (pid, actor.placement) not in flow.used_portals):
                    yield actor
        else:
            if flow.room_scene(pid) != scene:
                return
            for row in flow.room_exits.get(flow.room_for(pid), ()):
                key = scene, row['serial_id']
                if key not in self.exits:
                    self.exits[key] = _npc(world, row)
                yield self.exits[key]
        for actor in dungeon_interactions.candidates(world, inst, player):
            actor.instance_wide = True
            yield actor
        yield from dungeon_fields.candidates(world, inst, player)

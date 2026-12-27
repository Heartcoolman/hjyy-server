"""One temporary, owner-scoped TW CollectedEntity per active collection task."""
from dataclasses import dataclass
import math
import time

from hjyy.protocol.entity_id import new_id
from hjyy.sync.adventure import COLLECTED
from hjyy.sync.engine import Properties
from hjyy.sync.live import FieldError, LIVE_VERSION
from hjyy.sync.schema import View
from . import chapter, chapter_rules as rules, task_materials
from .movement import movement_delivery
from .tables import position, positive
from .tw_contracts import sync_event
from .visibility import Actor, Stationary

COLLECT_TAG_TASK = 1


@dataclass(slots=True)
class Collection:
    actor: Actor
    tid: str
    task_no: int
    scene: int
    expires: float
    deadline: float | None = None
    start_pos: object = None
    interrupted: bool = False

    @classmethod
    def create(cls, world, player, tid, number, no, xyz, yaw, now):
        entity = world.app.entity('CollectedEntity', new_id())
        data = dict(No=no, collect_tag=COLLECT_TAG_TASK, collector_num=0,
                    extra_data=dict(task_id=tid), VPlayer=player.actor.entity.wire_id)
        body = Stationary(xyz, yaw)
        actor = Actor(entity, Properties(entity.guid, COLLECTED, LIVE_VERSION, data), body, template=no)
        return cls(actor, tid, number, player.actor.body.spaceno,
                   now + world.tw.get('collection_stuffs', no)['lifespan'])

    def matches(self, desired):
        return desired == (self.tid, self.task_no, self.actor.template,
                           self.actor.body.position, self.actor.body.yaw)

    def observe(self, actor):
        # Ignore a float32 echo of the same pose. Do not let an out-and-back
        # between two world ticks hide movement during a collection.
        if self.deadline is not None and actor.transform().pos != self.start_pos:
            self.interrupted = True

    def available(self, player, stuff, now):
        actor = player.actor
        member = player.view.members.get(self.actor.guid)
        return (not player.pending and not player.air.active and not player.combat.forbid_move
                and member is not None and member.actor is self.actor
                and now < self.expires and not self.interrupted
                and actor.body.spaceno == self.scene
                and math.dist(actor.body.position, self.actor.body.position) <= stuff['mining_distance']
                and actor.properties.snapshot_root('attr', View.OWNER)['HP'] > 0
                and not actor.properties.snapshot_root('mount', View.OWNER)['is_riding'])


def placement(tw, row, task, scene, origin=None):
    """The private view has one slot. Use an authored pose, never a random offset."""
    if row.get('collection_stuff_world') != scene:
        return
    for no, amount in rules._collect_targets(row).items():
        if not positive(amount) or task.get(rules.COLLECT, {}).get(no, 0) >= amount:
            continue
        stuff = tw.rows['collection_stuffs'].get(no)
        if (not stuff or stuff.get('No') != no
                or not all(type(stuff.get(k)) in (float, int) and 0 < stuff[k] < math.inf
                           for k in ('duration', 'mining_distance', 'lifespan'))):
            continue
        if row.get('collection_stuff_no'):
            counts = dict(zip(row['collection_stuff_no'], row.get('collection_stuff_num', ())))
            if not positive(counts.get(no)):
                continue
            poses = [(row.get('collection_stuff_pos'), row.get('collection_stuff_yaw'))]
        else:
            points = tw.rows.get(f'spaces.s{scene}.collection_stuffs', {})
            poses = [(p.get('position'), p.get('orientation')) for p in points.values()
                     if p.get('collection_stuffs_no') == no and p.get('is_loaded') == 1]
        valid = [(no, xyz, yaw) for xyz, yaw in poses
                 if position(xyz) and type(yaw) in (int, float) and math.isfinite(yaw)]
        if valid:
            return min(valid, key=lambda p: math.dist(origin, p[1])) if origin else valid[0]


def objective(tw, player):
    tasks = player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)
    body = player.actor.body
    targets = []
    for tid, task in chapter.instances(tasks):
        if task.get('ID') != tid or task.get('state') != chapter.DOING:
            continue
        row = tw.get('tasks', task['No'])
        if target := placement(tw, row, task, body.spaceno, body.position):
            targets.append((tid, task['No'], *target))
    # Other active quests must remain playable while a distant one is tracked.
    return min(targets, key=lambda t: (math.dist(body.position, t[3]), t[0] != tasks.get(chapter.CURRENT)),
               default=None)


async def begin_locked(world, player, eid):
    node = player.view.collection
    if node is None or type(eid) is not bytes or eid != node.actor.entity.wire_id:
        # The client checks only the boolean success path. Never reflect
        # another player's entity ID or arbitrary bytes in a rejection.
        await player.session.reply('rpc_cannot_collect', b'', b'')
        return 'unknown_collection'
    if node.deadline is not None:
        return 'already_collecting'
    stuff = world.tw.get('collection_stuffs', node.actor.template)
    now = time.monotonic()
    if not node.matches(objective(world.tw, player)) or not node.available(player, stuff, now):
        await player.session.reply('rpc_cannot_collect', eid, b'')
        return 'collection_unavailable'
    node.deadline = now + stuff['duration']
    node.start_pos = player.actor.transform().pos
    # StateMining.enter/leave expose the animation only. None of these
    # collection rows have optional prepare/end bubble text.
    player.actor.sync(sync_event('Mining'), dict(No=node.actor.template, fake=False,
                                                yaw=player.actor.body.yaw, bubble_idx=-1), owner=False)
    with node.actor.properties.edit() as data:
        data['collector_num'] = 1
    async with movement_delivery(player.session):
        await player.session.reply('rpc_start_show_collect_bar', str(node.actor.template), eid)
        await world.flush_owner(player)


async def abandon_locked(world, player, *args):
    if args and args[0] not in (b'E_FAIL', b'E_CANNOT_SWITCH_STATE', b'E_BEHIT', b'E_GIVEUP'):
        return 'invalid_interruption'
    node = player.view.collection
    if node is not None and node.deadline is not None:
        node.deadline = node.start_pos = None
        node.interrupted = False
        player.actor.sync(sync_event('MiningEnd'), dict(bubble_idx=-1, normal_leave=False), owner=False)
        with node.actor.properties.edit() as data:
            data['collector_num'] = 0
        async with movement_delivery(player.session):
            await player.session.reply('rpc_hide_collect_bar')
            await world.flush_owner(player)


async def tick_locked(world, player, now):
    """Only the character's world tick can complete a pending collection."""
    node = player.view.collection
    desired = objective(world.tw, player)
    if node and (now >= node.expires or not node.matches(desired) or node.scene != player.actor.body.spaceno):
        await abandon_locked(world, player)
        player.view.collection = node = None
    if node is None:
        if desired:
            player.view.collection = Collection.create(world, player, *desired, now)
        return
    if node.deadline is None:
        return
    node.observe(player.actor)
    stuff = world.tw.get('collection_stuffs', node.actor.template)
    if not node.available(player, stuff, now):
        await abandon_locked(world, player)
        return
    if now < node.deadline:
        return

    keys = [rules.COLLECT]

    def collect(data):
        task = data[chapter.TASKS][node.tid]
        for no, amount in zip(stuff.get('stuffs_no', ()), stuff.get('stuffs_num', ()), strict=True):
            task_materials._catalog(world.tw, no).load(world.tw).grant(data, no, amount)
        counts = task.setdefault(rules.COLLECT, {})
        counts[node.actor.template] = counts.get(node.actor.template, 0) + 1
        keys.extend(chapter._refresh_material_progress(data, world.tw, node.tid))
        return b'collection'

    try:
        receipt = await world.change_locked(player, 'chapter.collect.' + node.actor.entity.wire_id.hex(), collect)
    except FieldError as exc:
        if exc.reason not in ('bag_full', 'over_limit'):
            raise
        await abandon_locked(world, player)
        await player.session.reply('rpc_cannot_collect', node.actor.entity.wire_id, b'')
        return
    player.actor.sync(sync_event('MiningEnd'), dict(bubble_idx=-1, normal_leave=True), owner=False)
    # Publish the private counter before the UI's completion callback runs.
    await chapter.notify_locked(world, player, receipt, node.tid, node.task_no,
                                chapter.MODIFY, keys=tuple(keys))
    player.view.collection = None
    await player.session.reply('rpc_hide_collect_bar')

"""TW 一人一狗, server-only draft. Entry requires a witnessed conversation with 林客."""
import math
import random
import time
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import FieldError, LIVE_VERSION, NPC
from hjyy.sync.schema import View
from . import chapter_rules as rules, draft_rewards
from .movement import movement_delivery
from .tables import TableError, positive, position
from .visibility import Actor, Stationary

IDX, GROUP, SCENE, SERIAL, TEMPLATE = 295, 262, 5, 663, 3669
FIRST, LAST = 5292, 5313
CHAIN = tuple(range(FIRST, LAST + 1))
COLLECTIONS = dict(zip(CHAIN[1:-1:2], range(3012, 3022), strict=True))
COUNT = 'need_collection_stuff_num'
# common/consts/adventure_consts.py and task_const.py.
EXPIRE_SECONDS = 300
HAPPENED, CONFIRM = 1, 3
OK, EXPIRED, CANNOT_FETCH = 1, 2, 5
FINISH_COLLECTION = 55


def verify(tw):
    """Check both directions, all ten placements and the reviewed reward boundary."""
    entry = tw.get('adventure', IDX)
    start = tw.get('tasks', FIRST)
    if (entry.get('id') != IDX or entry.get('group') != GROUP or entry.get('connect_npc_no') != (TEMPLATE,)
            or entry.get('add_task_no') != FIRST or entry.get('try_times') != 1
            or entry.get('percentage') != 0.3 or start.get('player_level') != (68, 200)
            or start.get('in_space_no') != SCENE or tw.get('pre_task_dialogs', FIRST).get('type') != 1
            or any(tw.get('adventure_trigger', name).get('adventure_list') != (IDX,)
                   for name in (f'chat_npc_{TEMPLATE}', f'group_list_{GROUP}'))
            or tw.get('adventure_task_to_idx', FIRST).get('id_list') != (IDX,)
            or tw.get('adventure_tasks', IDX).get('task_nos') != CHAIN
            or tw.get('adventure_finish', LAST).get('finished_adventure') != IDX):
        raise TableError('adventure', IDX, reason='unverified_trigger')
    for i, number in enumerate(CHAIN):
        row, dialog = tw.get('tasks', number), tw.get('finish_task_dialogs', number)
        if (row.get('no') != number or row.get('task_type') != 7 or row.get('adventure_task_group') != IDX
                or row.get('task_npc_world') != SCENE or row.get('open_level') != 1
                or row.get('pre_task', ()) != CHAIN[max(i - 1, 0):i]
                or row.get('post_task', ()) != CHAIN[i + 1:i + 2]
                or tw.get('adventure_reverse_tasks', number).get('adventure') != IDX
                or dialog.get('task_no') != number or dialog.get('type') != 2
                or row.get('exp') != 500 or number != LAST and any(
                    k == 'gold' or 'reward' in k for k in row)):
            raise TableError('tasks', number, reason='unverified_adventure_task')
        no = COLLECTIONS.get(number)
        speakers = {page.get('npc_no') for page in dialog['talk_content']}
        if not no:
            if (row.get('finish_npc_no') != TEMPLATE or not {TEMPLATE} <= speakers <= {0, TEMPLATE}
                    or row.get('collection_stuff_no')):
                raise TableError('tasks', number, reason='unverified_dialog')
            continue
        stuff = tw.get('collection_stuffs', no)
        yaw = row.get('collection_stuff_yaw')
        if (row.get('finish_npc_no') or speakers != {0} or row.get('collection_stuff_world') != SCENE
                or row.get('collection_stuff_no') != (no,) or row.get('need_collection_stuff_no') != (no,)
                or row.get('collection_stuff_num') != (1,) or row.get(COUNT) != (1,)
                or not position(row.get('collection_stuff_pos'))
                or type(yaw) not in (int, float) or not -math.tau <= yaw <= math.tau
                or stuff.get('No') != no or stuff.get('show') != 2
                or any(stuff.get(k) != 1 for k in ('type', 'gameplay', 'collect_mode', 'miner_limit', 'disappear'))
                or stuff.get('lifespan') != 600 or stuff.get('mining_distance') != 4.0
                or stuff.get('duration') != 3.0 or stuff.get('prepare_talk_content') or stuff.get('change_dialogs')):
            raise TableError('tasks', number, reason='unverified_collection')


def actor(app, scenes):
    verify(scenes.tw)
    point, npc = scenes.point(SCENE, SERIAL), scenes.tw.get('npcs', TEMPLATE)
    if (point['npc'] != TEMPLATE or point['blocked'] != ('is_loaded', 'battle_type')
            or point['is_loaded'] != 1 or npc.get('is_battle_type') != 1
            or any(point[k] for k in ('task_conditions', 'local_tasks', 'battle_tasks', 'creation_rows'))):
        raise TableError('spaces.s5.npc', SERIAL, reason='unverified_adventure_npc')
    entity = app.entity('BattleNpc', new_id())
    # BattleNpc inherits Npc.No/serial_id. Its own base is server-only.
    props = {'No': TEMPLATE, 'serial_id': SERIAL}
    return Actor(entity, Properties(entity.guid, NPC, LIVE_VERSION, props),
                 Stationary(point['position'], point['yaw']), SERIAL, TEMPLATE)


def _waiting(expiry):
    return {'happened': {IDX: 1}, 'waiting_adventure': {IDX: expiry}}


def _accepted(timestamp):
    return {'happened': {IDX: 1}, 'finished': {IDX: 1}, 'first_trig_time': {IDX: timestamp}}


def validate(data, tw):
    """Keep this task prefix independent of the prologue and unrelated hand-ins."""
    state = data.get('adventure', {})
    done = set(data['tasks_finish_map']).intersection(CHAIN)
    active = [v for k, v in data['tasks_data'].items() if k != 'current_task_id' and v.get('No') in CHAIN]
    if not state and not done and not active:
        return
    # The upper level bound is an entry condition. Earning XP after a
    # successful roll must not break a pending prompt or a later login.
    if tw is not None and data['base']['level'] >= tw.get('tasks', FIRST)['player_level'][0]:
        expires = state.get('waiting_adventure', {}).get(IDX)
        if not done and not active and positive(expires) and expires > EXPIRE_SECONDS and state == _waiting(expires):
            return
        start = state.get('first_trig_time', {}).get(IDX)
        # The P9 validation view strips finally_finished when other adventures
        # are present. The entire completed prefix remains authoritative.
        if (not active and done == set(CHAIN) and positive(start)
                and state in (_accepted(start), dict(_accepted(start), finally_finished={IDX: 1}))):
            return
        if (len(active) == 1 and positive(start) and state == _accepted(start)
                and done == set(CHAIN[:len(done)]) and len(done) < len(CHAIN)
                and active[0]['No'] == CHAIN[len(done)] and active[0]['state'] == 3):
            task = active[0]
            no = COLLECTIONS.get(task['No'])
            fields = set(task) - {'No', 'ID', 'state'}
            if (fields <= {rules.DIALOG, COUNT}
                    and task.get(rules.DIALOG, True) is True
                    and (COUNT not in task or no and task[COUNT] == {no: 1})
                    and (not no or not task.get(rules.DIALOG) or COUNT in task)):
                return
    raise FieldError(('adventure',), 'invalid_adventure_state')


def eligible_level(tw, level):
    low, high = tw.get('tasks', FIRST)['player_level']
    return low <= level <= high


def nearby(world, player):
    actor, body = world.adventure_npc, player.actor.body
    if not actor or body.spaceno != SCENE or player.pending or player.air.active or player.combat.dead:
        return False
    member = player.view.members.get(actor.guid)
    return (member is not None and member.actor is actor
            and math.dist(body.position, actor.body.position) <= rules.NPC_RADIUS)


async def _notify(world, player, receipt, event, code, **details):
    async with movement_delivery(player.session):
        await world.flush_owner(player)
        await player.session.reply('adventure_do_event', dict(event=event, errcode=code, data=dict(idx=IDX, **details)))
    await world.app.db.delivered(receipt)


def status(player):
    props = player.actor.properties
    return props.snapshot_root('adventure', View.OWNER) if props.has_root('adventure') else {}


async def chat_ended_locked(world, player):
    """One roll per matched chat. The unit of cd_time cannot be inferred from the client."""
    from . import p9_jianghu_adventure as other
    props = player.actor.properties
    current = status(player)
    if (not nearby(world, player) or other.legacy_state(current) or current.get('waiting_adventure')
            or props.snapshot_root('attr', View.OWNER)['HP'] <= 0
            or not eligible_level(world.tw, props.snapshot_root('base', View.OWNER)['level'])):
        return
    if random.random() >= world.tw.get('adventure', IDX)['percentage']:
        return
    expires = int(time.time()) + EXPIRE_SECONDS

    def offer(data):
        other.set_legacy(data, _waiting(expires))
        return b'adventure'

    receipt = await world.change_locked(player, uuid4().hex, offer)
    await _notify(world, player, receipt, HAPPENED, OK, expire_ts=expires)


async def confirm_locked(world, player, idx, opt=1):
    from . import chapter, p9_jianghu_adventure as other
    if type(idx) is not int or idx != IDX or type(opt) is not int or opt not in (0, 1):
        return 'invalid_confirmation'
    expires = status(player).get('waiting_adventure', {}).get(IDX)
    if not expires:
        return 'not_waiting'
    now = int(time.time())
    code = EXPIRED if now >= expires else OK
    if opt and code == OK:
        props = player.actor.properties
        if (player.actor.body.spaceno != SCENE or props.snapshot_root('attr', View.OWNER)['HP'] <= 0
                or not eligible_level(world.tw, props.snapshot_root('base', View.OWNER)['level'])):
            code = CANNOT_FETCH
    accepted = opt and code == OK

    def confirm(data):
        other.set_legacy(data, _accepted(expires - EXPIRE_SECONDS) if accepted else {})
        if accepted:
            chapter._start(data[chapter.TASKS], FIRST)
        return b'confirm'

    receipt = await world.change_locked(player, uuid4().hex, confirm)
    if accepted:
        tid = player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)[chapter.CURRENT]
        await chapter.notify_locked(world, player, receipt, tid, FIRST, chapter.INSERT)
        await player.session.reply('adventure_do_event', dict(event=CONFIRM, errcode=OK, data=dict(idx=IDX)))
    else:
        await _notify(world, player, receipt, CONFIRM, code)


async def expire_locked(world, player):
    expires = status(player).get('waiting_adventure', {}).get(IDX)
    if expires and time.time() >= expires:
        await confirm_locked(world, player, IDX, 0)


async def request_locked(world, player, name, tid, item):
    from . import chapter
    number = item['No']
    if not world.adventure_npc or player.actor.body.spaceno != SCENE:
        return 'wrong_scene'
    if name not in ('finish_npc_dialog', 'finish_task'):
        return 'unrelated_action'
    if number in COLLECTIONS:
        if not item.get(COUNT):
            return await chapter._failure(player.session, name, tid, number, FINISH_COLLECTION)
    elif not nearby(world, player):
        return await chapter._failure(player.session, name, tid, number, 18)
    if name == 'finish_npc_dialog':
        if item.get(rules.DIALOG):
            return 'already_spoken'
        return await chapter._mark(world, player, tid, number, rules.DIALOG)
    if not item.get(rules.DIALOG):
        return await chapter._failure(player.session, name, tid, number, rules.REQUIRED[rules.DIALOG])
    row = world.tw.get('tasks', number)
    if number == LAST:
        level = player.actor.properties.snapshot_root('base', View.OWNER)['level']

        def grant_points(base, pairs):
            # money_consts:220 and avatar/player_base:41 map TYPE_TIANJI_POINT
            # to the owner. Use the level before the task's direct XP grant.
            (token, curve), = pairs
            if token != 22 or world.tw.get('wealth_token_definition', token)['token_id'] != token:
                raise rules.RewardError(('base',), 'unsupported_reward_channel')
            points = draft_rewards.amount(world.app.config, 'token_id', curve, level)
            if points is None:
                raise rules.RewardError(('base',), 'missing_reward_money')
            base['tianji_point'] = base.get('tianji_point', 0) + points
    else:
        grant_points = None
        successor, = row['post_task']

    def finish(data):
        tasks = data[chapter.TASKS]
        rules.award(data, world, row, grant_tokens=grant_points)
        data[chapter.FINISHED][number] = True
        del tasks[tid]
        tracked = tasks.get(chapter.CURRENT)
        if number == LAST:
            data['adventure'].setdefault('finally_finished', {})[IDX] = 1
            if tracked == tid:
                del tasks[chapter.CURRENT]
            return b'finished'
        chapter._start(tasks, successor)
        if tracked in tasks:
            tasks[chapter.CURRENT] = tracked
        return b'finished'

    try:
        receipt = await world.change_locked(player, 'chapter.finish_task.' + tid, finish)
    except rules.RewardError as exc:
        if exc.reason == 'missing_reward_money':
            await chapter._failure(player.session, name, tid, number, chapter.STATE_ERROR)
            return exc.reason
        return await chapter._reward_failure(player.session, tid, number, exc)
    except FieldError as exc:
        if exc.reason not in ('bag_full', 'over_limit'):
            raise
        return await chapter._failure(player.session, name, tid, number, chapter.STATE_ERROR)
    await chapter.notify_locked(world, player, receipt, tid, number, chapter.DELETE, client=True)

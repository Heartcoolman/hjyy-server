"""Jiangnan hand-in and inventory projections for active owner tasks."""
import math

from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import FieldError, LIVE_VERSION, NPC
from . import chapter_rules as rules, task_materials as materials
from .tables import TableError, positive, position
from .tw_data import generation_index
from .story_engine import locked_catalog
from .visibility import Actor, Stationary

NUMBER = 19080  # Existing local console command: @chapter offer 19080
HAND_IN = 'task_finish_hand_in_npc'
HANDED = 'finish_hand_in_npc'
NORMAL = 'finish_hand_normal_stuffs'


def _standalone(row):
    scene = row.get('receiver_space_id')
    return (row.get('task_type') == 3 and not row.get('pre_task') and not row.get('post_task')
            and not row.get('school_no') and not row.get('normal_stuffs_prop')
            and row.get('normal_stuffs_no') and positive(row.get('receiver_id'))
            and positive(scene) and scene == row.get('target_space') == row.get('task_npc_world')
            and position(row.get('target_position')))


def _receivers(tw):
    # The runtime publishes one shared actor for this standalone hand-in family.
    rows = [row for row in tw.rows['tasks'].values() if _standalone(row)]
    if len({(row['receiver_space_id'], row['receiver_id']) for row in rows}) > 1:
        raise TableError('tasks', reason='ambiguous_hand_in_family')
    return frozenset(row['no'] for row in rows)


def numbers(tw):
    return generation_index(tw, 'task.receivers', None, lambda: _receivers(tw))


def stage(tw, number=NUMBER):
    row = tw.get('tasks', number)
    npc = row.get('receiver_id')
    dialog = tw.get('finish_task_dialogs', number)
    if (number not in numbers(tw) or row.get('no') != number or row.get('finish_npc_no', npc) != npc
            or dialog.get('task_no') != number or dialog.get('type') != 2
            or npc not in {page.get('npc_no') for page in dialog.get('talk_content', ())}
            or any(npc in tw.rows[name].get(number, {}).get('npc_list', ())
                   for name in ('task_show_npcs', 'task_hide_npcs', 'task_delete_npcs'))):
        raise TableError('tasks', number, reason='unsupported_receiver')
    return row


def placement(tw, row):
    table = f"spaces.s{row['receiver_space_id']}.npc"

    def unique_point():
        points = [(k, v) for k, v in tw.rows[table].items() if v.get('npc_no') == row['receiver_id']]
        if len(points) != 1:
            raise TableError(table, reason='ambiguous_receiver')
        serial, point = points[0]
        if (point.get('serial_id') != serial or not position(point.get('position'))
                or point.get('is_loaded') != 1):
            raise TableError(table, serial, reason='invalid_receiver')
        return point

    return generation_index(tw, 'task.receiver_point', (table, row['receiver_id']), unique_point)


def __getattr__(name):
    # runtime and entrance_npcs read this scene before constructing the actor.
    if name == 'SCENE':
        return locked_catalog().get('tasks', NUMBER)['receiver_space_id']
    raise AttributeError(name)


def actor(app, scenes):
    tw = scenes.tw
    row = stage(tw)
    scene, template = row['receiver_space_id'], row['receiver_id']
    serial = placement(tw, row)['serial_id']
    point = scenes.point(scene, serial)
    npc = tw.get('npcs', template)
    if (point['npc'] != template or point['blocked'] != ('is_loaded',) or point['is_loaded'] != 1
            or npc.get('chang_task_1') or npc.get('create_server_newbie')
            or template in tw.rows['local_npc_with_task']):
        raise TableError(f'spaces.s{scene}.npc', serial, reason='unverified_npc')
    entity = app.entity('Npc', new_id())
    data = {'No': template, 'serial_id': serial, 'base': {'GraphParameters': {}}}
    return Actor(entity, Properties(entity.guid, NPC, LIVE_VERSION, data),
                 Stationary(point['position'], point['yaw']), serial, template)


def nearby(world, player, row):
    npc, body = world.task_receiver, player.actor.body
    if not npc or body.spaceno != row['receiver_space_id'] or player.pending or player.air.active:
        return False
    member = player.view.members.get(npc.guid)
    return (member is not None and member.actor is npc and npc.template == row['receiver_id']
            and npc.placement == placement(world.tw, row)['serial_id']
            and math.dist(body.position, npc.body.position) <= rules.NPC_RADIUS)


def validate(state, tw, tid):
    item = state['tasks_data'][tid]
    row = stage(tw, item['No'])
    flags = {rules.DESTINATION, rules.DIALOG, NORMAL, HANDED}
    derived = materials.progress(state, tw, tid)
    fields = set(item) - {'No', 'ID', 'state'}
    if (item['state'] != 3 or state['base']['level'] < row['open_level']
            or not fields <= set(derived) | flags
            or any(item.get(k) != v for k, v in derived.items())
            or any(item[k] is not True for k in flags & fields)
            or (NORMAL in item) != (HANDED in item)
            or rules.DIALOG in item and not {HANDED, rules.DESTINATION} <= fields):
        raise FieldError(('tasks_data',), 'invalid_hand_in')


def refresh(state, tw):
    from . import chapter, cycled_tasks, scletter
    scletter.reconcile(state, tw)
    for tid, item in chapter.instances(state['tasks_data']):
        if item.get('No') in numbers(tw):
            item.update(materials.progress(state, tw, tid))
            continue
        if item.get('state') != chapter.DOING:
            continue
        row = tw.rows['tasks'].get(item['No'], {})
        if row.get('need_collection_stuff_no'):
            # World._watch runs the shared mining timer only with an
            # AdventureProp. A new player may have no adventure history.
            state.setdefault('adventure', {})
        if tid in cycled_tasks.school_ids(tw) or materials.has_objective(row):
            # Keep required and held counts in the same revision as purchases
            # and material transfers to the next task.
            chapter._refresh_material_progress(state, tw, tid)
        if (row.get('task_play_finish') == (rules.PLAY_EVENTS['E_EQUIP_CHARACTER_FACE'],)
                and len(row.get('task_play_finish_param', ())) == 1):
            if materials.wearing(state, tw, row):
                # Equipment is a current-state predicate, not a repeatable event.
                item[rules.GAMEPLAY] = 1
            else:
                item.pop(rules.GAMEPLAY, None)
        # Backfill EW9 owner snapshots and keep an unequip from leaving a stale 1/1.
        games = row.get('task_play_finish', ())
        if len(games) == 1 and item.get(rules.GAMEPLAY):
            item[rules.PLAY_TIMES] = {games[0]: item[rules.GAMEPLAY]}
        else:
            item.pop(rules.PLAY_TIMES, None)

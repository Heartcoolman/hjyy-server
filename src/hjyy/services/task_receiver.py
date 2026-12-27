"""Jiangnan hand-in and inventory projections for active owner tasks."""
import math

from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import FieldError, LIVE_VERSION, NPC
from . import chapter_rules as rules, task_materials as materials
from .tables import TableError
from .visibility import Actor, Stationary

NUMBER, SCENE, SERIAL, TEMPLATE = 19080, 5, 643, 19019
HAND_IN = 'task_finish_hand_in_npc'
HANDED = 'finish_hand_in_npc'
NORMAL = 'finish_hand_normal_stuffs'


def stage(tw):
    row = tw.get('tasks', NUMBER)
    if (row.get('no') != NUMBER or row.get('task_type') != 3 or row.get('pre_task')
            or row.get('post_task') or row.get('receiver_id') != TEMPLATE
            or not all(row.get(k) == SCENE for k in ('task_npc_world', 'target_space', 'receiver_space_id'))
            or tw.get('finish_task_dialogs', NUMBER)['talk_content'][0]['npc_no'] != TEMPLATE):
        raise TableError('tasks', NUMBER, reason='unsupported_receiver')
    return row


def actor(app, scenes):
    tw = scenes.tw
    stage(tw)
    point = scenes.point(SCENE, SERIAL)
    npc = tw.get('npcs', TEMPLATE)
    if (point['npc'] != TEMPLATE or point['blocked'] != ('is_loaded',) or point['is_loaded'] != 1
            or npc.get('chang_task_1') or npc.get('create_server_newbie')
            or TEMPLATE in tw.rows['local_npc_with_task']
            or any(TEMPLATE in tw.rows[name].get(NUMBER, {}).get('npc_list', ())
                   for name in ('task_show_npcs', 'task_hide_npcs', 'task_delete_npcs'))):
        raise TableError('spaces.s5.npc', SERIAL, reason='unverified_npc')
    entity = app.entity('Npc', new_id())
    data = {'No': TEMPLATE, 'serial_id': SERIAL, 'base': {'GraphParameters': {}}}
    return Actor(entity, Properties(entity.guid, NPC, LIVE_VERSION, data),
                 Stationary(point['position'], point['yaw']), SERIAL, TEMPLATE)


def nearby(world, player):
    npc, body = world.task_receiver, player.actor.body
    if not npc or body.spaceno != SCENE or player.pending or player.air.active:
        return False
    member = player.view.members.get(npc.guid)
    return (member is not None and member.actor is npc and npc.template == TEMPLATE
            and math.dist(body.position, npc.body.position) <= rules.NPC_RADIUS)


def validate(state, tw, tid):
    row = stage(tw)
    item = state['tasks_data'][tid]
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
    from . import chapter, cycled_tasks
    for tid, item in chapter.instances(state['tasks_data']):
        if item.get('No') == NUMBER:
            item.update(materials.progress(state, tw, tid))
            continue
        if item.get('state') != chapter.DOING:
            continue
        row = tw.rows['tasks'].get(item['No'], {})
        if row.get('need_collection_stuff_no'):
            # World._watch runs the shared mining timer only with an
            # AdventureProp. A new player may have no adventure history.
            state.setdefault('adventure', {})
        if tid in cycled_tasks.SCHOOL_IDS or (row.get('normal_stuffs_no') and row.get('task_type') == 1):
            # Keep required and held counts in the same revision as purchases
            # and material transfers to the next task.
            chapter._refresh_material_progress(state, tw, tid)
        elif row.get('task_type') == 5 and row.get('seller_stuff_no'):
            # TW task_checker:285–290 reads even zero-count seller entries.
            from . import p9_jianghu_adventure
            if p9_jianghu_adventure.goal_task(tw, item['No']):
                chapter._refresh_material_progress(state, tw, tid)

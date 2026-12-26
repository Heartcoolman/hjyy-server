"""Match an unimplemented TW request to existing owner state without logging its values."""
from hjyy.services.chapter import instance_key
from hjyy.sync.schema import View
from hjyy.services.task_items import NORMAL_BAG, BAG
from hjyy.services.outfits import OutfitError
from hjyy.services.tables import positive


_TASK_CALLS = frozenset(('fetch_task', 'try_finish_task_event', 'finish_task_position',
                         'finish_npc_dialog', 'finish_task', 'rpc_task_finish_interact_npc'))
_WATCH = _TASK_CALLS | {'rpc_use_stuff', 'rpc_change_current_task'}


def _item(world, state, value):
    key = instance_key(value)
    if key is None:
        return {'match': 'unexpected_id_shape'}
    found = [(bag, state[bag][key]) for bag in (NORMAL_BAG, BAG) if key in state.get(bag, {})]
    if len(found) != 1:
        return {'match': 'no_unique_owner_item'}
    bag, item = found[0]
    result = dict(match='owner_item', container=bag, template=item['No'])
    if bag != NORMAL_BAG:
        return result
    row = world.tw.get('stuff_items', item['No'])
    body = state['base']['body_type']
    matches = [v for b, v in row.get('shape_meshes_list', ()) if b == body and positive(v)]
    if len(matches) == 1:
        view = matches[0]
        try:
            if item['No'] in world.outfits.eligible_items(state['base'], view):
                result['candidate_view'] = view
        except OutfitError:
            result['preview'] = 'unverified'
    return result


def observe(session, index, name, args, kwargs):
    """Return a bounded, derived table reference only. No dispatch or state mutation."""
    if (name not in _WATCH or kwargs or len(args) != 1 or session.state != 'IN_GAME'
            or not session.app.config.catalog_items or session.entity.kind != 'PlayerAvatar'):
        return None
    world, catalog = session.app.world, session.app.rpc_catalog
    method = catalog.get(index) if catalog else None
    if (world is None or method is None or method.name != name
            or (1, 0) not in method.sampled_arities):
        return None
    player = world.players.get(session.entity.guid)
    if not player or player.session is not session:
        return None
    state = player.actor.properties.snapshot(View.OWNER)
    value, = args
    if name == 'rpc_use_stuff':
        try:
            return _item(world, state, value)
        except (TypeError, KeyError, ValueError):
            return {'match': 'unverified_reference'}
    if name == 'rpc_change_current_task':
        if type(value) is not list or len(value) != 2:
            return {'match': 'unexpected_tracking_shape'}
        value = value[1]
    task = state['tasks_data'].get(instance_key(value))
    if task is None:
        return {'match': 'no_owner_task'}
    return dict(match='owner_task', template=task['No'], task_state=task['state'])

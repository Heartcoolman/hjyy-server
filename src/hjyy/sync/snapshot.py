"""Projection to a creation snapshot. M1 §3.3 leaves wire deltas unresolved."""
from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from .avatar import LOGIN, SCHEMA_VERSION
from .delta import Delivery
from .engine import Properties
from . import equipment, p10_shenbing, zongmen_draw
from .schema import View

BAG_METADATA = frozenset(('capacity', 'initialized', 'migrate_from_normal_stuffs', 'auto_recycle_stuffs'))


def _bag_fields(bag):
    """Project a validated TW bag without altering the one-based SQLite records.

    Item.wrap_count reads 'wc' (container/item.py:63). Bag.count counts
    occupied slots, not units (container/bag.py:316,340,382,456).
    """
    items, metadata = {}, {}
    for key, value in bag.items():
        if key in BAG_METADATA:
            metadata[key] = value.copy() if isinstance(value, dict) else value
            continue
        entry = value.copy()
        entry.update(ID=key, index=entry['index'] - 1, wc=entry.pop('wrap_count'))
        items[key] = entry
    return dict(metadata, count=len(items)) | items


def outfit_fields(fields):
    """Project the same public appearance on entry and subsequent updates.

    EquipService.get_view_by_type:636 reads str(view_type) -> No.
    get_all_views_by_entity:567 and view._init_server_view:1239 resolve
    EquipView.ID via Bag.get_item_by_ID and read No. A unique worn view
    uses its decimal number as a local bag key. Never send the planner's
    internal slot as EquipView.index. Fixture wardrobes have no dress_pos.
    """
    equip = fields.get('equip_views')
    if not equip or 'dress_pos' not in equip:
        return fields
    worn = equip['dress_views']
    wire = dict(equip, dress_views={str(item['index']): no for no, item in worn.items()})
    for no, item in worn.items():
        wire[str(no)] = entry = dict(ID=str(no), No=no)
        for field in ('hair_cur_plan', 'attach_offset'):
            if field in item:
                entry[field] = item[field]
        if 'dyeing_param' in item:
            param = item['dyeing_param']
            entry.update(dyeing_param=param['meshes'] + param['transform'],
                         dyeing_color=item['dyeing_color'])
    # attach_view._dress_pos_set:455 reads a position by str(view_no).
    wire['dress_pos'] = {str(no): pos for no, pos in equip['dress_pos'].items()
                         if 'has_views' in equip or no in worn}
    if 'has_views' in wire:
        wire['has_views'] = {str(no): end for no, end in wire['has_views'].items()}
    return dict(fields, equip_views=wire)


def owner_fields(fields):
    """Use the same projection for character creation and live owner updates."""
    result = fields.copy()
    death = fields.get('base', {}).get('dead_client_info')
    if death and 'killer_name' in death:
        info = death.copy()
        info['killer'] = info.pop('killer_name')
        result['base'] = dict(fields['base'], dead_client_info=info)
    # Tasks.current_task_id is CustomListType (avatar/tasks.py:199).
    # Keep the saved owner key stable. TaskService:101–111 reads slot 1.
    tasks = fields.get('tasks_data')
    if tasks and 'current_task_id' in tasks:
        result['tasks_data'] = dict(tasks, current_task_id=['', tasks['current_task_id']])
    for name in ('normal_stuffs_data', 'task_stuffs_data', 'diamond_stuffs_data',
                 'identity_stuffs_data', 'elite_chef_stuffs_data', 'mentor_stuffs_data',
                 'toy_stuffs_data', 'secret_book_stuffs_data', 'jingmai_stuffs_data', zongmen_draw.BAG,
                 'offline_work_stuffs_data'):
        bag = fields.get(name)
        if bag and 'capacity' in bag:
            result[name] = _bag_fields(bag)
    equipment.project(result)
    p10_shenbing.project(result)
    return outfit_fields(result)


def creation_props(state: Properties, batch: Delivery, *, position=None, appearance=None, social=None) -> pb.AoiProp:
    """Encode one still-pending initial snapshot, with no operation/recipient inference."""
    state.check_pending(batch)
    if batch.snapshot is None:
        raise ValueError('Incremental wire operations have not been verified')
    result = pb.AoiProp(guid=batch.audience.target_guid)
    if position is not None:
        if position.guid != result.guid:
            raise ValueError('Position belongs to a different target')
        result.pos.CopyFrom(position)
    fields = batch.snapshot
    if batch.audience.view is View.OWNER:
        fields = owner_fields(fields)
    else:
        fields = outfit_fields(fields)
    if appearance is not None:
        if batch.audience.view is not View.OWNER:
            raise ValueError('Creation appearance is private')
        fields['appearance'] = {**appearance, **fields.get('appearance', {})}
    if social:
        if batch.audience.view is not View.OWNER:
            raise ValueError('Social fields are private')
        # The chat store owns unread counts, the checkpoint owns custom frames.
        if 'chat' in social:
            fields['chat'] = {**fields.get('chat', {}), **social['chat']}
        if 'friends' in social:
            fields['friends'] = social['friends']
        if 'spe_follow' in social:
            fields['spe_follow'] = social['spe_follow']
    result.props.extend(assignments(fields))
    return result


def login_properties(char, guid, server_id):
    """Construct owner fields for M0. Do not infer progression from missing data."""
    values = {'base': dict(nickname=char.nickname, level=char.level, school=char.school,
                           body_type=char.body_type, server_hostnum=server_id,
                           face_info_version=char.face_info_version, GraphParameters={}),
              'hostnum': server_id,
              'tasks_data': {}, 'tasks_finish_map': {},
              # M0 has no persistent combat system. Spawn alive at a local test value.
              'attr': {'HP': 100, 'HP_MAX': 100}}
    face = char.appearance.get('face_info')
    if char.face_info_version == 2 and isinstance(face, bytes) and face:
        values['base']['face_info'] = face
    return Properties(guid, LOGIN, SCHEMA_VERSION, values, entity_id=char.id)


def owner_login_props(state, batch, char, position):
    """Only the owner receives opaque M0 face and appearance data."""
    if (state.schema is not LOGIN or batch.audience.view is not View.OWNER
            or state.entity_id != char.id):
        raise ValueError('Account bootstrap is private to its character')
    return creation_props(state, batch, position=position, appearance=char.appearance)

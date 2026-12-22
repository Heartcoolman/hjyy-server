"""Projection to a creation snapshot. M1 §3.3 leaves wire deltas unresolved."""
from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from .avatar import LOGIN, SCHEMA_VERSION
from .delta import Delivery
from .engine import Properties
from .schema import View


def _bag_fields(bag):
    """Project a validated TW bag without altering the one-based SQLite records.

    Item.wrap_count reads 'wc' (container/item.py:63). Bag.count counts
    occupied slots, not units (container/bag.py:316,340,382,456).
    """
    items = {}
    for key, value in bag.items():
        if key == 'capacity':
            continue
        entry = value.copy()
        entry.update(ID=key, index=entry['index'] - 1, wc=entry.pop('wrap_count'))
        items[key] = entry
    return dict(capacity=bag['capacity'], count=len(items)) | items


def owner_fields(fields):
    """Use the same projection for character creation and live owner updates."""
    result = fields.copy()
    for name in ('normal_stuffs_data', 'task_stuffs_data'):
        bag = fields.get(name)
        if bag and 'capacity' in bag:
            result[name] = _bag_fields(bag)
    return result


def creation_props(state: Properties, batch: Delivery, *, position=None) -> pb.AoiProp:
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
    props = creation_props(state, batch, position=position)
    props.props.extend(assignments({'appearance': char.appearance}))
    return props

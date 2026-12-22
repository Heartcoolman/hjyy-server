"""Projection to a creation snapshot. M1 §3.3 leaves wire deltas unresolved."""
from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from .avatar import LOGIN, SCHEMA_VERSION
from .delta import Delivery
from .engine import Properties
from .schema import View


def owner_fields(fields):
    """Derived instance identity on TW bag entries. No duplicated ID in the store."""
    result = fields.copy()
    for name in ('normal_stuffs_data', 'task_stuffs_data'):
        bag = fields.get(name)
        if bag and 'capacity' in bag:
            # Both TW bags address the first visible cell as zero. Keep
            # existing laboratory SQLite slots one-based on disk.
            result[name] = {key: value if key == 'capacity' else
                            dict(value, ID=key, index=value['index'] - 1)
                            for key, value in bag.items()}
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

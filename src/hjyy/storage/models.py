from dataclasses import dataclass
from sqlite3 import Row

from generated.common_pb2 import PropItem
from hjyy.protocol.prop_codec import decode


APPEARANCE = ('hair', 'face', 'cloth', 'face_info', 'init_cloth_color', 'face_info_version',
              'body_info')


def appearance_fields(creation, *, strict=False):
    """Handle both M0 storage shapes without any write on read."""
    supplied = creation.get('appearance', {})
    if not isinstance(supplied, dict):
        raise ValueError('Expected appearance dictionary')
    preview = dict(supplied)
    for key in APPEARANCE:
        if key in creation:
            if strict and key in preview and preview[key] != creation[key]:
                raise ValueError('Conflicting appearance fields')
            preview[key] = creation[key]
    version = preview.get('face_info_version', 0)
    if type(version) is not int or version < 0:
        if strict:
            raise ValueError('Invalid face version')
        version = 0
        preview.pop('face_info_version', None)
    return preview, version


@dataclass(slots=True)
class Character:
    id: bytes
    nickname: str
    level: int
    school: int
    body_type: int
    appearance: dict
    spaceno: int
    position: tuple[float, float, float]
    yaw: float
    created_at: int
    remove_ts: int = 0
    face_info_version: int = 0

    @classmethod
    def from_row(cls, row: Row):
        creation = decode(PropItem.FromString(row['creation_data']))
        appearance, version = appearance_fields(creation)
        return cls(row['id'], row['nickname'], row['level'], row['school'], row['body_type'],
                   appearance, row['spaceno'],
                   (row['pos_x'], row['pos_y'], row['pos_z']), row['yaw'],
                   row['created_at'], row['remove_ts'], version)

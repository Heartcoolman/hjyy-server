import time
import unicodedata

from hjyy.protocol.area_props import assignments
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import encode
from hjyy.services.preview import MODELS, body_type
from hjyy.storage.models import APPEARANCE, Character, appearance_fields

FIELDS = (*APPEARANCE, 'school', 'nickname', 'body_type', 'appearance', 'is_random', 'remix_login')


def normalize_nickname(nickname):
    if isinstance(nickname, bytes):
        nickname = nickname.decode('utf8')
    if not isinstance(nickname, str):
        raise ValueError('Missing nickname')
    nickname = unicodedata.normalize('NFC', nickname.strip())
    if not (1 <= len(nickname) <= 32 and nickname.isprintable()):
        raise ValueError('Invalid nickname')
    return nickname


def build_character(data, config, *, models=MODELS):
    if not isinstance(data, dict):
        raise ValueError('Expected character dictionary')
    fields = {k: data[k] for k in FIELDS if k in data}
    nickname = normalize_nickname(fields.get('nickname'))
    school = fields.get('school')
    body = body_type(school, fields, models)
    # TW create_char.py:update_label (384) hides _start_btn_panel for
    # SCHOOL_GUANSHAN. _seek_nodes (97) shows text_msg[164053] in its place.
    if school == 10:
        raise ValueError('关山仅可在游戏内转职获取，不能直接创建角色')
    fields.update(nickname=nickname, body_type=body)
    preview, version = appearance_fields(fields, strict=True)
    fields['appearance'] = preview
    creation = encode(fields).SerializeToString()
    if len(creation) > 256 * 1024:
        raise ValueError('Appearance too large')
    # Reject unrepresentable data before committing a character that cannot log in.
    assignments({'appearance': preview})
    return Character(new_id(), nickname, 1, school, body, preview, config.spaceno,
                     config.spawn, config.yaw, int(time.time()), face_info_version=version), creation


def listing(char, codec, online):
    return dict(id=codec.text(char.id), nickname=char.nickname, level=char.level,
                school=char.school, body_type=char.body_type, appearance=char.appearance,
                face_info_version=char.face_info_version,
                spaceno=char.spaceno, create_time=char.created_at, remove_ts=char.remove_ts,
                online=int(char.id in online))

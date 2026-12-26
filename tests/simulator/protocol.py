"""Independent client-side wire vectors. Do not import the server codecs here."""

import struct

from generated import common_pb2 as pb

# Fixed values from ENGINE_LOGIN_ENTITY_SPEC §3.3, not the server's registry.
INDEX = {
    'check_version': 1980210437,
    'sdk_login': 459960528,
    'create_player': 527142220,
    'player_login': 144050359,
    'account_heart_bit': 450422438,
    'become_player': 1487976255,
    'rpc_hotfix': 1705565598,
    'show_player': 1758354496,
    'get_chat_face_and_nickname': 813223073,
    'get_chat_face_and_nickname_back': 161746881,
    'face_info_fetch_avatar_data': 1905058073,
    'face_info_fetch_avatar_data_back': 857431173,
    'insert_chat_face_info': 477715379,
    'insert_chat_face_info_back': 803993216,
    'remove_chat_face_info': 1567230638,
    'remove_chat_face_info_back': 100343960,
    'remove_chat_nickname': 849799696,
    'remove_chat_nickname_back': 580596341,
    'space_sync_not_download': 1180634846,
    'space_force_enter_space': 1225541939,
    'loading_completed': 597970101,  # One dictionary in the local Android trace.
    'login_fail': 656485498,
    'heart_bit_callback': 1829008305,
    'on_teleport_in': 90257437,
    'on_teleport_out': 401927200,
    'on_transform_updated': 1448340713,
    'client_sync': 1164740750,
    'avatar_heart_bit': 47591700,
    'rpc_stop_run': 997139670,  # Observed on the local Android companion lab.
    'rpc_jump_state_change': 355002958,
    'jump_change_land_state': 1263982498,
    'rpc_server_jump_cost_by_roll': 796547199,
    'chat_send_message': 667793642,
    'chat_get_personal_chat_history': 1578745667,
    'chat_dec_personal_unread_num': 478137487,
    'chat_rpc_receive_chat_message': 949056428,
    'chat_do_event': 1987458019,
    'time_sync': 960865105,
}

# Fixed TW 63.1.1.79 catalog indices for unsolicited owner notices.
REWARD_RECIEVE = 65319839
STUFF_GOT_NEW = 256547594
NOTICE_METHODS = {
    REWARD_RECIEVE: b'rpc_reward_recieve',
    STUFF_GOT_NEW: b'rpc_stuff_got_new',
    13524501: b'area_tip_enter_area',
    1541137174: b'area_tip_leave_area',
    830416361: b'safe_area_rpc_enter_safe_area',
    1671590337: b'safe_area_rpc_leave_safe_area',
    1217022600: b'safe_area_rpc_enter_safe_area_peripheral',
    1091091203: b'safe_area_rpc_leave_safe_area_peripheral',
}


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def frame(index, payload):
    return struct.pack('<IH', 2 + len(payload), index) + payload


def game_frame(index, message):
    return frame(0x8000, frame(index, message.SerializeToString()))


def _scalar(value):
    if isinstance(value, str):
        return pb.PropValue(svalue=value.encode())
    if isinstance(value, bytes):
        return pb.PropValue(svalue=value)
    if isinstance(value, int):
        return pb.PropValue(ivalue=int(value))
    if isinstance(value, float):
        return pb.PropValue(dvalue=value)
    if value is None:
        return pb.PropValue()
    raise TypeError(type(value))


def prop(value):
    if isinstance(value, dict):
        result = pb.PropItem(oper=45, dict=pb.PropDict())
        for key, entry in value.items():
            child = prop(entry)
            child.name.CopyFrom(_scalar(key))
            result.dict.item.append(child)
        return result
    if isinstance(value, (list, tuple)):
        return pb.PropItem(oper=44, dict=pb.PropDict(item=[prop(v) for v in value]))
    return pb.PropItem(value=_scalar(value))


def _read_scalar(value):
    fields = value.ListFields()
    require(len(fields) <= 1, 'ambiguous scalar')
    return fields[0][1] if fields else None


def read_prop(item):
    if item.oper == 44:
        return [read_prop(child) for child in item.dict.item]
    if item.oper == 45:
        data = {}
        for child in item.dict.item:
            key = _read_scalar(child.name)
            if isinstance(key, bytes):
                # Some RPC maps (mentor posters, team statistics) use raw
                # ObjectIds as keys, as in the area snapshot decoder below.
                try:
                    key = key.decode()
                except UnicodeDecodeError:
                    pass
            require(key is not None and key not in data, 'missing/duplicate dictionary key')
            data[key] = read_prop(child)
        return data
    return _read_scalar(item.value)


def read_area_fields(items):
    """Decode entity snapshots independently of the RPC dictionary decoder."""
    def value(item, root):
        tags = (6, 7, 8, 9, 10) if root else (34, 35, 36, 37, 38)
        require(item.oper in tags, f'unexpected snapshot tag {item.oper}')
        if item.oper in tags[:3]:
            require(not item.HasField('dict'), 'unexpected child fields')
            result = _read_scalar(item.value)
            require(type(result) is (int, float, bytes)[tags.index(item.oper)], 'bad field type')
            return result
        require(item.HasField('dict') and not item.HasField('value'), 'bad field container')
        if item.oper == tags[3]:
            return [value(v, False) for v in item.dict.item]
        return mapping(item.dict.item, False)

    def mapping(entries, root):
        result = {}
        for item in entries:
            key = _read_scalar(item.name)
            if isinstance(key, bytes):
                try:
                    key = key.decode()
                except UnicodeDecodeError:
                    pass
            require(key is not None and key not in result, 'missing or duplicate snapshot key')
            result[key] = value(item, root)
        return result

    return mapping(items, True)


def rpc_frame(entity, method, *args):
    index = INDEX[method] if isinstance(method, str) else method
    call = pb.AreaMessage(
        type=pb.AreaMessage.MT_CLIENT_GAME, id=entity.id, guid=entity.guid,
        method=pb.Md5OrIndex(index=index),
    )
    if args:
        call.param.CopyFrom(prop(args))
    return game_frame(9, call)


def apply_area_updates(properties, items):
    """Apply path-based client operations independently, returning affected roots."""
    from copy import deepcopy

    def key(part):
        raw = _read_scalar(part)
        require(type(raw) in (bytes, int), 'unsupported property key')
        if type(raw) is bytes:
            try:
                return raw.decode()
            except UnicodeDecodeError:
                pass
        return raw

    draft = deepcopy(properties)
    roots = set()
    for item in items:
        path = [key(part) for part in item.path]
        name = key(item.name)
        roots.add(path[0] if path else name)
        target = draft
        for part in path:
            require(part in target and type(target[part]) is dict, f'missing property parent {path!r}')
            target = target[part]
        if item.oper == 4:
            require(name in target and not item.HasField('value') and not item.HasField('dict'),
                    'bad deletion')
            del target[name]
        else:
            target.update(read_area_fields([item]))
    properties.update(draft)
    return {name: draft[name] for name in roots}

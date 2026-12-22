"""Use descriptors to obtain method numbers and check the M0 wire contract."""

from google.protobuf.message import DecodeError, Message
from generated import client_gate_pb2 as gate, common_pb2 as pb, gate_game_pb2 as game


def _indices(module, name: str) -> dict[str, int]:
    service = module.DESCRIPTOR.services_by_name[name]
    return {method.name: method.index for method in service.methods}


GATE_SERVICE = _indices(gate, 'IGateService')
GATE_CLIENT = _indices(gate, 'IGateClient')
GAME_SERVICE = _indices(game, 'IGameService')


def verify_schema() -> None:
    """Fail before binding a listener if a required method or type changes."""
    for module, service, count, entries in (
        (gate, 'IGateService', 8, (
            (0, 'seed_request', pb.Void), (1, 'session_key', gate.EncryptString),
            (2, 'connect_server', pb.ConnectServerRequest),
        )),
        (gate, 'IGateClient', 17, (
            (0, 'seed_reply', gate.SessionSeed), (1, 'session_key_ok', pb.Void),
            (2, 'connect_reply', pb.ConnectServerReply), (4, 'destroy_entity', pb.EntityInfo),
            (8, 'update_aoi_info', pb.AoiInfo), (9, 'update_aoi_guid', pb.AoiGuid),
            (10, 'update_aoi_props', pb.AoiProp),
            (11, 'entity_method', pb.AreaMessage), (12, 'area_create_entity', pb.AreaCreateEntityMsg),
        )),
        (game, 'IGameService', 37, (
            (7, 'update_pos_info', pb.ForwardPosInfo), (9, 'entity_method', pb.AreaMessage),
        )),
    ):
        methods = module.DESCRIPTOR.services_by_name[service].methods
        if len(methods) != count:
            raise ValueError(f'unexpected method count for {service}')
        for index, name, message in entries:
            method = methods[index]
            if method.name != name or method.input_type != message.DESCRIPTOR:
                raise ValueError(f'unexpected descriptor for {service}[{index}] {name}')
    for message, expected in (
        (gate.SessionKey, {'random_padding_header', 'session_key', 'seed', 'random_padding_tail'}),
        (gate.EncryptString, {'encryptstr'}), (gate.SessionSeed, {'seed'}),
        (pb.ConnectServerRequest, {'type'}), (pb.ConnectServerReply, {'type'}),
        (pb.AreaMessage, {'method'}), (pb.AreaCreateEntityMsg, {'name', 'id', 'guid'}),
        (pb.ForwardPosInfo, {'entityid'}),
    ):
        required = {f.name for f in message.DESCRIPTOR.fields if f.is_required}
        if required != expected:
            raise ValueError(f'unexpected required fields in {message.DESCRIPTOR.name}')


def parse[T: Message](message_type: type[T], payload: bytes) -> T:
    """Proto2 partial messages are parseable, but missing required fields are invalid."""
    try:
        msg = message_type.FromString(payload)
    except DecodeError as exc:
        raise ValueError(f'malformed {message_type.DESCRIPTOR.name}') from exc
    if not msg.IsInitialized():
        raise ValueError(f'missing required fields in {message_type.DESCRIPTOR.name}')
    return msg

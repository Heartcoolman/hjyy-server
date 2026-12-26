from dataclasses import dataclass

from generated import common_pb2 as pb
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.protocol.prop_codec import encode, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index


@dataclass(frozen=True, slots=True)
class Entity:
    kind: str
    wire_id: bytes
    guid: int

    def create(self, props=None, *, local=False):
        kind = pb.AreaCreateEntityMsg.CT_ENTITY if local else pb.AreaCreateEntityMsg.CT_GLOBAL
        if local and (props is None or props.guid != self.guid):
            raise ValueError('Local entity and snapshot disagree')
        msg = pb.AreaCreateEntityMsg(name=self.kind.encode(), id=self.wire_id, guid=self.guid,
                                     type=kind, param=encode({}))
        if props is not None:
            msg.props.CopyFrom(props)
        return GATE_CLIENT['area_create_entity'], msg.SerializeToString()

    def destroy(self):
        return GATE_CLIENT['destroy_entity'], pb.EntityInfo(id=self.wire_id).SerializeToString()

    def rpc(self, name, *args):
        msg = pb.AreaMessage(id=self.wire_id, guid=self.guid, type=pb.AreaMessage.MT_GAME_CLIENT,
                             method=pb.Md5OrIndex(index=calculate_rpc_index(name), md5=name.encode()),
                             param=encode_args(args))
        return GATE_CLIENT['entity_method'], msg.SerializeToString()

    def matches(self, msg):
        if not (msg.id or msg.guid):
            return False
        return (not msg.id or msg.id == self.wire_id) and (not msg.guid or msg.guid == self.guid)

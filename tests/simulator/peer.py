"""Independent consumer of the lab's nearby-player stream. No server imports."""
from generated import common_pb2 as pb
from .protocol import read_area_fields, require

NOTICES = {8: pb.AoiInfo, 9: pb.AoiGuid, 10: pb.AoiProp, 12: pb.AreaCreateEntityMsg}
PUBLIC = {'base': {'nickname', 'level', 'school', 'body_type'},
          'equip_views': {'hide_weapon'}}


def worn_views(views):
    require(type(views) is dict, 'expected style map')
    slots = set()
    for style, view in views.items():
        require(type(style) is int and style > 0 and type(view) is dict
                and view.keys() == {'index', 'dyeing_color'}, 'unexpected public style')
        slot, rgb = view['index'], view['dyeing_color']
        require(type(slot) is int and slot > 0 and slot not in slots, 'invalid equipment slot')
        slots.add(slot)
        require(type(rgb) is list and len(rgb) in (0, 3)
                and all(type(v) is int and 0 <= v <= 255 for v in rgb), 'invalid dye')


def public_fields(items, *, initial):
    """Fail closed on unexpected paths. Return names only, never log the values."""
    fields = set()
    for item in items:
        path = [key.svalue.decode('ascii') for key in item.path]
        key, value = next(iter(read_area_fields([item]).items()))
        if path:
            require(not initial and len(path) == 1, 'unexpected peer field path')
            root, leaves = path[0], {key: value}
        else:
            root, leaves = key, value
        if root == 'attr':
            require(initial and not path and leaves == {'HP': 1, 'HP_MAX': 1},
                    'actual health on a public connection')
            require('alive' not in fields, 'duplicate alive marker')
            fields.add('alive')
            continue
        require(root in PUBLIC and type(leaves) is dict, 'unexpected peer property')
        permitted = PUBLIC[root]
        if root == 'equip_views' and 'dress_views' in leaves:
            worn_views(leaves['dress_views'])
            permitted = permitted | {'dress_views'}
        require(leaves.keys() <= permitted, 'unexpected peer child')
        for child in leaves:
            full = root + '.' + child
            require(full not in fields, 'duplicate peer property')
            fields.add(full)
    if initial:
        require(fields - {'equip_views.dress_views'} ==
                {'alive'} | {a + '.' + b for a in PUBLIC for b in PUBLIC[a]},
                'incomplete peer properties')
    return sorted(fields)


class PeerView:
    def __init__(self, owner):
        self.owner = owner
        self.announced = set()
        self.present = {}

    def consume(self, method, packet):
        if method == 9:
            require(packet.guid == self.owner, 'wrong viewer')
            for guid in (*packet.leave, *packet.remove):
                require(guid in self.present, 'unmatched removal')
                del self.present[guid]
            for guid in (*packet.init, *packet.enter):
                require(guid not in (0, self.owner) and guid not in self.announced
                        and guid not in self.present, 'duplicate nearby entry')
                self.announced.add(guid)
            return dict(event='visibility', entering=sorted(self.announced),
                        leaving=list(packet.leave), removed=list(packet.remove))
        if method == 12:
            guid = packet.guid
            require(guid in self.announced and guid == packet.props.guid == packet.props.pos.guid,
                    'unexpected entity')
            require(packet.props.pos.eid == packet.id and packet.name in (b'Avatar', b'Npc', b'Monster'),
                    'wrong entity type or id')
            fields = public_fields(packet.props.props, initial=True) if packet.name == b'Avatar' else []
            self.announced.remove(guid)
            self.present[guid] = packet.name, packet.id
            return dict(event='create', kind=packet.name.decode(), guid=guid, fields=fields)
        if method == 8:
            for pos in packet.pos:
                require(pos.guid in self.present and self.present[pos.guid][1] == pos.eid,
                        'position for an absent peer')
            return dict(event='position', targets=[pos.guid for pos in packet.pos],
                        speed=[round(pos.speed, 3) if pos.HasField('speed') else None
                               for pos in packet.pos])
        require(method == 10, 'unexpected packet')
        if packet.guid == self.owner:
            return dict(event='self_update')
        require(packet.guid in self.present and self.present[packet.guid][0] == b'Avatar',
                'update for an absent peer')
        return dict(event='peer_update', guid=packet.guid,
                    fields=public_fields(packet.props, initial=False))

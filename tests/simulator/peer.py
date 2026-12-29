"""Independent consumer of the lab's nearby-player stream. No server imports."""
import math
from generated import common_pb2 as pb
from .protocol import read_area_fields, require

NOTICES = {8: pb.AoiInfo, 9: pb.AoiGuid, 10: pb.AoiProp, 12: pb.AreaCreateEntityMsg}
PUBLIC = {'base': {'nickname', 'level', 'school', 'body_type'},
          'equip_views': {'hide_weapon'}}
SPEEDS = {'SPD_FAST', 'SPD_SLOW', 'SPD_RIDE_FAST'}
VITALS = {'HP', 'HP_MAX', 'QINGGONG_VALUE'} | SPEEDS
TEAM = {'team_id', 'leader_id', 'capacity', 'cs_team_tag', 'cs_team_members'}
TITLE = {'equip_title', 'auto', 'speed'}
EFFECTS = {'equip_no', 'fly_no', 'effects'}
FALL = {'is_disabled': int, 'is_during_recover': int, 'remain_progress': float,
        'fall_recover_ts': int, 'help_target': bytes, 'helper_num': int,
        'help_speedup': float, 'recover_mates': dict}
MOBILITY = {'jump': {'InWater', 'InDeepWater'},
            'mount': {'is_riding', 'used_mount', 'is_flying', 'riding_mode'},
            'mounts_data': {'has_mounts', 'dress_mount', 'dress_mounts'}}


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


def catalog_views(equip):
    slots, positions = equip.get('dress_views'), equip['dress_pos']
    require(type(slots) is dict and type(positions) is dict, 'missing clothing maps')
    ids = set()
    for slot, number in slots.items():
        require(type(slot) is str and slot.isdecimal() and type(number) is int and number > 0,
                'invalid public clothing slot')
        key = str(number)
        item = dict(equip.get(key, {}))
        if 'dyeing_param' in item:
            rgb, params = item.pop('dyeing_color', None), item.pop('dyeing_param')
            require(type(rgb) is list and len(rgb) == 3
                    and all(type(v) is int and 0 <= v <= 255 for v in rgb), 'invalid color')
            require(type(params) is list, 'invalid dye list')
            n = next((i for i, v in enumerate(params) if type(v) is not bytes), len(params))
            require(0 < n < 12 and all(params[:n]) and len(params) - n in (12, 24, 36)
                    and all(type(v) is float and math.isfinite(v) for v in params[n:]),
                    'invalid dye transform')
        require(key not in ids and item == {'ID': key.encode(), 'No': number},
                'missing or repeated public clothing instance')
        ids.add(key)
    require(positions.keys() <= ids and all(v in (0, 1) for v in positions.values()),
            'position disclosed for unworn clothing')
    require(equip.keys() == ids | {'hide_weapon', 'dress_views', 'dress_pos'},
            'unexpected wardrobe field')
    return {'hide_weapon', 'dress_views', 'dress_pos'}


def apply_outfit(equip, item):
    require([p.svalue for p in item.path] == [b'equip_views'], 'wrong wardrobe path')
    key = item.name.svalue.decode('ascii')
    if item.oper == 4:
        require(key.isdecimal() and key in equip and not item.HasField('value')
                and not item.HasField('dict'), 'bad clothing removal')
        del equip[key]
    else:
        equip.update(read_area_fields([item]))
    return 'EquipView' if key.isdecimal() else key


def public_fields(items, *, initial, outfit=None, catalog=False):
    """Fail closed on unexpected paths. Return names only, never log the values."""
    fields = set()
    for item in items:
        path = [key.svalue.decode('ascii') for key in item.path]
        if not initial and path == ['equip_views'] and outfit is not None:
            fields.add('equip_views.' + apply_outfit(outfit, item))
            continue
        if catalog and path == ['replace_effect', 'effects']:
            require(not initial and item.name.svalue.isdigit(), 'bad public effect key')
            if item.oper == 4:
                require(not item.HasField('value') and not item.HasField('dict'), 'bad effect deletion')
            else:
                require(next(iter(read_area_fields([item]).values())) == 11, 'bad effect category')
            fields.add('replace_effect.effects')
            continue
        if catalog and len(path) == 2 and path[0] == 'mounts_data' and path[1] in ('has_mounts', 'dress_mounts'):
            require(not initial and item.name.HasField('ivalue'), 'bad public mount key')
            if item.oper == 4:
                require(not item.HasField('value') and not item.HasField('dict'), 'bad mount deletion')
            else:
                require(type(next(iter(read_area_fields([item]).values()))) is int, 'bad public mount entry')
            fields.add('.'.join(path))
            continue
        key, value = next(iter(read_area_fields([item]).items()))
        if path:
            require(not initial and len(path) == 1, 'unexpected peer field path')
            root, leaves = path[0], {key: value}
        else:
            root, leaves = key, value
        if catalog and root == 'team':
            require(type(leaves) is dict and leaves and leaves.keys() <= TEAM, 'private team information')
            if initial:
                require(not path and leaves.keys() == TEAM, 'missing team information')
            for field, entry in leaves.items():
                require(type(entry) is (bytes if field in ('team_id', 'leader_id') else int),
                        'invalid public team field')
                require('team.' + field not in fields, 'duplicate team field')
                fields.add('team.' + field)
            continue
        if catalog and root == 'replace_effect':
            require(type(leaves) is dict and leaves and leaves.keys() <= EFFECTS, 'private effect inventory')
            if initial:
                require(not path and leaves.keys() == EFFECTS, 'missing effect slots')
            for field, entry in leaves.items():
                if field == 'effects':
                    require(type(entry) is dict and all(type(k) is str and k.isdecimal() and v == 11
                                                        for k, v in entry.items()), 'bad effect map')
                else:
                    require(type(entry) is int, 'bad effect slot')
                require('replace_effect.' + field not in fields, 'duplicate effect slot')
                fields.add('replace_effect.' + field)
            continue
        if catalog and root == 'title':
            require(type(leaves) is dict and leaves and leaves.keys() <= TITLE,
                    'private title information')
            if initial:
                require(not path and leaves.keys() == TITLE, 'missing title information')
            for field in leaves:
                require('title.' + field not in fields, 'duplicate title field')
                fields.add('title.' + field)
            continue
        if catalog and root == 'fall':
            require(type(leaves) is dict and leaves and leaves.keys() <= FALL.keys(),
                    'private fall information')
            if initial:
                require(not path and leaves.keys() == FALL.keys(), 'missing fall fields')
            for field, entry in leaves.items():
                require(type(entry) is FALL[field], 'bad fall field')
                require('fall.' + field not in fields, 'duplicate fall field')
                fields.add('fall.' + field)
            continue
        if catalog and root in MOBILITY:
            require(type(leaves) is dict and leaves.keys() <= MOBILITY[root], 'private mobility field')
            if initial:
                require(not path and leaves.keys() == MOBILITY[root], 'missing mobility field')
            for field, entry in leaves.items():
                if root == 'mounts_data' and field in ('has_mounts', 'dress_mounts'):
                    require(type(entry) is dict and all(type(k) is type(v) is int
                                                        for k, v in entry.items()), 'bad mount map')
                else:
                    require(type(entry) is (bytes if field == 'used_mount' else int),
                            'bad public movement value')
                require(root + '.' + field not in fields, 'duplicate movement field')
                fields.add(root + '.' + field)
            continue
        if catalog and root == 'jingmai_data':
            require(initial and not path and leaves == {
                no: {'ID': no, 'No': no, 'points': {}, 'lines': {}} for no in range(1, 11)},
                'unexpected peer meridian data')
            require('jingmai_data' not in fields, 'duplicate meridian data')
            fields.add('jingmai_data')
            continue
        if catalog and root == 'attr':
            require(type(leaves) is dict and leaves and leaves.keys() <= VITALS
                    and all(type(value) is (float if field in SPEEDS else int) and 0 <= value < 2**31
                            for field, value in leaves.items()),
                    'unexpected peer attributes')
            if initial:
                require(not path and leaves.keys() == VITALS and leaves['HP'] <= leaves['HP_MAX']
                        and leaves['HP_MAX'] and leaves['QINGGONG_VALUE'], 'invalid peer vitals')
            for child in leaves:
                require('attr.' + child not in fields, 'duplicate peer vitality')
                fields.add('attr.' + child)
            continue
        if root == 'attr':
            require(initial and not path and leaves == {'HP': 1, 'HP_MAX': 1},
                    'actual health on a public connection')
            require('alive' not in fields, 'duplicate alive marker')
            fields.add('alive')
            continue
        require(root in PUBLIC and type(leaves) is dict, 'unexpected peer property')
        permitted = PUBLIC[root]
        if root == 'equip_views' and 'dress_pos' in leaves:
            if outfit is not None:
                outfit.update(leaves)
            leaves = permitted = catalog_views(leaves)
        elif root == 'equip_views' and 'dress_views' in leaves:
            worn_views(leaves['dress_views'])
            permitted = permitted | {'dress_views'}
        require(set(leaves) <= permitted, 'unexpected peer child')
        for child in leaves:
            full = root + '.' + child
            require(full not in fields, 'duplicate peer property')
            fields.add(full)
    if outfit is not None:
        catalog_views(outfit)
    if initial:
        health = {'attr.' + name for name in VITALS} if catalog else {'alive'}
        if catalog:
            health.update(root + '.' + field for root in MOBILITY for field in MOBILITY[root])
            if any(field.startswith('fall.') for field in fields):
                health.update('fall.' + field for field in FALL)
            if any(field.startswith('team.') for field in fields):
                health.update('team.' + field for field in TEAM)
            if any(field.startswith('title.') for field in fields):
                health.update('title.' + field for field in TITLE)
            if any(field.startswith('replace_effect.') for field in fields):
                health.update('replace_effect.' + field for field in EFFECTS)
        require(fields - {'equip_views.dress_views', 'equip_views.dress_pos', 'jingmai_data'} ==
                health | {a + '.' + b for a in PUBLIC for b in PUBLIC[a]},
                'incomplete peer properties')
    return sorted(fields)


class PeerView:
    def __init__(self, owner):
        self.owner = owner
        self.announced = set()
        self.present = {}
        self.outfits = {}

    def consume(self, method, packet):
        if method == 9:
            require(packet.guid == self.owner, 'wrong viewer')
            for guid in (*packet.leave, *packet.remove):
                require(guid in self.present, 'unmatched removal')
                del self.present[guid]
                self.outfits.pop(guid, None)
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
            fields = []
            if packet.name == b'Avatar':
                equip = read_area_fields(packet.props.props).get('equip_views', {})
                fields = public_fields(packet.props.props, initial=True, catalog='dress_pos' in equip)
                if 'dress_pos' in equip:
                    self.outfits[guid] = equip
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
                    fields=public_fields(packet.props, initial=False, outfit=self.outfits.get(packet.guid),
                                         catalog=packet.guid in self.outfits))

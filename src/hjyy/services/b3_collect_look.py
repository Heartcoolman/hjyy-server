"""63.1.1.79 B3 collections, face and wardrobe. server-only draft.

See M3_WAVE_B3_B4_SPEC.md for wire locations. The caller supplies a detached
character transaction. A refusal always discards the entire draft. Auxiliary
rules below are from the same read-only HD/bin_table archive, not new
supplements. SERVER_DRAFT_POLICY: cap opaque inputs, isolate shares per server,
require a server-confirmed item, location or entitlement before giving credit.
"""
from dataclasses import replace
from datetime import datetime
import math
import secrets
import sqlite3
import time
from uuid import uuid4

from generated.common_pb2 import PropItem
from hjyy.protocol.area_props import assignments
from hjyy.protocol.entity_id import new_id
from hjyy.sync.schema import View
from hjyy.protocol.prop_codec import decode, encode
from hjyy.sync.b3_collect_look import LOCAL
from hjyy.sync.live import FieldError
from . import character, consumables, day_play, dyeing, item_routing, p9_zongpai, trade
from .outfits import Outfits, view_safe
from .tables import TableError, positive

Refused = trade.Refused
INVALID = 3  # common/errcode.ERR_INVALID_PARA
RENAME = ('change_nickname', 'base_change_nickname')
BOOK = ('rpc_collection_book_try_view_item', 'rpc_collection_book_try_fetch_rewards')
FACE_ACCOUNT = ('account_reset_face_info', 'face_info_share', 'face_info_fetch_data')
CLUES = ('tianjige_ming_sheng_clue_give', 'tianjige_send_clue')
MING = 'tianjige_ming_sheng_'
ROLE = 'rpc_renwuzhi_'


# player_face_data HD/bin_table/index25#16, all IDs by body_type.
HEADS = (
    (7, 8, 9, 25, 26, 27, 49, 50, 51, 89, 90, 91, 92, 101, 102, 103, 104, 121, 122, 123, 124, 137,
    138, 139, 143, 144, 145, 146, 151, 152, 153, 154, 158, 159, 160, 163, 164, 165, 169, 170, 171,
    172, 187, 188, 189, 190, 199, 200, 201),
    (1, 2, 3, 13, 14, 15, 37, 38, 39, 55, 56, 57, 79, 80, 81, 85, 86, 87, 88, 93, 94, 95, 96, 109,
    110, 111, 112, 117, 118, 119, 120, 129, 130, 131, 132, 147, 148, 149, 150, 155, 156, 157, 183,
    184, 185, 186, 202, 203, 204),
    (31, 32, 33, 61, 62, 63, 73, 74, 75, 105, 106, 107, 108, 125, 126, 127, 128, 133, 134, 135,
    136, 191, 192, 193, 194, 205, 206, 207),
    (19, 20, 21, 43, 44, 45, 97, 98, 99, 100, 113, 114, 115, 116, 173, 174, 175, 179, 180, 181,
    182, 195, 196, 197, 198, 208, 209, 210),
)
# player_hair_data HD/bin_table/index137#20, all IDs by body_type.
HAIR = (
    (7, 8, 9, 10, 11, 25, 26, 27, 28, 29, 49, 50, 51, 52, 53, 85, 86, 87, 88, 89, 91, 92, 93, 94,
    95, 103, 104, 105, 106, 107, 118, 119, 120, 121, 122),
    (1, 2, 3, 4, 5, 13, 14, 15, 16, 17, 37, 38, 39, 40, 41, 55, 56, 57, 58, 59, 79, 80, 81, 82, 83,
    97, 98, 99, 100, 101, 113, 114, 115, 116, 117),
    (31, 32, 33, 34, 61, 62, 63, 64, 73, 74, 75, 76, 123, 124, 125, 126),
    (19, 20, 21, 22, 43, 44, 45, 46, 109, 110, 111, 112, 127, 128, 129, 130),
)
# hair_color HD/bin_table/index49#18, all 111 item_id_num_* price vectors.
_DYES_7 = (877, 958, 971, 975, 984, 994, 1012, 1017, 1082, 1084, 1089, 1103, 1113, 1123, 1127, 1135, 1140,
    1146, 1151, 1161, 1211, 1242, 1246, 1248, 1255, 1261, 1273, 1328, 1332, 1340, 1349, 1351, 1380,
    1419, 1432, 1491, 1495, 1520, 1522, 1524, 1526, 1550, 1554, 1564, 1573, 1584, 1594, 1615)
_DYES_10 = (710, 714, 837, 888, 935, 956, 1558, 1575, 1608, 1620, 1627, 1637, 1641, 1646, 1650, 1654, 1656,
    1658, 1662, 1681, 1683, 1689, 1692, 1697, 1702, 1706, 1712, 1716, 1730, 1732, 1734, 1738, 1761,
    1765, 1769, 1835, 1841, 1843, 1847, 1849, 1851, 1853, 1900, 1908, 1913, 1915, 1922, 1944, 1946,
    1949, 1959, 1961, 1974, 1976, 1978, 1986, 1988, 1993, 1999, 2007, 2009, 2013, 2111)
_DYE_COSTS = {
    1: ((397818, 10),),
    2: ((397819, 10),),
    3: ((397816, 10),),
    4: ((397817, 10),),
    5: ((397815, 10),),
    6: ((397827, 10),),
    7: ((3169951, 10),),
    8: ((397818, 5), (398024, 5)),
    9: ((397819, 5), (398025, 5)),
    10: ((3169951, 5), (398028, 5)),
}
# cloth_jxhf HD/bin_table/index140#62. cloth_handle:62-112.
_WARDROBE = {
    1: ((519, 520, 3064, 3103, 3159, 508), 38, None, 5, 51037),
    2: ((489, 490, 3094, 3106, 3202, 502), 10, None, 12, 51037),
    3: ((803, 804, 3087, 3139, 3190), 32, None, 4, 51037),
    4: ((801, 802, 3212, 3198), 43, None, None, 51037),
    5: ((714, 715, 3162, 3036, 522), 16, None, None, 51037),
    6: ((612, 613, 3050, 3056), 34, None, 9, 51037),
    7: ((625, 626, 3121, 3093, 3092), 3, 2, 6, 51037),
    8: ((635, 636, 3105), 30, None, 11, 51037),
    9: ((175, 176, 3136, 3068, 3203), 22, None, None, 51037),
    10: ((795, 796, 3109, 3189, 3099, 521), 7, 7, None, 51037),
}
# collection_book_conf HD/bin_table/index66#38. collection_book_consts:20-41.
_BOOKS = {
    1: (583, ((6, 84761), (12, 84762), (18, 84763))),
    2: (642, ((25, 112090),)),
    3: (738, ()),
    4: (795, ((9, 218242), (18, 218243))),
    5: (917, ()),
    6: (10004, ((9, 218242), (18, 218243))),
}


def require(ok, code=INVALID):
    if not ok:
        raise Refused(code)


def text(value, limit):
    if type(value) is bytes:
        value = value.decode('utf8')
    require(type(value) is str and 0 < len(value) <= limit and value.isprintable())
    return value


def flag(value):
    require(type(value) in (bool, int) and value in (0, 1))
    return int(value)


def row(tw, table, no):
    require(positive(no) and no in tw.rows[table])
    return tw.rows[table][no]


def consume(state, tw, no, amount):
    require(positive(no) and positive(amount))
    require(item_routing.consume_material(state, tw, no, amount), trade.ERR_NO_STUFF)


def grant(state, tw, reward):
    pack = consumables.roll_reward(tw, row(tw, 'rewards', reward), 1, level=state['base']['level'])
    require(pack and not pack.get('exp'))
    for token, amount in pack.get('tokens', ()):
        if token == 22:  # wealth_token_definition[22] 天机点数
            require(tw.get('wealth_token_definition', token)['token_id'] == token)
            root = state.setdefault('tianjimilu', {})
            root['point'] = root.get('point', 0) + amount
        else:
            require(token in trade.MONEY_ATTR)
            trade.credit(state, token, amount)
    for no, count in pack.get('stuffs', ()):
        number, bind = day_play.split_bound(no, tw)
        item_routing.grant_stacks(state, tw, [(number, count)], bind=bind)


def rename(state, tw, raw, now):
    # change_name.py:56,80-95,149-181. SensitiveSDKManager is never invoked.
    name = character.normalize_nickname(raw)
    require(len(name) <= 6, 124005)
    require(all(v['name'] != name for v in tw.rows['name_block'].values()), 102007)
    require(all('\u3400' <= char <= '\u9fff' for char in name), 102009)
    cfg = tw.get('nickname_change_config', 1)
    base = state['base']
    require(name != base['nickname'] and now >= base.get('next_change_name_ts', 0))
    consume(state, tw, cfg['card_id'], 1)
    base.update(nickname=name, next_change_name_ts=now + cfg['cd_day'] * 86400)
    return {'nickname': name}


def commit_name(db, entity, name):
    # Both the selection list and the serialized creation record are changed
    # inside Database.commit_properties, never before the debit or after COMMIT.
    active = db.execute('SELECT creation_data FROM avatars WHERE id=? AND remove_ts=0',
                        (entity,)).fetchone()
    require(active)
    data = decode(PropItem.FromString(active[0]))
    data['nickname'] = name
    try:
        db.execute('UPDATE avatars SET nickname=?,creation_data=? WHERE id=?',
                   (name, encode(data).SerializeToString(), entity))
    except sqlite3.IntegrityError:
        raise Refused(102007) from None


# common/util/face_util.py:292-356 and cloth_face_makeup_page.py:298-319.
# Preserve the bone vectors and body of an existing character. This endpoint
# sells make-up, not a body change or an AI texture download.
def face_parts(raw):
    require(type(raw) is bytes and 2 <= len(raw) <= 256 * 1024 and raw[0] == 255
            and raw[1] in (2, 3), 136033)
    parts = raw[2:].split(b'\0')
    require(len(parts) in (7, 9) and len(parts[0]) % 3 == 0 and len(parts[6]) == 3
            and all(p.isdigit() and len(p) <= 9 for p in parts[2:6])
            and int(parts[2]) and int(parts[3]) and int(parts[4]) in range(4), 136028)
    if len(parts) == 9:
        require(not parts[7] and math.isfinite(float(parts[8])), 136028)
    makeup = parts[1]
    # SERVER_DRAFT_POLICY: bound the packed per-category stream independently
    # of the binary shape. Avoid repeated slicing of one unbounded packet.
    require(len(makeup) <= 4096, 136028)
    entries = {}
    while makeup:
        cut = makeup.rfind(b',', 0, -5)
        pair = makeup[cut + 1:-5].split(b':')
        require(len(pair) == 2 and all(len(v) <= 9 and (v.isdigit() or v == b'-1')
                                       for v in pair), 136028)
        kind, no = map(int, pair)
        require(kind >= 0 and kind not in entries, 136028)
        if no > 0:
            entries[kind] = no
        makeup = makeup[:cut] if cut >= 0 else b''
    return parts, set(entries.values())


def face_preview(data, body):
    require(type(data) is dict and type(data.get('face_info_version')) is int
            and data['face_info_version'] == 2, 136033)
    raw = data.get('face_info')
    parts, _ = face_parts(raw)
    head, hair = int(parts[2]), int(parts[3])
    require(int(parts[4]) == body and head in HEADS[body] and hair in HAIR[body], 136032)
    require(all(type(data.get(k, v)) is int and data.get(k, v) == v
                for k, v in (('hair', hair), ('face', head))), 136032)
    preview = dict(face_info=raw, face_info_version=2, face=head, hair=hair)
    assignments({'appearance': preview})
    return preview


# face_part:237-250. HD/bin_table/index150#72 hotface_coefficient[1].
FREE_PLANS, MAX_PLANS, PLAN_COST = 2, 4, (0, 50)


def _makeup_ids(tw, face):
    parts, nos = face_parts(face)
    key = ('nv', 'nan', 'luo', 'zheng')[int(parts[4])] + ('3_id' if face[1] == 3 else '_id')
    # Some version-specific mesh tables use IDs that differ from unlock IDs.
    # Never use an unmatched mesh number as a purchase key.
    by_no = {r[key]: i for i, r in tw.rows['makeup_unlock_data'].items() if key in r}
    # face_util.get_makeup_data2:25-32. Unpriced built-in defaults common to
    # the four *_makeup_data2 tables have no unlock_id.
    nos -= {214, 1000, 1001, 1002} if face[1] == 2 else {214}
    require(nos <= by_no.keys(), 136028)
    return {by_no[n] for n in nos}


def makeup(state, tw, name, args):
    appearance = state.setdefault('appearance', {})
    slots = FREE_PLANS + appearance.get('expand_plan', 0)
    if name == 'rpc_makeup_buy_plan':
        require(type(args[0]) is int and args[0] == 1 and slots < MAX_PLANS)
        trade.debit(state, *PLAN_COST)
        appearance['expand_plan'] = slots + 1 - FREE_PLANS
        return {'expand_plan': appearance['expand_plan']}
    base = state['base']
    prior = base.get('face_info')
    owned = appearance.setdefault('makeup', {})
    if name == 'rpc_makeup_auto_unlock':
        # cloth_face_makeup_page:328-336. Only the face already on the server
        # may restore a missing unlock. Never unlock client-supplied IDs here.
        for ident in _makeup_ids(tw, prior) if prior else ():
            owned.setdefault(ident, {})
        return {'unlock_ids': sorted(owned)}
    data, slot = args
    require(type(slot) is int and 1 <= slot <= slots)
    preview = face_preview(data, base['body_type'])
    if prior:
        old = face_parts(prior)[0]
        new = face_parts(preview['face_info'])[0]
        require(old[0] == new[0] and old[2:6] == new[2:6], 120586)
        for ident in _makeup_ids(tw, prior):
            owned.setdefault(ident, {})
    added = sorted(_makeup_ids(tw, preview['face_info']) - owned.keys())
    for ident in added:
        cfg = tw.get('makeup_unlock_data', ident)
        require(not cfg.get('qudao_limited'))
        if cfg.get('if_stuff_unlock'):
            stuff = cfg['stuff_id']
            require(tw.get('stuff_unlock_makeups', stuff)['makeup_id'] == ident
                    and tw.get('makeup_unlock_items', stuff)['id'] == ident)
            consume(state, tw, stuff, cfg['stuff_number'])
        elif cfg.get('price'):
            require(cfg['currency_type'] in trade.MONEY_ATTR)
            trade.debit(state, cfg['currency_type'], cfg['price'])
        else:
            require(cfg.get('payment_type') == 1)
        owned[ident] = {}
    appearance.setdefault('makeup_plan', {})[slot] = preview.copy()
    appearance.update(cur_plan=slot, cur_version=preview['face_info_version'])
    p9_zongpai.apply_appearance(state, preview)
    return {'preview': preview, 'unlock_ids': added, 'plan_id': slot}


def reset_face_draft(db, account, host, preview):
    packed = encode(preview).SerializeToString()
    require(len(packed) <= 256 * 1024, 136028)
    # Do not overwrite a nickname set while the face editor was open.
    with db:
        db.execute("""INSERT INTO face_drafts(account_id,server_id,nickname,face_data)
                      VALUES (?,?,'',?) ON CONFLICT(account_id,server_id) DO UPDATE
                      SET face_data=excluded.face_data""", (account, host, packed))


def share(db, host, account, raw):
    parts, _ = face_parts(raw)
    face_preview({'face_info': raw, 'face_info_version': 2}, int(parts[4]))
    with db:
        existing = db.execute('SELECT share_id FROM b3_face_shares WHERE server_id=? '
                              'AND account_id=? AND face_data=?', (host, account, raw)).fetchone()
        if existing:
            return existing[0]
        code = uuid4().hex
        db.execute('INSERT INTO b3_face_shares VALUES (?,?,?,?)', (host, code, account, raw))
        return code


def fetch(db, host, code):
    # face2/face_page:660 and cloth_face_page:500 default key to No_1.
    code = text(code, 32)
    result = db.execute('SELECT face_data FROM b3_face_shares WHERE server_id=? AND share_id=?',
                        (host, code)).fetchone()
    return {'No_1': result[0]} if result else {}


def public_view(equip, no):
    """equip_service:1341,1357,2375. Never expose dyeing_plans or other offsets."""
    values = {}
    plan = equip.get('hair_dyeing', {}).get(no, {}).get('used_dyeing_plan')
    if plan:
        values['hair_cur_plan'] = plan
    offset = equip.get('attach_offset', {}).get(no)
    if offset:
        values['attach_offset'] = list(offset)
    return values


def _upgrade(state, tw, source, target=None):
    equip = state['equip_views']
    owned = equip['has_views']
    require(owned.get(source) == -1)
    view = row(tw, 'equip_views', source)
    if source in tw.rows['cloth_upgrade']:
        upgrade = tw.get('cloth_upgrade', source)
        index = equip.setdefault('level_views', {}).get(source, 0)
        require(index < upgrade['times'] and target is None)
        target = upgrade['cloth_id'][index]
        require(tw.get('equip_views', target)['update_id'] == source)
        prices = upgrade['props'][index]
        equip['level_views'][source] = index + 1
    else:
        # cloth_wenyang_unlock_small_list_item:359; equip_service:2644-50.
        # Price belongs to the requested pattern, not to its parent. Do
        # not choose an arbitrary sibling when only a parent is supplied.
        require(positive(target) and target in view.get('pattern_num', ())
                and tw.get('equip_wenyang', target)['pattern_num'] == source)
        pattern = tw.get('equip_views', target)
        require(pattern.get('pattern_basis') == source and len(pattern.get('props', ())) == 1)
        prices, = pattern['props']
        eligible = Outfits(tw).eligible_items(state['base'], target)
        require(all(item in eligible for item, _ in prices))
    require(target not in owned and prices)
    for number, count in prices:
        consume(state, tw, number, count)
    owned[target] = -1
    return {'view_no': target}


def _suit_pattern(state, tw, target):
    # view_transition HD/bin_table/index58#44, both change_to tuples.
    transition = {1443: ((1382, 1383), (3667, 3668), 85),
                  1444: ((1382, 1383), (3667, 3668), 85),
                  1633: ((1631, 1632), (3885,), 99),
                  1634: ((1631, 1632), (3885,), 99)}
    require(target in transition)
    clothes, accessories, ride = transition[target]
    equip, rides = state['equip_views'], state.get('mounts_data', {})
    owned, worn = equip['has_views'], equip['dress_views']
    source = tw.get('equip_wenyang', target)['pattern_num']
    # equip_service:2572-2596 checks actual worn parts and a dressed mount.
    require(target not in owned and source in clothes
            and target in tw.get('equip_views', source).get('pattern_num', ())
            and all(owned.get(k) == -1 and k in worn for k in clothes)
            and any(owned.get(k) == -1 and k in worn for k in accessories)
            and rides.get('has_mounts', {}).get(ride) == -1
            and ride in rides.get('dress_mounts', {}).values())
    Outfits(tw).eligible_items(state['base'], target)
    owned[target] = -1
    return {'view_no': target}


def _collection(state, tw, number):
    require(positive(number) and number in _WARDROBE)
    views, mount, saddle, effect, reward = _WARDROBE[number]
    equip = state['equip_views']
    claims = equip.setdefault('collect_reward', {})
    rides = state.get('mounts_data', {})
    # No award for an unverified effect or a temporary rental.
    require(number not in claims and not effect
            and all(equip['has_views'].get(k) == -1 for k in views)
            and rides.get('has_mounts', {}).get(mount) == -1
            and (not saddle or saddle in rides.get('has_saddles', {})))
    grant(state, tw, reward)
    claims[number] = 1
    return {'suit_no': number}


def wardrobe(state, tw, name, args, now):
    equip = state['equip_views']
    owned = equip['has_views']
    no = args[0]
    require(type(no) is int)
    if name == 'rpc_equip_view_collect_reward':
        return _collection(state, tw, no)
    if name == 'rpc_view_unlock_suit_pattern':
        return _suit_pattern(state, tw, no)
    if name == 'rpc_equip_view_switch_standing':
        require(0 <= no <= 2)  # equip_service.MAX_STAND_IDLE_PLAN
        equip['standing_version'] = no
    elif name == 'rpc_show_dress_view':
        equip['dress_view_show_type'] = flag(no)
    elif name == 'rpc_dress_set_plan_id':
        # SERVER_DRAFT_POLICY: refuse unknown slots, do not buy one here.
        require(positive(no) and (no == 1 or no in state.get('numerical_plan', {})))
        equip['dress_plan'] = no
    elif name == 'rpc_dress_view_suit':
        outfits = Outfits(tw)
        items = outfits.suit(no, base=state['base'])
        require(all(owned.get(k) == -1 or owned.get(k, 0) > now for k in items))
        equip['dress_views'] = outfits.plan(state['base'], owned, outfits.slots(state), items)
    else:
        view = row(tw, 'equip_views', no)
        if name == 'rpc_upgrade_dress_view':
            source = tw.get('equip_wenyang', no)['pattern_num']
            return _upgrade(state, tw, source, no)
        require(owned.get(no) == -1 or owned.get(no, 0) > now)
        if name == 'rpc_view_level_up':
            require(no in tw.rows['cloth_upgrade'])
            return _upgrade(state, tw, no)
        if name in ('rpc_hair_dyeing_unlock', 'rpc_hair_dyeing_use'):
            # cloth_color:1752-1776, equip_service:2329-33. Zero restores
            # the original. Unlock requires an exact server-side price vector.
            require(view_safe(tw, no))
            scheme = args[1]
            require(view['view_type'] in (1, 6) and (no in _DYES_7 or no in _DYES_10)
                    and type(scheme) is int and 0 <= scheme <= (7 if no in _DYES_7 else 10))
            item = equip.setdefault('hair_dyeing', {}).setdefault(
                no, dict(used_dyeing_plan=0, dyeing_plans=[]))
            plans = item['dyeing_plans']
            if name == 'rpc_hair_dyeing_unlock':
                require(scheme > 0 and scheme not in plans and owned[no] == -1)
                for number, count in _DYE_COSTS[scheme]:
                    consume(state, tw, number, count)
                plans.append(scheme)
            require(not scheme or scheme in plans)
            if name == 'rpc_hair_dyeing_use' or flag(args[2]):
                item['used_dyeing_plan'] = scheme
        elif name == 'rpc_hair_cut_view':
            require(view['view_type'] in (1, 6))
            equip.setdefault('hair_cut_view', {})[no] = flag(args[1])
        elif name == 'rpc_equip_view_attach_offset':
            # equip_service:2375 records x/y/z, roll/pitch/yaw. SERVER_DRAFT_POLICY
            # bounds until per-asset editor limits are mapped.
            offset = args[1]
            require(view.get('accessory_id') and no in equip['dress_views']
                    and type(offset) is list and len(offset) == 6
                    and all(type(v) in (int, float) and math.isfinite(v)
                            and abs(v) <= (1 if i < 3 else 360) for i, v in enumerate(offset)))
            equip.setdefault('attach_offset', {})[no] = list(map(float, offset))
        elif name in ('rpc_dress_equip_view_equip', 'rpc_take_off_equip_view_equip'):
            # Pending appearance bindings are server-local. No equipment
            # attributes are copied from a client instance ID.
            attached = state[LOCAL].setdefault('attached', {})
            if name == 'rpc_dress_equip_view_equip':
                key = text(args[1], 24)
                worn = state.get('equips_data', {}).get(key)
                require(type(worn) is dict and positive(worn.get('No')))
                attached[no] = key
            else:
                require(no in attached)
                del attached[no]
        elif name == 'rpc_equips_view_set_view_anim':
            anim = text(args[1], 128)
            require(no in equip['dress_views'] and anim in (view.get('act_graph'), view.get('base_graph')))
            state[LOCAL].setdefault('animations', {})[no] = anim
        else:
            raise Refused(INVALID)
    dyeing.refresh(tw, state)
    return {'view_no': no}


def progress(state, tw, number):
    # other_avatar/collection_progress.calc_progress:67-82 and
    # stuff_items[progress_prop].coll_id. SERVER_DRAFT_POLICY: apply exactly
    # the missing single-item progress in one step when fragments are held.
    cfg = row(tw, 'collect_items', number)
    require(number in tw.get('collect_type_items', cfg['coll_type'])['items_no'])
    require(state['base']['level'] >= cfg['level'], trade.ERR_LACK_LEVEL)
    root = state.setdefault('collection_progress', {})
    unlocked = root.setdefault('unlocked_items', {})
    items = root.setdefault('progress_items', {})
    times = unlocked.get(number, {}).get('unlocked_times', 0)
    require(times < cfg['coll_max'])
    pairs = list(zip(cfg['progress_prop'], cfg['progress_variable'], strict=True))
    total = sum(items.get(k, {}).get('item_count', 0) * weight for k, weight in pairs)
    missing = (times + 1) * cfg['progress_max'] - total
    if missing > 0:
        require(len(pairs) == 1)
        item, weight = pairs[0]
        require(positive(weight) and number in tw.get('stuff_items', item)['coll_id'])
        amount = (missing + weight - 1) // weight
        consume(state, tw, item, amount)
        items.setdefault(item, {'item_count': 0})['item_count'] += amount
    unlocked[number] = {'unlocked_times': times + 1}
    return {'item_no': number}


def book(state, tw, name, args, now):
    number, idx = args
    require(positive(number) and number in _BOOKS and type(idx) is int)
    festival, rewards = _BOOKS[number]
    window = tw.get('festival_activity_table', festival)
    require(window.get('switch') and datetime(*window['start_time'], tzinfo=day_play.TZ).timestamp()
            <= now < datetime(*window['end_time'], tzinfo=day_play.TZ).timestamp())
    album = state.get('collection_book', {}).get(number)
    require(album and album.get('book_no') == number and not album.get('closed'))
    # collection_item_conf HD/bin_table/index220#88. All 137 rows project
    # to five contiguous groups. A stale row for another book cannot count.
    members = {1: range(3127016, 3127034), 2: range(3169291, 3169327), 3: range(1, 55),
               5: range(3169952, 3169963), 6: range(3127034, 3127052)}.get(number, ())
    if name == BOOK[0]:
        require(idx in members and album.get(idx, {}).get('collected'))
        album[idx]['viewed'] = 1
    else:
        claimed = album.setdefault('fetched_index', [])
        require(0 <= idx < len(rewards) and idx not in claimed)
        needed, reward = rewards[idx]
        require(album.get('collection_count', 0) >= needed
                and sum(bool(album.get(i, {}).get('collected')) for i in members) >= needed)
        grant(state, tw, reward)
        claimed.append(idx)
    return {'collection_id': number, 'idx' if name == BOOK[1] else 'stuff_no': idx}


def persona(state, tw, name, args, scene, now):
    local = state[LOCAL]
    if name == 'rpc_renwuzhi_card_interact_operation':
        # community_blog_item:961 (comment), card_collection:415 (share).
        # Counters cannot create a card, credit a win, or authorize a reward.
        require(type(args[0]) is dict and set(args[0]) == {'type'})
        kind = args[0]['type']
        require(type(kind) is int and kind in (1, 2))
        counts = local.setdefault('interactions', {})
        counts[kind] = counts.get(kind, 0) + 1
        return {}
    # renwuzhi_task_service:245–278, persona_makeup:104/112. play_index[292]
    # confirms a Monday 05:00 reset, five admissions and two rewarded wins.
    # SERVER_DRAFT_POLICY: an interrupted run retains its scene, random spawn
    # and original timeout. The next start request resumes it without a fee.
    cfg = tw.get('renwuzhi_consts', 1)
    stories = state.get('renwuzhi_task', {}).get('stories', {})
    available = {tw.rows['renwuzhi_card'].get(card['No'], {}).get('story_id')
                 for card in state.get('renwuzhi_cards', {}).values()
                 if type(card) is dict and positive(card.get('No'))}
    choices = sorted(sid for sid in available if sid in tw.rows['renwuzhi_fuben_data']
                     and set(stories.get(sid, {}).get('finish_task', ())).intersection(
                         tw.get('renwuzhi_task_story', sid)['unlock_task']))
    require(choices, 102356)
    if name == 'rpc_renwuzhi_fuben_start':
        from .p8_renwuzhi import _period_start
        require(scene and scene not in cfg['space_list'] and not tw.get('scene_info', scene).get('is_persona'))
        fuben = state.setdefault('renwuzhi_fuben', {})
        last = fuben.get('last_fuben_refresh_ts', 0)
        if _period_start(tw, now, cfg['renovate_time']) > _period_start(tw, last, cfg['renovate_time']):
            fuben.update(fuben_enter_times=0, fuben_finish_times=0, last_fuben_refresh_ts=now)
            _clear_training(local)
        if _live_training(local, tw, now) and not local.get('training_done'):
            # Re-enter a disconnected run without spending a second admission.
            if local.get('disguise'):
                require(local['disguise'] in choices)
                choices = [local['disguise']]
            local['disguise_choices'] = choices
        else:
            require(fuben.get('fuben_enter_times', 0) < cfg['admit_num'])
            space = secrets.choice(cfg['space_list'])
            require(state['base']['level'] >= tw.get('scene_info', space)['level_min'])
            serial = secrets.choice(_encounter(tw, space))
            _clear_training(local)
            local.update(training_id=new_id().hex(), training_serial=serial,
                         disguise_choices=choices, disguise_space=space, disguise_ts=now)
            fuben['fuben_enter_times'] = fuben.get('fuben_enter_times', 0) + 1
        return {'choices': choices, 'space': local['disguise_space']}
    require(_live_training(local, tw, now) and not local.get('training_done')
            and scene == local.get('disguise_space') and local.get('disguise_choices'))
    choice, randomize = args
    require(type(choice) is int)
    if flag(randomize):
        require(choice == 0)
        choice = secrets.choice(local['disguise_choices'])
    require(choice in choices and choice in local['disguise_choices'])
    npc = tw.get('renwuzhi_fuben_data', choice)
    local.update(disguise=choice, disguise_buff=npc['buff_id'], disguise_choices=[])
    return {'npc_id': choice}


def _encounter(tw, space):
    # TW spaces.s902*.event: 24 releases one random serial, 307 starts
    # makeup, 23 verifies a kill of that group, then 36 clears the room.
    events = tw.rows.get(f'spaces.s{space}.event', {})
    points = tw.rows.get(f'spaces.s{space}.monster', {})
    spawn, goal = events.get(3, {}), events.get(5, {})
    serials = spawn.get('monster_id_released')
    require(spawn.get('No') == 24 and spawn.get('monster_random_release_count') == 1
            and events.get(4, {}).get('No') == 307 and goal.get('No') == 23
            and goal.get('number_killed') == 1 and goal.get('monsters_id_detected') == serials
            and events.get(6, {}).get('No') == 36 and serials and all(k in points for k in serials))
    return serials


def _live_training(local, tw, now):
    scene = local.get('disguise_space')
    return (local.get('training_id') and scene in tw.get('renwuzhi_consts', 1)['space_list']
            and 0 <= now - local['disguise_ts'] < tw.get('scene_info', scene)['duration'])


def _clear_training(local):
    for key in tuple(local):
        if key.startswith(('disguise', 'training_')):
            del local[key]


async def start_training(world, player, now):
    from . import visits
    body = player.actor.body
    require(not player.combat.dead and not player.combat.in_battle and player.travel
            and not world.visits.is_dungeon(body.spaceno) and not visits.occupied(world, player))
    result = {}

    def start(state):
        local = state[LOCAL]
        result.update(persona(state, world.tw, 'rpc_renwuzhi_fuben_start', (), body.spaceno, now))
        scene = result['space']
        require(scene not in player.session.missing_maps)
        _encounter(world.tw, scene)
        info = world.tw.get('scene_info', scene)
        world.visits.limits_for(scene).destination(info['entrance'], info['orientation'])
        local.update(training_origin=body.spaceno,
                     training_pose=[float(v) for v in (*body.position, body.yaw)])

    receipt = await trade.change(world, player, start)
    scene = result['space']
    info = world.tw.get('scene_info', scene)
    await world.visits.story_transfer(player, scene, info['entrance'], info['orientation'],
                                      'persona_training', space_id=world.app.codec.wire(new_id()))
    return receipt, result


async def makeup_training(world, player, args, now):
    from . import battle_effects, story_monsters
    tw = world.tw
    scene = player.actor.body.spaceno
    local = player.actor.properties.snapshot_root(LOCAL, View.STORE)
    require(not player.combat.dead and local.get('disguise_choices')
            and scene == local.get('disguise_space'))
    choice, randomize = args
    if flag(randomize):
        require(type(choice) is int and choice == 0)
        choice = secrets.choice(local['disguise_choices'])
    require(positive(choice) and choice in local['disguise_choices'])
    buff = tw.get('renwuzhi_fuben_data', choice)['buff_id']
    effects = player.combat.effects.copy()
    battle_effects.apply(effects, tw, buff, time.time(), scene)
    require(buff in effects and effects[buff].row.get('change_model_with_skill'))

    def apply_choice(state):
        persona(state, tw, 'rpc_renwuzhi_start_makeup', (choice, False), scene, now)

    receipt = await player.combat.commit(world, player, effects=effects, edit=apply_choice)
    story_monsters.reconcile(world, player)
    return receipt, {'npc_id': choice}


def training_monster(world, player, now):
    """One private spawn per live run, sharing the existing combat/kill checks."""
    scene, tw = player.actor.body.spaceno, world.tw
    if scene not in tw.rows.get('renwuzhi_consts', {}).get(1, {}).get('space_list', ()):
        return None
    from .monsters import MonsterPoint
    local = player.actor.properties.snapshot_root(LOCAL, View.STORE)
    if (not _live_training(local, tw, now) or scene != local.get('disguise_space')
            or local.get('training_done') or local.get('disguise_choices')
            or local.get('disguise_buff') not in player.combat.effects):
        return None
    serial = local['training_serial']
    spawn = tw.rows.get(f'spaces.s{scene}.monster', {}).get(serial)
    if not spawn:
        return None
    key = (local['training_id'], spawn['monster_no'])
    if key not in player.view.private_monsters:
        point = MonsterPoint.load(tw, scene, serial)
        mob = replace(point, task_id=key[0]).create(world.app, owner_id=player.actor.entity.wire_id)
        mob.body.expires = local['disguise_ts'] + tw.get('scene_info', scene)['duration']
        player.view.private_monsters[key] = mob
    return key


def training_kill(state, tw, number, task_id, scene):
    """Only reached via battle_hits.award after can_credit checks the actual spawn."""
    local = state.get(LOCAL, {})
    if (not task_id or task_id != local.get('training_id') or local.get('training_done')
            or scene != local.get('disguise_space') or not local.get('disguise')
            or local.get('disguise_choices') or not _live_training(local, tw, time.time())):
        return False
    serial = local['training_serial']
    if (serial not in _encounter(tw, scene)
            or tw.get(f'spaces.s{scene}.monster', serial)['monster_no'] != number):
        return False
    from .p8_renwuzhi import grant_persona_reward
    from .task_items import NormalItems
    fuben = state['renwuzhi_fuben']
    cfg = tw.get('renwuzhi_consts', 1)
    if fuben.get('fuben_finish_times', 0) < cfg['renovate_num']:
        try:
            for reward in tw.get('renwuzhi_fuben_data', local['disguise'])['reward_list']:
                grant_persona_reward(state, tw, NormalItems.load(tw), reward, secrets.SystemRandom(), [])
        except FieldError as exc:
            # Roll back the killing blow together with the award. imp_combat
            # catches TableError, so the owner can free space and try again.
            raise TableError('renwuzhi_fuben_data', local['disguise'], reason=exc.reason) from exc
        fuben['fuben_finish_times'] = fuben.get('fuben_finish_times', 0) + 1
    local['training_done'] = True
    return True


async def exit_training(world, player):
    local = player.actor.properties.snapshot_root(LOCAL, View.STORE)
    if not local.get('training_id') or local.get('disguise_space') != player.actor.body.spaceno:
        return False
    dest = local['training_origin']
    x, y, z, yaw = local['training_pose']
    effects = player.combat.effects.copy()
    effects.pop(local.get('disguise_buff'), None)
    receipt = await player.combat.commit(world, player, effects=effects, battle=False, target=b'',
                                         edit=lambda state: _clear_training(state[LOCAL]))
    await trade.deliver(player.session, player, [receipt], [])
    await world.visits.story_transfer(player, dest, (x, y, z), yaw, 'persona_training_exit')
    return True


def expression(state, tw, name, args, now):
    data = state.setdefault('face_expression', {})
    if name == 'rpc_set_default_face_expression':
        eid = text(args[0], 128)
        require(all(c.isalnum() or c in '_-+=' for c in eid))
        cd = tw.get('expression_action_config', 1)['set_expression_cd']
        require(not data.get('change_ts') or now >= data['change_ts'] + cd)
        data.update(eid=eid, use_flag=1, change_ts=now)
    elif name == 'rpc_set_use_default_face_expression':
        enabled = flag(args[0])
        require(not enabled or data.get('eid'))
        data['use_flag'] = enabled
    else:
        data.update(eid='', use_flag=0)
    return {}


def _near(body, cfg):
    require(body and body.spaceno == cfg['target_space']
            and math.dist(body.position, cfg['target_position']) <= cfg['target_radius'])


def _photo(raw):
    # SERVER_DRAFT_POLICY: opaque local photo references only. The server
    # never fetches or dereferences a client-provided URL.
    value = text(raw, 1024)
    require('://' not in value and not value.startswith(('/', '\\')) and '..' not in value)
    return value


def _clue_allowed(cfg, state, now, weather, action):
    if 'weather' in cfg:
        return weather in cfg['weather'] and state.get('weather', {}).get('current_weather') == weather
    if 'action_id' in cfg:
        # An action number on a photo is not proof of an authorized action.
        return cfg['action_id'] == action and state.get('action_state', {}).get('action_id') == action
    if 'quest' in cfg:
        return all(k in state.get('tasks_finish_map', {}) for k in cfg['quest'])
    t = datetime.fromtimestamp(now, day_play.TZ)
    return any(start <= t.isoweekday() <= end and lo <= t.hour < hi
               for start, end, lo, hi in zip(cfg.get('week_start', ()), cfg.get('week_end', ()),
                                              cfg.get('hour_start', ()), cfg.get('hour_end', ())))


def scenery(state, tw, args, body, now):
    number, raw, weather, action = args
    cfg = row(tw, 'tianjige_scenery', number)
    _near(body, cfg)
    require(type(weather) is int and type(action) is int)
    root = state.setdefault('tianjimilu', {})
    pictures = root.setdefault('scenery', {})
    pictures[number] = dict(url=_photo(raw), weather=weather, action_id=action)
    clues = root.setdefault('clues', {})
    # SERVER_DRAFT_POLICY: first picture gets its unconditional award. Extra
    # weather, task and time clues must be reconstructible from server state.
    for clue in cfg.get('collect_unlock_clue', ()):
        ref = tw.get('tianjige_scenery_clue', clue).get('acquire_require')
        if clue in cfg.get('collect_award_clue', ()) or (
                ref and _clue_allowed(tw.get('tianjige_scenery_require', ref),
                                      state, now, weather, action)):
            clues.setdefault(clue, now)
    # common/consts/consts.COLLECTION_TYPE_SCENERY = 6.
    root.setdefault('collected_num', {})[6] = sum(tw.get('tianjige_scenery', i)['record_count']
                                                 for i in pictures)
    return {number: pictures[number]}


def sight(state, tw, name, value, now, body, npcs):
    root = state.setdefault('tianjimilu', {})
    if name == MING + 'clue_npc_dialog':
        require(type(value) is dict)
        no = value.get('npc_no')
        require(positive(no) and no in npcs.values()
                and no in tw.get('tianjige_ming_sheng_clue_type', 1)['NPC_id'])
        event = tw.get('tianjige_ming_sheng_event_to_clue_data', f'1_{no}')
        clues = root.setdefault('ming_sheng_clues', {})
        added = []
        for clue in event['clue_id']:
            cfg = tw.get('tianjige_ming_sheng_clue_data', clue)
            require(cfg['NPC_id'] == no and cfg['access_id'] == 1 and not cfg.get('pre_condition'))
            if clue not in clues:
                clues[clue] = now
                added.append(clue)
        return {'clue_id': added}
    if name == 'tianjige_on_npc_chat':
        require(type(value) is dict and type(value.get('npc_id')) is bytes)
        ident = value.get('dialog_id')
        cfg = row(tw, 'tianjimilu_miwen_dialog', ident)
        npc = npcs.get(value['npc_id'])
        require(npc and npc in (cfg.get('npc1_no'), cfg.get('npc2_no')))
        root.setdefault('secret_dialog_ids', {}).setdefault(ident, now)
        return {'idx': ident}
    if name == MING + 'save_mingxinpian':
        cards = root.setdefault('ming_sheng_mingxinpian', {})
        require(type(value) is dict and len(cards) < tw.get(
            'tianjige_ming_sheng_config', 1)['mingxianpian_limit'])
        key = uuid4().hex
        cards[key] = dict(url=_photo(value.get('url')), ts=now)
        return {'postcard_id': key}
    if name == MING + 'delete_mingxinpian':
        key = text(value, 32)
        require(root.get('ming_sheng_mingxinpian', {}).pop(key, None))
        return {}
    album = root.setdefault('ming_sheng', {})
    if name == MING + 'collect':
        require(type(value) is dict)
        number = value.get('id')
        cfg = row(tw, 'tianjige_ming_sheng_data', number)
        _near(body, cfg)
        require(state['base']['level'] >= cfg['level']
                and set(cfg['clue_id']) <= root.get('ming_sheng_clues', {}).keys())
        album.setdefault(number, {'reward': False})['url'] = _photo(value.get('url'))
        return {}
    require(name == MING + 'get_reward')
    cfg = row(tw, 'tianjige_ming_sheng_data', value)
    require(value in album and album[value].get('url') and not album[value].get('reward'))
    grant(state, tw, cfg['reward'])
    album[value]['reward'] = True
    return {}


def clue_gift(tw, source, target, ledger, name, ident, now):
    # Mutate detached copies under both locks, then commit with p10_scene.commit.
    scenic = name == 'tianjige_send_clue'
    key = 'clues' if scenic else 'ming_sheng_clues'
    require(positive(ident) and ident in source.get(key, {}) and ident not in target.get(key, {}))
    if scenic:
        cfg = tw.get('tianjige_scenery_clue', ident)
        stamps = ledger.setdefault('gift_times', {})
        require(not cfg.get('forbid_help_gift') and now >= stamps.get(ident, 0) + cfg['gift_cd'])
        stamps[ident] = now
    else:
        cfg = tw.get('tianjige_ming_sheng_config', 1)
        require(tw.get('tianjige_ming_sheng_clue_data', ident).get('help'))
        today = day_play.game_day(tw, now).toordinal()
        if ledger.get('clue_day') != today:
            ledger.update(clue_day=today, gift_count=0)
        require(ledger['gift_count'] < cfg['daygift_limit'])
        ledger['gift_count'] += 1
        source.setdefault('ming_sheng_clues_give', {})[ident] = now
        source['ming_sheng_clues_give_total'] = source.get('ming_sheng_clues_give_total', 0) + 1
        target['ming_sheng_clues_get'] = target.get('ming_sheng_clues_get', 0) + 1
    target.setdefault(key, {})[ident] = now


def collect_reward(state, tw, category, step, now):
    require(positive(category) and positive(step))
    key = f'{category}_{step}'  # tianjimilu_service:129
    cfg = tw.get('tianjimilu_collect_reward', key)
    root = state.setdefault('tianjimilu', {})
    receipts = root.setdefault('collection_reward', {})
    require(key not in receipts and root.get('collected_num', {}).get(category, 0) >= cfg['num'])
    grant(state, tw, cfg['reward'])
    receipts[key] = now
    return {'type_id': category, 'step': step}


def hide_channel(state, args):
    # special_follow_service:272-284 reads chat.hide_sf_msg[pid].
    pid, kind, enable = args
    pid = text(pid, 24)
    require(positive(kind))
    hidden = state.setdefault('chat', {}).setdefault('hide_sf_msg', {})
    values = hidden.setdefault(pid, [])
    if flag(enable):
        if kind not in values:
            values.append(kind)
    elif kind in values:
        values.remove(kind)
    if not values:
        del hidden[pid]
    return {}


def apply(state, tw, name, args, now, *, body=None, npcs=None):
    """Apply a validated request to one detached state, with no implicit grant."""
    try:
        if name in RENAME:
            return rename(state, tw, args[0], now)
        if name.startswith('rpc_makeup_'):
            return makeup(state, tw, name, args)
        if name in BOOK:
            return book(state, tw, name, args, now)
        if name.startswith(ROLE):
            return persona(state, tw, name, args, body.spaceno if body else None, now)
        if name == 'collection_progress_unlock_collection_item':
            return progress(state, tw, args[0])
        if name == 'tianjimilu_get_collection_reward':
            return collect_reward(state, tw, *args, now)
        if name == 'tianjige_scenery_collect':
            return scenery(state, tw, args, body, now)
        if name.startswith(MING) or name == 'tianjige_on_npc_chat':
            return sight(state, tw, name, args[0], now, body, npcs or {})
        if name.endswith('_default_face_expression'):
            return expression(state, tw, name, args, now)
        if name == 'rpc_set_hide_sys_msg_personal_channel':
            return hide_channel(state, args)
        return wardrobe(state, tw, name, args, now)
    except Refused:
        raise
    except FieldError:
        raise Refused(trade.ERR_BAG_TOO_FULL) from None
    except (TableError, ValueError, KeyError, TypeError, IndexError, day_play.Unsupported):
        raise Refused(INVALID) from None

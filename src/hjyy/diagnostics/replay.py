"""In-memory round trip of outbound area updates. No values leave the check."""
from collections import Counter

from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from hjyy.sync.schema import View
from hjyy.sync.snapshot import outfit_fields, owner_fields
from hjyy.sync.tw_permissions import empty_plans


def _key(part):
    fields = part.ListFields()
    if len(fields) != 1 or fields[0][0].name not in ('ivalue', 'svalue'):
        raise ValueError('Invalid area key')
    return fields[0][1]


def _read(item, top=False):
    tag = item.oper - (6 if top else 34)
    if tag in (0, 1, 2):
        fields = item.value.ListFields()
        if (item.HasField('dict') or len(fields) != 1
                or type(fields[0][1]) is not (int, float, bytes)[tag]):
            raise ValueError('Invalid area value')
        return item.value.SerializeToString()
    if tag not in (3, 4) or not item.HasField('dict') or item.HasField('value'):
        raise ValueError('Invalid area container')
    if tag == 3:
        return [_read(child) for child in item.dict.item]
    return _mapping(item.dict.item)


def _mapping(items, top=False):
    result = {}
    for item in items:
        key = _key(item.name)
        if key in result:
            raise ValueError('Duplicate area key')
        result[key] = _read(item, top)
    return result


def check_avatar(payload, peer=None, *, owner_plans=None):
    """Check saved owner plans or the strictly empty viewer-side template."""
    msg = pb.AreaCreateEntityMsg.FromString(payload)
    name = b'jingmai_data'
    template = empty_plans()
    plans = template if owner_plans is None else owner_plans
    if (peer is not None and owner_plans is not None) or not template.keys() <= plans.keys():
        raise ValueError('Unexpected avatar plans')
    expected = _mapping(assignments({'jingmai_data': plans}), True)
    if peer is None:
        fields = (field for field in msg.props.props if field.name.svalue == name)
    else:
        # Compare every extra and omitted key, not just a list of source fields.
        fields = msg.props.props
        expected.update(_mapping(assignments(outfit_fields(peer)), True))
    if _mapping(fields, True) != expected:
        raise ValueError('Unexpected avatar snapshot')
    return sum(plans[key] == blank for key, blank in template.items())


def check(state, batch, payload, *, prior=()):
    """Apply the accepted wire operations to this recipient's prior projection."""
    packets = [pb.AoiProp.FromString(frame) for frame in (*prior, payload)]
    if any(packet.guid != state.guid for packet in packets):
        raise ValueError('Wrong area target')
    project = owner_fields if batch.audience.view is View.OWNER else outfit_fields
    names = {change.path[0] for change in batch.delta}
    before = {k: old for k in names if (old := state.previous_root(batch, k)) is not None}
    current = {k: state.snapshot_root(k, batch.audience.view) for k in names}
    # Owner creation always projects the character preview into appearance.
    # Compare just its persistent children, including the first makeup slot.
    if batch.audience.view is View.OWNER and 'appearance' in names:
        before.setdefault('appearance', {})
    actual = _mapping(assignments(project(before)), True)
    expected = _mapping(assignments(project(current)), True)
    counts = Counter(batches=len(packets))
    for item in (prop for packet in packets for prop in packet.props):
        target = actual
        for part in item.path:
            target = target.get(_key(part))
            if type(target) is not dict:
                raise ValueError('Missing area parent')
        if item.path:
            counts['nested'] += 1
        name = _key(item.name)
        if item.oper == 4:
            if name not in target or item.HasField('value') or item.HasField('dict'):
                raise ValueError('Invalid area removal')
            del target[name]
            counts['delete'] += 1
            continue
        counts['replace' if name in target else 'insert'] += 1
        if item.oper in (9, 10):
            counts['list' if item.oper == 9 else 'map'] += 1
        target[name] = _read(item, True)
    if actual != expected:
        raise ValueError('Incremental area update differs from full projection')
    return dict(counts)

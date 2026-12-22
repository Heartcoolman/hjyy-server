"""Typed child writes for AoiProp. Compare final, recipient-specific wire values."""
from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from .delta import changes, Op


def _key(dest, key):
    if type(key) is int:
        dest.ivalue = key
    elif type(key) in (str, bytes):
        dest.svalue = key if type(key) is bytes else key.encode('utf8')
    else:
        raise ValueError('Unsupported property key')


def _delete(path):
    item = pb.PropItem(oper=4)
    _key(item.name, path[-1])
    for key in path[:-1]:
        _key(item.path.add(), key)
    return item


def child_writes(root, before, after):
    """Map insert/delete and typed replacements. A list is a single ordered value."""
    for change in changes(before, after, (root,)):
        if change.op is Op.DELETE:
            yield _delete(change.path)
            continue
        if change.op is Op.CLEAR:
            old = before
            for part in change.path[1:]:
                old = old[part]
            if isinstance(old, dict):
                # Deliver removals to item-specific listeners even for the last entry.
                for key in old:
                    yield _delete((*change.path, key))
                continue
            value = []
        else:
            value = change.value
        item, = assignments({change.path[-1]: value})
        for part in change.path[:-1]:
            _key(item.path.add(), part)
        yield item

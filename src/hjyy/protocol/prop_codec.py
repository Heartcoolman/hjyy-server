"""Encode PropItem values. Incremental AOI operations are outside this codec."""

from generated import common_pb2 as pb

LIST = 44
DICT = 45
MAX_DEPTH = 32
# Per PropItem tree (one AreaMessage.param). A large snapshot may contain
# tens of thousands of fields. Charge each list slot and dictionary entry
# once, including nested containers, before allocating their Python values.
MAX_ELEMENTS = 131_072


class Float32(float):
    """Explicitly select PropValue.fvalue. Native floats use dvalue."""


def decimal_int(text, *, signed=False):
    """Parse a text integer only at RPC sites that accept decimal keys/values.

    common.proto:158 uses signed int64. isdigit() also accepts characters
    such as ² that int() cannot parse. Bound the conversion before calling
    int() so a long decimal cannot hit Python's configurable digit limit.
    """
    if type(text) is not str:
        return None
    negative = signed and text.startswith('-')
    digits = text[1:] if signed and text.startswith(('-', '+')) else text
    if not digits.isdecimal():
        return None
    digits = digits.lstrip('0') or '0'
    if len(digits) > 19:
        return None
    value = -int(digits) if negative else int(digits)
    return value if -(1 << 63) <= value < 1 << 63 else None


def _put_scalar(target: pb.PropValue, value) -> None:
    if value is None:
        target.SetInParent()
    elif isinstance(value, int):
        target.ivalue = int(value)
    elif isinstance(value, Float32):
        target.fvalue = value
    elif isinstance(value, float):
        target.dvalue = value
    elif isinstance(value, str):
        target.svalue = value.encode('utf-8')
    elif isinstance(value, bytes):
        target.svalue = value
    else:
        raise TypeError(f'unsupported property scalar {type(value).__name__}')


def _scalar(value: pb.PropValue):
    fields = value.ListFields()
    if len(fields) > 1:
        raise ValueError('ambiguous property scalar')
    return fields[0][1] if fields else None


def _key(name: pb.PropValue):
    key = _scalar(name)
    if isinstance(key, bytes):
        try:
            return key.decode('utf-8')
        except UnicodeDecodeError:
            pass
    return key


def _put(item: pb.PropItem, value, depth: int) -> None:
    if depth > MAX_DEPTH:
        raise ValueError('property nesting limit exceeded')
    if isinstance(value, (list, tuple)):
        item.oper = LIST
        item.dict.SetInParent()
        for field in value:
            _put(item.dict.item.add(), field, depth + 1)
    elif isinstance(value, dict):
        item.oper = DICT
        item.dict.SetInParent()
        seen = set()
        for key, field in value.items():
            child = item.dict.item.add()
            _put_scalar(child.name, key)
            wire_key = _key(child.name)
            if wire_key in seen:
                raise ValueError('duplicate property key after encoding')
            seen.add(wire_key)
            _put(child, field, depth + 1)
    else:
        _put_scalar(item.value, value)


def encode(value) -> pb.PropItem:
    result = pb.PropItem()
    _put(result, value, 0)
    return result


def _read(item: pb.PropItem, depth: int, remaining: list[int]):
    if depth > MAX_DEPTH:
        raise ValueError('property nesting limit exceeded')
    if item.HasField('msg') or item.HasField('dict_binary'):
        raise ValueError('unexpected non-value property')
    if item.oper not in (LIST, DICT):
        if item.HasField('dict'):
            raise ValueError('missing property container type')
        return _scalar(item.value)
    if item.HasField('value'):
        raise ValueError('mixed scalar and container property')
    remaining[0] -= len(item.dict.item)
    if remaining[0] < 0:
        raise ValueError('property element limit exceeded')
    if item.oper == LIST:
        return [_read(child, depth + 1, remaining) for child in item.dict.item]
    result = {}
    for child in item.dict.item:
        if not child.HasField('name'):
            raise ValueError('missing property key')
        key = _key(child.name)
        if key in result:
            raise ValueError('duplicate property key')
        result[key] = _read(child, depth + 1, remaining)
    return result


def decode(item: pb.PropItem):
    """Only dictionary keys are interpreted as text. Values preserve raw bytes."""
    return _read(item, 0, [MAX_ELEMENTS])


def encode_args(args, kwargs=None) -> pb.PropItem:
    if not isinstance(args, (tuple, list)):
        raise TypeError('positional RPC arguments must be a tuple or list')
    if not kwargs:
        return encode(args)
    if not all(isinstance(k, str) and k != '__args' for k in kwargs):
        raise ValueError('invalid keyword argument name')
    values = dict(kwargs)
    if args:
        values['__args'] = args
    return encode(values)


def decode_args(item: pb.PropItem | None) -> tuple[list, dict]:
    data = decode(item) if item is not None else None
    if data is None:
        return [], {}
    if isinstance(data, list):
        return data, {}
    if isinstance(data, dict):
        args = data.pop('__args', [])
        if isinstance(args, list) and all(isinstance(key, str) for key in data):
            return args, data
    raise ValueError('invalid RPC argument structure')

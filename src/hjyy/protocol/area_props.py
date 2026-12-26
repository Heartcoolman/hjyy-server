"""Typed creation fields in AoiProp.props, distinct from RPC argument values."""
import math

from .prop_codec import DICT, LIST, encode


def _field_tag(item, *, nested):
    # The Android handler indexes the operation table with (oper - 1).
    # A top-level assignment and a child value have different operation numbers.
    first = 34 if nested else 6
    if item.HasField('name') and not (item.name.HasField('ivalue') or item.name.HasField('svalue')):
        raise ValueError('Expected integer or byte string creation key')
    if item.oper in (LIST, DICT):
        kind = 3 if item.oper == LIST else 4
        for child in item.dict.item:
            _field_tag(child, nested=True)
    elif item.value.HasField('ivalue'):
        kind = 0
    elif item.value.HasField('dvalue') or item.value.HasField('fvalue'):
        if not math.isfinite(item.value.dvalue) or not math.isfinite(item.value.fvalue):
            raise ValueError('Non-finite creation field')
        kind = 1
    elif item.value.HasField('svalue'):
        kind = 2
    else:
        raise ValueError('No typed creation field for null')
    item.oper = first + kind


def assignments(fields):
    """Project a validated mapping into full top-level field assignments."""
    if not isinstance(fields, dict):
        raise ValueError('Expected a creation field mapping')
    items = encode(fields).dict.item
    for item in items:
        _field_tag(item, nested=False)
    return items

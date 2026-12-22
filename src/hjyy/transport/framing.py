"""Little-endian Gate frames and the single-frame 0x8000 envelope."""

from struct import Struct

MAX_FRAME = 4 * 1024 * 1024
PASSTHROUGH = 0x8000
_LENGTH = Struct('<I')
_METHOD = Struct('<H')


def checked_length(header: bytes, max_frame: int) -> int:
    length = _LENGTH.unpack(header)[0]
    if not 2 <= length <= max_frame:
        raise ValueError(f'invalid frame length: {length}')
    return length


def pack_frame(method: int, payload: bytes, max_frame: int = MAX_FRAME) -> bytes:
    size = len(payload) + _METHOD.size
    if not 0 <= method <= PASSTHROUGH:
        raise ValueError(f'invalid method index: {method}')
    if size > max_frame:
        raise ValueError(f'frame too large: {size}')
    return _LENGTH.pack(size) + _METHOD.pack(method) + payload


def unpack_body(body: bytes) -> tuple[int, bytes]:
    method = _METHOD.unpack_from(body)[0]
    if method > PASSTHROUGH:
        raise ValueError(f'invalid method index: {method}')
    return method, body[_METHOD.size:]


def unpack_inner(payload: bytes, max_frame: int = MAX_FRAME) -> tuple[int, bytes]:
    if len(payload) < 6 or checked_length(payload[:4], max_frame) != len(payload) - 4:
        raise ValueError('expected exactly one inner frame')
    method, message = unpack_body(payload[4:])
    if method == PASSTHROUGH:
        raise ValueError('recursive passthrough envelope')
    return method, message

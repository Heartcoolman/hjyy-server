"""Keep the 12-byte ObjectId separate from the two candidate wire formats."""

import base64
import itertools
import secrets
import time
from dataclasses import dataclass

_PROCESS_ID = secrets.token_bytes(5)
_COUNTER = itertools.count(secrets.randbits(24))


def new_id() -> bytes:
    """Timestamp, per-process random component and 24-bit sequence."""
    timestamp = int(time.time()).to_bytes(4, 'big')
    return timestamp + _PROCESS_ID + (next(_COUNTER) & 0xFFFFFF).to_bytes(3, 'big')


def _check_raw(raw: bytes) -> None:
    if not isinstance(raw, bytes) or len(raw) != 12:
        raise ValueError('expected a 12-byte ObjectId')


def validate_client_id(value: bytes) -> None:
    """TW genid returns 16 Base64 bytes. Also accept raw M0 fixtures independently of entity IDs."""
    if not isinstance(value, bytes):
        raise ValueError('Bad client id')
    if len(value) == 12:
        return
    if len(value) != 16:
        raise ValueError('Bad client id length')
    _check_raw(base64.b64decode(value, validate=True))


@dataclass(frozen=True, slots=True)
class IdCodec:
    mode: str = 'raw'

    def __post_init__(self):
        if self.mode not in ('raw', 'base64'):
            raise ValueError('unknown entity ID format')

    def wire(self, raw: bytes) -> bytes:
        _check_raw(raw)
        return raw if self.mode == 'raw' else base64.b64encode(raw)

    def text(self, raw: bytes) -> str:
        wire_id = self.wire(raw)
        return wire_id.hex() if self.mode == 'raw' else wire_id.decode('ascii')

    def parse(self, text: bytes | str) -> bytes:
        if self.mode == 'raw' and isinstance(text, bytes) and len(text) == 12:
            return text
        if isinstance(text, bytes):
            text = text.decode('ascii')
        if not isinstance(text, str):
            raise ValueError('entity ID must be text or bytes')
        if self.mode == 'raw' and len(text) == 24:
            result = bytes.fromhex(text)
        elif self.mode == 'base64' and len(text) == 16:
            result = base64.b64decode(text, validate=True)
        else:
            raise ValueError('unexpected entity ID length')
        _check_raw(result)
        return result

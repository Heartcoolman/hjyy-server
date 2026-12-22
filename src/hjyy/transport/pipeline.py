"""Stateful legacy transforms for the isolated local protocol simulator."""

import asyncio
import zlib

from cryptography.hazmat.decrepit.ciphers.algorithms import ARC4
from cryptography.hazmat.primitives.ciphers import Cipher


class Pipeline:
    def __init__(self, max_buffer: int):
        self._chunk = min(max_buffer, 16 * 1024)
        self._rx = self._tx = None
        self._inflate = self._deflate = None

    def enable_encryption(self, key: bytes) -> None:
        if len(key) != 20 or self._rx is not None or self._inflate is not None:
            raise ValueError('invalid session key or encryption transition')
        cipher = Cipher(ARC4(key), mode=None)
        self._rx = cipher.decryptor()
        self._tx = cipher.encryptor()

    def enable_compression(self) -> None:
        if self._inflate is not None:
            raise ValueError('compression already enabled')
        self._inflate = zlib.decompressobj(wbits=15)
        self._deflate = zlib.compressobj(wbits=15)

    def encode(self, frame: bytes) -> bytes:
        if self._deflate is not None:
            frame = self._deflate.compress(frame) + self._deflate.flush(zlib.Z_SYNC_FLUSH)
        return self._tx.update(frame) if self._tx is not None else frame

    def _decrypt(self, data: bytes) -> bytes:
        return self._rx.update(data) if self._rx is not None else data

    async def read_exactly(self, reader: asyncio.StreamReader, size: int) -> bytes:
        inflater = self._inflate
        if inflater is None:
            # Before each handshake transition, leave the next frame untouched.
            return self._decrypt(await reader.readexactly(size))

        # Compression is the last transition. Decrypt each wire chunk once,
        # but inflate only the requested bytes (first 4, then a checked length).
        result = bytearray()
        chunk = inflater.unconsumed_tail
        while True:
            try:
                result.extend(inflater.decompress(chunk, size - len(result)))
            except zlib.error as exc:
                raise ValueError('invalid compressed data') from exc
            if inflater.eof:
                raise ValueError('unexpected end of continuous compression stream')
            if len(result) == size:
                return bytes(result)
            chunk = await reader.read(self._chunk)
            if not chunk:
                raise asyncio.IncompleteReadError(bytes(result), size)
            chunk = self._decrypt(chunk)

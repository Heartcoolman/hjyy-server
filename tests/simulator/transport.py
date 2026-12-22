"""The simulator speaks only TCP on IPv4 loopback, with an in-memory test key."""

import asyncio
from hashlib import sha1
import os
import struct
import zlib

from cryptography.hazmat.decrepit.ciphers.algorithms import ARC4
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.padding import OAEP, MGF1
from cryptography.hazmat.primitives.ciphers import Cipher

from generated import client_gate_pb2 as gate, common_pb2 as pb
from .protocol import frame, require


class Loopback:
    def __init__(self, port, public_key):
        self.port = port
        self.public_key = public_key
        self.encrypt = self.decrypt = self.zip = self.unzip = None
        self.buffer = bytearray()
        self.history = []

    async def __aenter__(self):
        self.reader, self.writer = await asyncio.open_connection('127.0.0.1', self.port)
        return self

    async def __aexit__(self, *exc):
        self.writer.close()
        try:
            await self.writer.wait_closed()
        except ConnectionError:
            pass  # Server can close a rejected connection first.

    async def send(self, data):
        if self.zip:
            data = self.zip.compress(data) + self.zip.flush(zlib.Z_SYNC_FLUSH)
        if self.encrypt:
            data = self.encrypt.update(data)
        self.writer.write(data)
        await self.writer.drain()

    async def _read(self, size):
        if not self.unzip:
            # Do not consume bytes from the next encryption/compression phase.
            data = await self.reader.readexactly(size)
            return self.decrypt.update(data) if self.decrypt else data
        while len(self.buffer) < size:
            chunk = await self.reader.read(16384)
            if not chunk:
                raise EOFError('closed while expecting a server message')
            self.buffer.extend(self.unzip.decompress(self.decrypt.update(chunk)))
        result = bytes(self.buffer[:size])
        del self.buffer[:size]
        return result

    async def receive(self, allowed):
        length, method = struct.unpack('<IH', await self._read(6))
        require(2 <= length <= 4 * 1024**2, f'invalid length {length}')
        require(method in allowed, f'expected IGateClient{list(allowed)}, received [{method}]')
        message = allowed[method]
        msg = message.FromString(await self._read(length - 2))
        require(msg.IsInitialized(), f'incomplete server {message.__name__}')
        self.history.append(method)
        return method, msg

    async def expect(self, index, message):
        async with asyncio.timeout(5):
            _, msg = await self.receive({index: message})
            return msg

    async def handshake(self, client_id, *, wrong_seed=False):
        await self.send(frame(0, b''))
        seed = (await self.expect(0, gate.SessionSeed)).seed
        key = sha1(os.urandom(32)).digest()
        request = gate.SessionKey(
            random_padding_header=os.urandom(2), session_key=key,
            seed=seed ^ int(wrong_seed), random_padding_tail=os.urandom(9),
        )
        encoded = self.public_key.encrypt(
            request.SerializeToString(), OAEP(MGF1(hashes.SHA1()), hashes.SHA1(), None),
        )
        await self.send(frame(1, gate.EncryptString(encryptstr=encoded).SerializeToString()))
        self.encrypt = Cipher(ARC4(key), None).encryptor()
        self.decrypt = Cipher(ARC4(key), None).decryptor()
        if wrong_seed:
            return
        await self.expect(1, pb.Void)
        req = pb.ConnectServerRequest(type=pb.ConnectServerRequest.NEW_CONNECTION, clientid=client_id)
        await self.send(frame(2, req.SerializeToString()))
        self.zip = zlib.compressobj(wbits=12, memLevel=5)
        self.unzip = zlib.decompressobj(wbits=15)
        reply = await self.expect(2, pb.ConnectServerReply)
        require(reply.type == pb.ConnectServerReply.CONNECTED, 'connection rejected')

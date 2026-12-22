import asyncio
import os
import struct
import unittest
import zlib

from cryptography.hazmat.decrepit.ciphers.algorithms import ARC4
from cryptography.hazmat.primitives.ciphers import Cipher

from hjyy.transport.connection import Connection
from hjyy.transport.framing import pack_frame, unpack_inner


class FramingTest(unittest.TestCase):
    def test_little_endian_and_nested_frame(self):
        inner = pack_frame(9, b'abc')
        self.assertEqual(inner, b'\x05\x00\x00\x00\x09\x00abc')
        self.assertEqual(pack_frame(0x8000, inner), b'\x0b\x00\x00\x00\x00\x80' + inner)
        self.assertEqual(unpack_inner(inner), (9, b'abc'))
        self.assertEqual(unpack_inner(pack_frame(7, b'')), (7, b''))
        for bad in [b'', inner[:-1], inner + inner, pack_frame(0x8000, inner)]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                unpack_inner(bad)
        with self.assertRaises(ValueError):
            unpack_inner(inner, max_frame=4)
        with self.assertRaises(ValueError):
            pack_frame(0xffff, b'')


class FakeWriter:
    def __init__(self):
        self.data = []
        self.block = asyncio.Event()
        self.block.set()
        self.wrote = asyncio.Event()
        self.closed = False
        self.error = None

    def write(self, data):
        self.data.append(data)
        self.wrote.set()

    async def drain(self):
        await self.block.wait()
        if self.error:
            raise self.error

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


class TransportTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.reader = asyncio.StreamReader()
        self.writer = FakeWriter()
        self.conn = Connection(self.reader, self.writer)
        self.addAsyncCleanup(self.conn.close)

    async def test_cross_stage_read_and_continuous_streams(self):
        key = os.urandom(20)
        cipher = Cipher(ARC4(key), mode=None)
        tx, rx = cipher.encryptor(), cipher.decryptor()
        compressor = zlib.compressobj(wbits=12, memLevel=5)
        wire = pack_frame(1, b'plain') + tx.update(pack_frame(2, b'encrypted'))
        frames = [(9, b'abc' * 2048), (9, b''), (7, os.urandom(32768)), (9, b'a' * 120000)]
        for method, payload in frames:
            encoded = compressor.compress(pack_frame(method, payload))
            wire += tx.update(encoded + compressor.flush(zlib.Z_SYNC_FLUSH))
        # Even the first read can contain bytes from every handshake stage.
        self.reader.feed_data(wire)
        self.reader.feed_eof()
        self.assertEqual(await self.conn.read_frame(), (1, b'plain'))
        self.conn.enable_encryption(key)
        await self.conn.send(1, b'')
        self.assertEqual(rx.update(self.writer.data[0]), pack_frame(1, b''))
        self.assertEqual(await self.conn.read_frame(), (2, b'encrypted'))
        self.conn.enable_compression()
        replies = [(2, b'connected'), (12, b'account'), (11, b'activate')]
        await self.conn.send_batch(replies)
        inflater = zlib.decompressobj(15)
        for packet, expected in zip(self.writer.data[1:], replies, strict=True):
            self.assertEqual(inflater.decompress(rx.update(packet)), pack_frame(*expected))
        for expected in frames:
            self.assertEqual(await self.conn.read_frame(), expected)
        with self.assertRaises(EOFError):
            await self.conn.read_frame()

    async def test_fragmented_compressed_stream(self):
        self.conn.enable_compression()
        remote = zlib.compressobj(wbits=12, memLevel=5)
        frames = [(9, b'data'), (9, b'data'), (7, b''), (2, b'other')]
        plain = b''.join(pack_frame(*f) for f in frames)
        wire = remote.compress(plain) + remote.flush(zlib.Z_SYNC_FLUSH)
        self.assertEqual(wire[0], 0x48)

        async def feed():
            for byte in wire:
                self.reader.feed_data(bytes([byte]))
                await asyncio.sleep(0)
            self.reader.feed_eof()

        task = asyncio.create_task(feed())
        for expected in frames:
            self.assertEqual(await self.conn.read_frame(), expected)
        await task
        with self.assertRaises(EOFError):
            await self.conn.read_frame()

    async def test_headers_and_incomplete_body(self):
        for wire in [b'\x01', struct.pack('<I', 1), struct.pack('<I', 100),
                     pack_frame(7, b'hi')[:-1], struct.pack('<IH', 2, 0x8001)]:
            with self.subTest(wire=wire):
                reader = asyncio.StreamReader()
                reader.feed_data(wire)
                reader.feed_eof()
                conn = Connection(reader, FakeWriter(), max_frame=16)
                with self.assertRaises(ValueError):
                    await conn.read_frame()
                await conn.close()

    async def test_decompression_checks_header_before_body(self):
        conn = Connection(self.reader, self.writer, max_buffer=1024)
        conn.enable_compression()
        remote = zlib.compressobj()
        self.reader.feed_data(remote.compress(pack_frame(9, b'\x00' * 500000)) + remote.flush(zlib.Z_SYNC_FLUSH))
        with self.assertRaisesRegex(ValueError, 'length'):
            await conn.read_frame()
        await conn.close()

    async def test_invalid_stream_and_transitions(self):
        with self.assertRaises(ValueError):
            self.conn.enable_encryption(b'invalid')
        self.conn.enable_compression()
        with self.assertRaises(ValueError):
            self.conn.enable_compression()
        with self.assertRaises(ValueError):
            self.conn.enable_encryption(bytes(20))
        self.reader.feed_data(b'invalid stream')
        with self.assertRaises(ValueError):
            await self.conn.read_frame()

    async def test_atomic_batch_and_order(self):
        with self.assertRaises(ValueError):
            await self.conn.send_batch([(1, b'ok'), (-1, b'bad')])
        self.assertEqual(self.writer.data, [])
        first = [(4, b'a'), (12, b'b'), (11, b'c'), (11, b'd')]
        second = (10, b'e')
        await asyncio.gather(self.conn.send_batch(first), self.conn.send(*second))
        self.assertEqual(self.writer.data, [pack_frame(*f) for f in first + [second]])

    async def test_write_error_reaches_all_callers(self):
        self.writer.error = BrokenPipeError('closed')
        errors = await asyncio.gather(self.conn.send(0, b''), self.conn.send(1, b''), return_exceptions=True)
        self.assertTrue(all(isinstance(e, ConnectionError) for e in errors))
        self.assertTrue(self.writer.closed)
        with self.assertRaises(ConnectionError):
            await self.conn.send(0, b'')

    async def test_bounded_outbox_and_close(self):
        conn = Connection(self.reader, self.writer, queue_limit=2)
        self.writer.block.clear()
        pending = asyncio.create_task(conn.send_batch([(1, b'x'), (2, b'y')]))
        await asyncio.wait_for(self.writer.wrote.wait(), timeout=2)
        with self.assertRaises(ConnectionError):
            await asyncio.wait_for(conn.send(3, b''), timeout=2)
        await conn.close()
        with self.assertRaises(ConnectionError):
            await pending
        self.assertTrue(self.writer.closed)
        await conn.close()

    async def test_byte_limit_across_batches(self):
        conn = Connection(self.reader, self.writer, max_buffer=12)
        self.addAsyncCleanup(conn.close)
        self.writer.block.clear()
        pending = asyncio.create_task(conn.send(1, b'x'))
        await asyncio.wait_for(self.writer.wrote.wait(), timeout=2)
        with self.assertRaises(ConnectionError):
            await asyncio.wait_for(conn.send(2, b''), timeout=2)
        self.writer.block.set()
        await pending
        await conn.send(3, b'abcdef')
        with self.assertRaises(ValueError):
            await conn.send(3, b'abcdefg')

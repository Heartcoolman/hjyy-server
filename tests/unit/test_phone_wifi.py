"""No physical phone or LAN required for these checks."""
import asyncio
import unittest

from scripts.phone_client.display import _zh_converter
from scripts.phone_wifi import bridge, endpoints


class PhoneWifi(unittest.IsolatedAsyncioTestCase):
    def test_restrict_to_a_single_private_subnet(self):
        self.assertEqual(endpoints('192.168.31.2', '192.168.31.3'), ('192.168.31.2', '192.168.31.3'))
        for pair in [('0.0.0.0', '0.0.0.1'), ('127.0.0.1', '127.0.0.2'),
                     ('192.168.1.1', '192.168.2.2'), ('10.0.0.1', '10.0.0.1'),
                     ('10.0.0.1', '10.0.0.255'), ('192.0.2.1', '192.0.2.2')]:
            with self.assertRaises(ValueError):
                endpoints(*pair)

    async def test_only_selected_source_reaches_local_listener(self):
        arrived = []

        async def echo(reader, writer):
            arrived.append(True)
            writer.write(await reader.read(8))
            await writer.drain()
            writer.close()

        async with await asyncio.start_server(echo, '127.0.0.1', 0) as game:
            for allowed in ('127.0.0.2', '127.0.0.1'):
                async def forward(reader, writer):
                    await bridge(reader, writer, allowed, game.sockets[0].getsockname()[1])
                async with await asyncio.start_server(forward, '127.0.0.1', 0) as relay:
                    reader, writer = await asyncio.open_connection(*relay.sockets[0].getsockname())
                    try:
                        if allowed == '127.0.0.1':
                            writer.write(b'local')
                            await writer.drain()
                            self.assertEqual(await asyncio.wait_for(reader.read(5), 2), b'local')
                        self.assertEqual(await asyncio.wait_for(reader.read(), 2), b'')
                    finally:
                        writer.close()
                        await writer.wait_closed()
        self.assertEqual(arrived, [True])

    def test_display_keeps_type_markup_and_invalid_bytes(self):
        convert = _zh_converter({'伺服器': '服务器', '伺服': '伺服', '網': '网', '絡': '络'})
        raw = '#G伺服器 %s #E網絡'
        self.assertEqual(convert(raw), '#G服务器 %s #E网络')
        self.assertEqual(convert(raw.encode()), convert(raw).encode())
        self.assertEqual(convert(b'\xff'), b'\xff')
        self.assertIsNone(convert(None))

    def test_banquet_debug_marker_only_matches_its_new_copy(self):
        from pathlib import Path
        import sqlite3
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch
        from scripts import banquet_trial as trial
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            source = base / 'source.sqlite3'
            with sqlite3.connect(source) as db:
                db.execute('CREATE TABLE checkpoint (revision INTEGER)')
                db.execute('INSERT INTO checkpoint VALUES (465)')
            db.close()
            before = source.read_bytes()
            original = SimpleNamespace(runtime=base, database=source)
            run = base / 'separate'
            run.mkdir()
            copy = SimpleNamespace(runtime=run, database=run / 'data' / 'hjyy.sqlite3')
            world = SimpleNamespace()
            trial.attach(world, original)
            self.assertFalse(hasattr(world, 'banquet_trial'))
            with patch('scripts.serve_lab.lab_config', return_value=(copy, None)):
                self.assertEqual(trial.create(source, 100000), run.name)
            self.assertFalse(source.samefile(copy.database))
            with patch("builtins.print"):
                trial.attach(world, copy)
            self.assertEqual(world.banquet_trial.power, 100000)
            (base / trial.MARKER).write_bytes((run / trial.MARKER).read_bytes())
            with self.assertRaises(ValueError):
                trial.attach(SimpleNamespace(), original)
            self.assertEqual(source.read_bytes(), before)

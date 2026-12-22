"""One dedicated text-only companion for the local --tour lab."""
import asyncio
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives.serialization import load_pem_public_key

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from generated import common_pb2 as pb
from hjyy.protocol.entity_id import IdCodec
from scripts.lab_peer import LAB, heartbeat
from tests.simulator.client import SimulatedClient
from tests.simulator.peer import NOTICES, PeerView
from tests.simulator.protocol import INDEX, read_prop


USER = 'test_tour_helper'
ROLE = '本地信使'
TEXT = '本地问好'
PORT = 19001
PACKETS = NOTICES | {11: pb.AreaMessage}
CHANNELS = {b'personal': '私聊', b'space': '当前频道', b'world': '世界频道'}
HELP = '输入 list 查看附近编号，pm <编号> 私聊，near 发当前频道，quit 退出。'


def check_tour():
    """The other local experiments use this port too. Check before connecting."""
    def lines(*args):
        return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL,
                                       timeout=5).splitlines()

    def files(*args):
        return [line for line in lines('/usr/sbin/lsof', *args, '-Fpn')
                if line.startswith(('p', 'n'))]

    listeners = files('-nP', f'-iTCP:{PORT}', '-sTCP:LISTEN')
    if len(listeners) != 2 or listeners[1] != f'n127.0.0.1:{PORT}':
        raise ValueError('未找到独立的回环实验服')
    pid = str(int(listeners[0].removeprefix('p')))
    cwd = files('-a', '-p', pid, '-d', 'cwd')
    command, = lines('/bin/ps', '-p', pid, '-o', 'args=')
    if cwd != ['p' + pid, 'n' + str(ROOT)] or not command.endswith(
            (f' {ROOT}/scripts/serve_lab.py --tour', ' scripts/serve_lab.py --tour')):
        raise ValueError('需要当前项目的 serve_lab.py --tour')


async def enter(client):
    rows = await client.login(USER)
    if not rows:
        await client.create(ROLE)
        rows = client.avatars
    if len(rows) != 1:
        raise ValueError('测试身份下有多个角色')
    row = rows[0]
    if (row['nickname'] != ROLE or row.get('online') != 0 or row['remove_ts'] != 0
            or row['spaceno'] != 74):
        raise ValueError('测试角色不匹配或已在线')
    await client.enter(row['id'])
    if client.map_no != 74:
        raise ValueError('测试角色不在实验场景')


def targets(view):
    return {guid: wire for guid, (kind, wire) in view.present.items() if kind == b'Avatar'}


def nearby(view):
    numbers = ' '.join(map(str, sorted(targets(view))))
    return '附近可选编号 ' + (numbers or '暂无')


def receive_chat(client, packet, output):
    if (packet.type != pb.AreaMessage.MT_GAME_CLIENT or packet.id != client.entity.id
            or packet.guid != client.entity.guid):
        return
    if packet.method.index == INDEX['chat_rpc_receive_chat_message']:
        data, = read_prop(packet.param)
        channel = CHANNELS.get(data.get('channel'))
        if channel:
            output(('回显 ' if data.get('entity_id') == client.entity.id else '收到 ') + channel)
    elif packet.method.index == INDEX['client_sync']:
        event, data = read_prop(packet.param)
        if event == 900003 and data.get('status') != b'ok':
            output('本次发言未通过')
    elif packet.method.index == INDEX['on_teleport_out']:
        raise ValueError('测试角色离开了实验场景')


async def watch(client, view, output):
    codec = IdCodec('base64')
    while True:
        method, packet = await client.receive(PACKETS)
        if method == 11:
            receive_chat(client, packet, output)
            continue
        before = targets(view) if method in (9, 12) else None
        if method == 12:
            if packet.type != pb.AreaCreateEntityMsg.CT_ENTITY or packet.id == client.entity.id:
                raise ValueError('附近角色信息不一致')
            if packet.name == b'Avatar':
                codec.parse(packet.id)
        view.consume(method, packet)
        if before is not None and before != targets(view):
            output(nearby(view))


async def drive(client, view, reader, output):
    while raw := await reader.readline():
        command = raw.split()
        if command == [b'quit']:
            return
        if command == [b'list']:
            output(nearby(view))
            continue
        if command == [b'near']:
            data = dict(c='space', channel='space', msg=TEXT)
        elif (len(command) == 2 and command[0] == b'pm' and command[1].isdigit()
              and len(command[1]) <= 20):
            target = targets(view).get(int(command[1]))
            if target is None:
                output('目标不在附近可选列表中')
                continue
            data = dict(c='personal', channel='personal', msg=TEXT, to_pid=target)
        else:
            output(HELP)
            continue
        await client.call('chat_send_message', data)


async def run(client, reader, output):
    await enter(client)
    view = PeerView(client.entity.guid)
    output(HELP)
    tasks = [asyncio.create_task(coro) for coro in
             (watch(client, view, output), heartbeat(client), drive(client, view, reader, output))]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except (EOFError, ConnectionError):
        output('连接已断开')
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def main():
    check_tour()
    key = load_pem_public_key((LAB / 'server/keys/public.pem').read_bytes())
    reader = asyncio.StreamReader(limit=256)
    loop = asyncio.get_running_loop()
    pipe, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    try:
        async with SimulatedClient(PORT, key, 'base64') as client:
            await run(client, reader, lambda line: print(line, flush=True))
    finally:
        pipe.close()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, EOFError, ConnectionError):
        pass
    except Exception:
        # A low-level decoder error can include fields from a received packet.
        raise SystemExit('聊天同伴未能继续，请检查本机实验服和专用角色。') from None

"""Run one local companion in the isolated two-player lab. No phone or ADB."""
import asyncio
import json
import math
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives.serialization import load_pem_public_key

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / 'runtime' / 'HJYY-Dev'
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from hjyy.services.tables import Tables
from tests.simulator.client import SimulatedClient
from tests.simulator.peer import NOTICES, PeerView


def check_lab():
    """The single-player lab uses the same port. Refuse it before logging in."""
    def lines(*args):
        return subprocess.check_output(args, text=True).splitlines()
    def files(*options):
        return [r for r in lines('/usr/sbin/lsof', *options, '-Fpn') if r.startswith(('p', 'n'))]
    listeners = files('-nP', '-iTCP:19001', '-sTCP:LISTEN')
    if len(listeners) != 2 or listeners[1] != 'n127.0.0.1:19001':
        raise ValueError('未找到独立本机监听端口')
    pid = str(int(listeners[0].removeprefix('p')))
    cwd = files('-a', '-p', pid, '-d', 'cwd')
    command, = lines('/bin/ps', '-p', pid, '-o', 'args=')
    if (cwd != ['p' + pid, 'n' + str(ROOT)] or not command.endswith(
            (f' {ROOT}/scripts/serve_lab.py --pair', ' scripts/serve_lab.py --pair'))):
        raise ValueError('请先启动本项目的 serve_lab.py --pair')


async def watch(client):
    view = PeerView(client.entity.guid)
    while True:
        result = view.consume(*await client.receive(NOTICES))
        print(json.dumps(result), flush=True)


async def heartbeat(client):
    while True:
        await client.heartbeat()
        await asyncio.sleep(30)


async def drive(client, tables):
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    pipe, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    try:
        async def move(pos, yaw, speed=0.0):
            await client.send(client.movement(*pos, yaw=yaw, speed=speed))
            client.xyz, client.yaw = pos, yaw

        async def go(name, walk=False):
            end, yaw = tables.marker(client.map_no, name)
            if walk:
                start = client.xyz
                angle = math.atan2(end[0]-start[0], end[2]-start[2])
                count = max(1, math.ceil(math.dist(start, end)/0.25))
                for step in range(1, count+1):
                    pos = tuple(x+(y-x)*step/count for x, y in zip(start, end))
                    await move(pos, angle, 2.5)
                    await asyncio.sleep(0.1)
            await move(end, yaw)
        await go('side')
        print('输入 meet、side、far、walk、turn、stop 或 quit。', flush=True)
        while line := await reader.readline():
            command = line.decode().strip()
            if command == 'quit':
                return
            if command in ('meet', 'side', 'far', 'home'):
                await go(command)
            elif command == 'walk':
                side, _ = tables.marker(client.map_no, 'side')
                await go('meet' if math.dist(client.xyz, side) < 0.5 else 'side', True)
            elif command == 'turn':
                await move(client.xyz, math.remainder(client.yaw + math.pi, math.tau))
            elif command == 'stop':
                await move(client.xyz, client.yaw)
            else:
                print('未知命令', flush=True)
                continue
            print(command, client.xyz, round(client.yaw, 3), flush=True)
    finally:
        pipe.close()


async def main():
    check_lab()
    key = load_pem_public_key((LAB / 'server/keys/public.pem').read_bytes())
    async with SimulatedClient(19001, key, 'base64') as client:
        rows = await client.login('test_user_002')
        role, = [r for r in rows if r['school'] == 3 and r['body_type'] == 0]
        await client.enter(role['id'])
        if client.map_no != 74:
            raise ValueError('测试角色不在实验地图')
        print('云梦测试角色进场', client.entity.guid, flush=True)
        async with asyncio.TaskGroup() as group:
            reading = group.create_task(watch(client))
            ping = group.create_task(heartbeat(client))
            await drive(client, Tables.load())
            reading.cancel()
            ping.cancel()


if __name__ == '__main__':
    asyncio.run(main())

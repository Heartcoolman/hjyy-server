"""Opt-in home Wi-Fi entry to an isolated catalog run. No GM or USB forwarding."""
import argparse
import asyncio
from dataclasses import replace
from ipaddress import IPv4Address, IPv4Network
import os
from pathlib import Path
import signal
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.serve_lab import LAB, Server, lab_config, local_pair

PORT = 19001
PRIVATE = tuple(map(IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))


def endpoints(host, phone):
    local, peer = IPv4Address(host), IPv4Address(phone)
    subnet = IPv4Network((local, 24), strict=False)
    if (not any(local in net for net in PRIVATE) or peer not in subnet or local == peer
            or any(ip in (subnet.network_address, subnet.broadcast_address) for ip in (local, peer))):
        raise ValueError('需要同一家庭 /24 网段内不同的两台设备地址')
    return str(local), str(peer)


async def transfer(reader, writer):
    while block := await reader.read(65536):
        writer.write(block)
        await writer.drain()


async def bridge(reader, writer, peer, port):
    remote = None
    tasks = []
    try:
        if writer.get_extra_info('peername')[0] != peer:
            return
        source, remote = await asyncio.open_connection('127.0.0.1', port)
        tasks = [asyncio.create_task(transfer(reader, remote)),
                 asyncio.create_task(transfer(source, writer))]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except OSError:
        pass
    finally:
        writer.close()
        if remote:
            remote.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def run(host, phone, resume):
    host, peer = endpoints(host, phone)
    os.umask(0o077)
    cfg, keys = lab_config(LAB, False, catalog_fresh=not resume, catalog_resume=resume)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    # Never forward to a pre-existing game server or an arbitrary user-supplied port.
    async with Server(replace(cfg, port=0), local_pair(keys)) as app:
        if resume:
            from scripts.banquet_trial import attach
            attach(app.world, cfg)
        async def accept(reader, writer):
            await bridge(reader, writer, peer, app.port)
        async with await asyncio.start_server(accept, host, PORT) as listener:
            print(f'{cfg.runtime.name} ready {host}:{PORT} phone={peer}', flush=True)
            await stop.wait()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--phone', required=True)
    parser.add_argument('--resume')
    args = parser.parse_args()
    asyncio.run(run(args.host, args.phone, args.resume))

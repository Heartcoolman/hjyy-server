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
from scripts.serve_lab import (Console, GmServer, GmService, LAB, ROOT, Server, add_trial_options,
                               lab_config, local_pair, trial_options, trial_settings)

PORT = 19001
PRIVATE = tuple(map(IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))


def endpoints(host, phone=None):
    local = IPv4Address(host)
    subnet = IPv4Network((local, 24), strict=False)
    if (not any(local in net for net in PRIVATE)
            or local in (subnet.network_address, subnet.broadcast_address)):
        raise ValueError('需要家庭私网 /24 网段内的有效本机地址')
    if phone is None:
        return str(local), str(subnet)
    peer = IPv4Address(phone)
    if (peer not in subnet or local == peer
            or peer in (subnet.network_address, subnet.broadcast_address)):
        raise ValueError('需要同一家庭 /24 网段内不同的两台设备地址')
    return str(local), str(peer)


def _allowed_source(source_ip, peer):
    if '/' not in peer:
        return source_ip == peer
    try:
        addr = IPv4Address(source_ip)
        net = IPv4Network(peer)
    except ValueError:
        return False
    return addr in net and addr not in (net.network_address, net.broadcast_address)


async def transfer(reader, writer):
    while block := await reader.read(65536):
        writer.write(block)
        await writer.drain()


async def bridge(reader, writer, peer, port):
    remote = None
    tasks = []
    try:
        if not _allowed_source(writer.get_extra_info('peername')[0], peer):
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


async def run(host, phone, resume, gm_port=None, **options):
    if gm_port is not None and not 1 <= gm_port <= 65535:
        raise ValueError('GM 端口范围 1 至 65535')
    host, peer = endpoints(host, phone)
    os.umask(0o077)
    cfg, keys = lab_config(LAB, False, catalog_fresh=not resume, catalog_resume=resume, **options)
    print('开服配置', trial_settings(cfg), flush=True)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    # Never forward to a pre-existing game server or an arbitrary user-supplied port.
    async with Server(replace(cfg, port=0), local_pair(keys)) as app:
        if resume:
            from scripts.banquet_trial import attach
            attach(app.world, cfg)
        gm = None
        if gm_port is not None:
            console = Console(app.world, test_balances=True, chat_controls=True, test_settlement=True)
            mode_tag = 'catalog-resume' if resume else 'catalog-fresh'
            service = GmService(app=app, console=console, mode=mode_tag, repo_root=ROOT)
            gm = await GmServer(service, port=gm_port).start()
            print('Web GM 后台已启动（仅本机回环）：', gm.url, flush=True)
        try:
            async def accept(reader, writer):
                await bridge(reader, writer, peer, app.port)
            async with await asyncio.start_server(accept, host, PORT) as listener:
                label = f'subnet={peer}' if phone is None else f'phone={peer}'
                print(f'{cfg.runtime.name} ready {host}:{PORT} {label}', flush=True)
                await stop.wait()
        finally:
            if gm is not None:
                await gm.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--phone')
    source.add_argument('--allow-subnet', action='store_true', help='允许同一家庭 /24 网段内的设备接入')
    parser.add_argument('--resume')
    parser.add_argument('--gm-port', type=int, help='可选：仅在本机回环开启 Web GM 后台')
    add_trial_options(parser)
    args = parser.parse_args()
    asyncio.run(run(args.host, None if args.allow_subnet else args.phone, args.resume, args.gm_port,
                    **trial_options(args)))

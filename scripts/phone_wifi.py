"""Private /24 entry to an isolated catalog run. Optional GM stays on loopback."""
import argparse
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from ipaddress import IPv4Address, IPv4Network
import os
from pathlib import Path
import re
import signal
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.serve_lab import (Console, GmServer, GmService, LAB, ROOT, Server, add_trial_options,
                               lab_config, local_pair, trial_options, trial_settings)

PORT = 19001
# RFC 1918 private networks, excluding other non-routable ranges.
PRIVATE = (IPv4Network('10.0.0.0/8'), IPv4Network('172.16.0.0/12'), IPv4Network((0xC0A80000, 16)))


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


def _private_subnet(value):
    net = IPv4Network(value)
    if net.prefixlen != 24 or not any(net.subnet_of(block) for block in PRIVATE):
        raise ValueError('仅支持家庭私网 /24 网段')
    return net


def _allowed_source(source_ip, peer):
    try:
        addr = IPv4Address(source_ip)
        if '/' not in peer:
            # The relay is also exercised entirely on loopback in tests.
            return addr == IPv4Address(peer) and (addr.is_loopback or endpoints(peer)[0] == peer)
        net = _private_subnet(peer)
    except ValueError:
        return False
    return addr in net and addr not in (net.network_address, net.broadcast_address)


def local_ipv4():
    """Read the local interface list only. No route probes, DNS or outbound sockets."""
    if sys.platform.startswith('linux'):
        output = subprocess.check_output(['ip', '-o', '-4', 'addr', 'show', 'up'], text=True)
        for line in output.splitlines():
            fields = line.split()
            if len(fields) >= 4 and fields[2] == 'inet':
                yield fields[3].split('/')[0]
    else:
        output = subprocess.check_output(['/sbin/ifconfig', '-a'], text=True)
        # On macOS status follows the IPv4 lines. Read the entire interface
        # before accepting addresses, including aliases on active interfaces.
        for block in re.split(r'\n(?=\S)', output):
            flags = block.partition('<')[2].partition('>')[0].split(',')
            if 'UP' not in flags or 'status: inactive' in block:
                continue
            for line in block.splitlines():
                if line.strip().startswith('inet '):
                    yield line.split()[1]


def listeners(host, phone=None, subnet=None):
    hosts = [host] if isinstance(host, str) else list(host or ())
    if not hosts and not subnet:
        raise ValueError('请指定 --host 或 --subnet')
    net = _private_subnet(subnet if subnet else endpoints(hosts[0])[1])
    addresses = {}
    for value in hosts:
        local, _ = endpoints(value)
        if IPv4Address(local) not in net:
            raise ValueError('所有监听地址必须在同一家庭 /24 网段内')
        addresses[local] = None
    if subnet or (phone is None and len(hosts) == 1):
        try:
            for local in local_ipv4():
                if _allowed_source(local, str(net)):
                    addresses[local] = None
        except (OSError, subprocess.CalledProcessError) as exc:
            if not hosts:
                raise ValueError('本机网卡枚举失败，请显式指定 --host') from exc
            print('本机网卡枚举失败，仅监听指定地址', file=sys.stderr)
    if not addresses:
        raise ValueError('指定的私网 /24 网段没有有效本机地址')
    _, peer = endpoints(next(iter(addresses)), phone)
    if peer in addresses:
        raise ValueError('手机地址不能与监听地址相同')
    return tuple(addresses), peer


@asynccontextmanager
async def bind_all(accept, addresses):
    """Open the validated endpoints together. A bind failure closes all earlier sockets."""
    async with AsyncExitStack() as stack:
        bound = []
        for address in addresses:
            local, _ = endpoints(address)
            listener = await asyncio.start_server(accept, local, PORT, start_serving=False)
            bound.append(await stack.enter_async_context(listener))
        for listener in bound:
            await listener.start_serving()
        yield [sock.getsockname() for listener in bound for sock in listener.sockets]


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


async def run(host, phone, resume, gm_port=None, *, subnet=None, **options):
    if gm_port is not None and not 1 <= gm_port <= 65535:
        raise ValueError('GM 端口范围 1 至 65535')
    addresses, peer = listeners(host, phone, subnet)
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
            async with bind_all(accept, addresses) as bound:
                label = f'subnet={peer}' if phone is None else f'phone={peer}'
                for ip, port in bound:
                    print(f'{cfg.runtime.name} ready {ip}:{port} {label}', flush=True)
                await stop.wait()
        finally:
            if gm is not None:
                await gm.close()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', action='append', help='本机私网地址，可重复指定')
    parser.add_argument('--subnet', help='自动监听此私网 /24 的所有本机地址，默认允许同网段来源')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--phone')
    source.add_argument('--allow-subnet', action='store_true', help='允许同一私网 /24，单个 --host 自动补齐同网段网卡')
    parser.add_argument('--resume')
    parser.add_argument('--gm-port', type=int, help='可选：仅在本机回环开启 Web GM 后台')
    add_trial_options(parser)
    args = parser.parse_args(argv)
    if args.subnet and args.host:
        parser.error('--subnet 和 --host 请选择一种监听方式')
    if not args.subnet and not (args.host and (args.phone or args.allow_subnet)):
        parser.error('请指定 --subnet 或使用 --host 搭配 --phone / --allow-subnet')
    return args


if __name__ == '__main__':
    args = parse_args()
    asyncio.run(run(args.host, args.phone, args.resume, args.gm_port, subnet=args.subnet,
                    **trial_options(args)))

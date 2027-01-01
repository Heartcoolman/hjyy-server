"""Create two private, cold-boot AVDs from the stopped lab device on macOS."""
import argparse
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import tempfile

LAB = Path(__file__).resolve().parents[1] / 'runtime' / 'HJYY-Dev'
SOURCE = 'HJYY-Dev'
NAMES = ('HJYY-A', 'HJYY-B')
RPC_NAMES = ('HJYY-RpcA', 'HJYY-RpcB')
DISKS = ('cache.img', 'encryptionkey.img', 'userdata-qemu.img')
PROFILE_SHA = 'ca89157c2922dd968749eefbef7e48594772e52475d740ea8fafee020112bcd1'


def verify_disks(device):
    """A qcow2 backing path must stay inside its own AVD, even after a move."""
    for raw in DISKS:
        base, overlay = device / raw, device / (raw + '.qcow2')
        for file in base, overlay:
            if (file.is_symlink() or not file.is_file() or file.stat().st_size == 0
                    or file.stat().st_nlink != 1):
                raise ValueError(f'数据盘不完整或路径异常 {file.name}')
        with overlay.open('rb') as fp:
            header = fp.read(20)
            if len(header) < 20:
                raise ValueError(f'不完整的数据盘头 {overlay.name}')
            magic, version, offset, size = struct.unpack('>4sIQI', header)
            if magic != b'QFI\xfb' or version not in (2, 3) or size != len(raw):
                raise ValueError(f'不支持的数据盘格式 {overlay.name}')
            fp.seek(offset)
            if fp.read(size) != raw.encode('ascii'):
                raise ValueError(f'磁盘引用不在本机副本内 {overlay.name}')


def verify_avd(device, name):
    if device.resolve() != device or name not in (SOURCE, *NAMES, *RPC_NAMES):
        raise ValueError('模拟器路径异常')
    for marker in ('bootcompleted.ini', 'version_num.cache'):
        file = device / marker
        if file.is_symlink() or not file.is_file():
            raise ValueError(f'缺少已启动模拟器的标记 {marker}')
    if not (device / 'version_num.cache').read_text().strip().isdigit():
        raise ValueError('模拟器版本标记无效')
    config = device / 'config.ini'
    if config.is_symlink():
        raise ValueError('模拟器配置路径异常')
    entries = config.read_text().splitlines()
    for key, expected in [('avd.id', name), ('avd.name', name), ('disk.dataPartition.path', '<temp>')]:
        if [s for s in entries if s.startswith(key + '=')] != [f'{key}={expected}']:
            raise ValueError(f'模拟器配置异常 {key}')
    verify_disks(device)


def stopped(device):
    if (device / 'hardware-qemu.ini.lock').exists():
        raise ValueError('请先关闭原模拟器')
    files = [p for p in device.glob('*.img*')]
    probe = subprocess.run(['/usr/sbin/lsof', '-t', *files], capture_output=True)
    if probe.returncode != 1 or probe.stdout or probe.stderr:
        raise ValueError('数据盘可能正在使用，已停止复制')
    return [(p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(files)]


def prepare(lab, *, rpc=False):
    origin = lab / 'avd' / (SOURCE + '.avd')
    dest = lab / ('rpc-avds' if rpc else 'm1c-avds')
    if dest.is_symlink() or dest.exists():
        raise FileExistsError('双人环境已存在，保留原文件。')
    verify_avd(origin, SOURCE)
    before = stopped(origin)
    profile = (lab / 'offline.sb').read_bytes()
    if hashlib.sha256(profile).hexdigest() != PROFILE_SHA:
        raise ValueError('离线沙箱配置不符')
    config = (origin / 'config.ini').read_text()
    if str(lab) in config:
        raise ValueError('原模拟器配置异常')
    # No snapshots, lock files or generated paths from the source AVD.
    with tempfile.TemporaryDirectory(dir=lab) as tmp:
        root = Path(tmp) / dest.name
        root.mkdir()
        for port in ((5584, 5586) if rpc else (5582,)):
            path = f'offline-{port}.sb' if rpc else 'offline-b.sb'
            (root / path).write_bytes(
                profile.replace(b'localhost:5580', f'localhost:{port}'.encode())
                       .replace(b'localhost:5581', f'localhost:{port+1}'.encode()))
        if rpc:
            # MiscService.query_player_info:72 reads config.client.HTTP_REDIS.
            # Only this new pair gets the alternate configuration at launch.
            original = (lab / 'client/dev_scripts/net_config.py').read_bytes()
            (root / 'net_config.py').write_bytes(
                original + b'\nfrom config import client as _lab_config\n'
                b'_lab_config.HTTP_REDIS = False\n_dev_log(_base, "offline profile RPC enabled")\n')
        for name in (RPC_NAMES if rpc else NAMES):
            device = root / (name + '.avd')
            device.mkdir()
            (root / (name + '.ini')).write_text(
                'avd.ini.encoding=UTF-8\npath=' + str(dest / device.name) + '\ntarget=android-35\n')
            (device / 'config.ini').write_text(config.replace(SOURCE, name))
            # cp -c requests a copy-on-write clone on APFS. Never use hard links.
            # Preserve the cold-boot markers. Without them this emulator build
            # may initialize a fresh userdata overlay before Android starts.
            files = [origin / f for f in ('AVD.conf', 'version_num.cache', 'bootcompleted.ini')]
            for file in [*files, *sorted(origin.glob('*.img*'))]:
                if file.is_symlink() or not file.is_file():
                    raise ValueError('模拟器文件路径异常')
                target = device / file.name
                subprocess.run(['/bin/cp', '-c', file, target], check=True)
                if file.samefile(target) or file.stat().st_size != target.stat().st_size:
                    raise ValueError('模拟器副本不独立或数据不完整')
            verify_avd(device, name)
        if stopped(origin) != before:
            raise ValueError('原数据盘发生变化，已取消复制')
        root.rename(dest)
    return dest


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', choices=NAMES + RPC_NAMES, help='只读核对离线副本')
    mode.add_argument('--rpc', action='store_true', help='新建资料查询走游戏服的专用测试副本')
    option = parser.parse_args()
    try:
        if option.check:
            folder = 'rpc-avds' if option.check in RPC_NAMES else 'm1c-avds'
            verify_avd(LAB / folder / (option.check + '.avd'), option.check)
        else:
            print('两份离线测试盘已就绪', prepare(LAB, rpc=option.rpc))
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f'{exc}\n')

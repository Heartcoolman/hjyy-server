#!/bin/bash
# Only for the local lab AVDs. Never select an attached phone.
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd -P)
state_dir=runtime
lab="$root/$state_dir/HJYY-Dev"
export ANDROID_HOME="$HOME/Library/Android/sdk"
export ANDROID_SDK_ROOT="$ANDROID_HOME" ANDROID_EMULATOR_USE_SYSTEM_LIBS=1
export ANDROID_AVD_HOME="$lab/avd" ANDROID_EMULATOR_HOME="$lab/emulator-home" ANDROID_USER_HOME="$lab/android-home"
unset ADB_SERVER_SOCKET ANDROID_ADB_SERVER_ADDRESS ANDROID_ADB_SERVER_PORT ANDROID_SERIAL
fail() { printf '%s\n' "$1" >&2; exit 1; }
usage='请指定 boot、boot-window、check、bridge、play 或 unbridge。双人环境加 a 或 b，资料查询测试副本加 rpc-a 或 rpc-b。'
[[ $# == 1 || $# == 2 ]] || fail "$usage"
device=HJYY-Dev
port=5580
profile="$lab/offline.sb"
digest=ca89157c2922dd968749eefbef7e48594772e52475d740ea8fafee020112bcd1
cores=4
memory=4096
if [[ $# == 2 ]]; then
    export ANDROID_AVD_HOME="$lab/m1c-avds"
    cores=3
    case "$2" in
        a) device=HJYY-A ;;
        b) device=HJYY-B
           port=5582
           profile="$ANDROID_AVD_HOME/offline-b.sb"
           digest=96ef9def89521c4a4141f2fba4042092628af666faada02c0d48de5b4ad99660 ;;
        rpc-a|rpc-b)
           export ANDROID_AVD_HOME="$lab/rpc-avds"
           memory=2560
           cores=2
           if [[ $2 == rpc-a ]]; then
               device=HJYY-RpcA
               port=5584
               digest=5a27f83d6ea5fbfd34f1ed3bcbb65a141332475ae42708d53a86f35068ae6e12
           else
               device=HJYY-RpcB
               port=5586
               digest=1906bbe7545ca065cc7f27d2f57b890a5af7844eff18ebae75652e06b2597e2d
           fi
           profile="$ANDROID_AVD_HOME/offline-$port.sb" ;;
        *) fail "$usage" ;;
    esac
fi
local_adb() { "$ANDROID_HOME/platform-tools/adb" -s "emulator-$port" "$@"; }
guest() { local_adb shell -T "$@"; }
# Read the guest address only for operations that validate its local route.
if [[ $1 == check || $1 == bridge || $1 == play ]]; then
    address=$(python3 -B - "$lab/client/dev_server.json" <<'PYHOST'
from ipaddress import IPv4Address, IPv4Network
import json, sys
with open(sys.argv[1], encoding='utf8') as stream:
    host = IPv4Address(json.load(stream)['host'])
if host not in IPv4Network((0xC0A80000, 16)) or host.packed[-1] in (0, 255):
    sys.exit('模拟器内部地址不符。')
print(host)
PYHOST
)
fi
appdir=/sdcard/Android/data/com.hjyy.clx/files
identity() {
    [[ $(guest getprop ro.boot.qemu.avd_name) == "$device" ]] || fail "设备不是 ${device}。"
    [[ $(guest getprop ro.kernel.qemu) == 1 ]] || fail '设备不是模拟器。'
}
check_network() {
    identity
    [[ $(guest getprop sys.boot_completed) == 1 ]] || fail '安卓尚未启动完成。'
    [[ $(guest settings get global airplane_mode_on) == 1 ]] || fail '飞行模式未开启。'
    guest dumpsys connectivity | grep -F 'Active default network: none' || fail '系统存在默认网络或无法查询网络。'
    local routes interfaces
    routes=$(guest 'ip -4 route && ip -6 route') || fail '无法读取路由。'
    [[ -z $routes ]] || fail '存在网络路由。'
    interfaces=$(guest ip -br address) || fail '无法读取网卡。'
    awk '$1=="eth0" && $2=="DOWN" {eth=1} $1=="wlan0" && $2=="DOWN" {wifi=1}
        $1!="lo" && $1!="dummy0" && $2!="DOWN" {bad=1} END {exit !(eth && wifi && !bad)}' <<< "$interfaces" || fail '外部网卡状态异常。'
}
check_avd() {
    check_network
    guest dumpsys SurfaceFlinger | tr ' ' '\n' | grep -Fx GL_KHR_texture_compression_astc_ldr || fail '缺少 ASTC 支持。'
    [[ $(guest cat "$appdir/LocalData/Patch/patchversion") == 63.1.1.79 ]] || fail '未找到预期的资源版本。'
    guest cat "$appdir/LocalData/Patch/patch_info_android.txt" | python3 -B -c '
import json, sys
version = json.load(sys.stdin)["version"]
print("patchversion 为 63.1.1.79，补丁信息文件中的版本为", version)
if version != "63.1.1.79":
    print("两处版本记录不一致。请单独核对登录页显示的版本。", file=sys.stderr)
'
}
check_client() {
    local name expected actual
    python3 -B - "$lab/client/dev_server.json" "$address" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf8") as f:
    config = json.load(f)
if (config["host"] != sys.argv[2] or config["port"] != 19001
        or config["server_id"] != 1001 or config["auto_login"] is not False):
    sys.exit("开发服配置不是预期的本机地址或手动登录模式。")
PY
    for name in dev_server.json dev_scripts/{login_sdk_sa,net_config,serverlist_manager}.py; do
        expected=$(shasum -a 256 "$lab/client/$name" | awk '{print $1}') || fail "无法读取本机 $name"
        actual=$(guest sha256sum "$appdir/$name" | awk '{print $1}') || fail "无法读取模拟器 $name"
        if [[ $device == HJYY-Rpc[AB] && $name == dev_scripts/net_config.py ]]; then
            local alt="$ANDROID_AVD_HOME/net_config.py"
            local checksum=8fb338a75194142c963d4049a0abe5c22786f6e7ba20ff7f66ba7d51057999e6
            printf '%s  %s\n' "$checksum" "$alt" | shasum -a 256 -c - || fail '测试配置校验失败。'
            if [[ $actual == "$expected" ]]; then
                local_adb push "$alt" "$appdir/$name"
                actual=$(guest sha256sum "$appdir/$name" | awk '{print $1}')
            fi
            expected=$checksum
        fi
        [[ $expected =~ ^[0-9a-f]{64}$ && $actual == "$expected" ]] || fail "模拟器与本机的 $name 不一致。"
    done
}
check_listener() {
    local listeners pid command resume_dir isolated=0
    listeners=$(/usr/sbin/lsof -nP -iTCP:19001 -sTCP:LISTEN -Fpn) || fail '隔离服务端未启动。'
    [[ $(grep '^n' <<< "$listeners") == n127.0.0.1:19001 ]] || fail '监听地址不符。'
    pid=$(sed -n 's/^p//p' <<< "$listeners")
    [[ $pid =~ ^[0-9]+$ ]] || fail '无法确认隔离服务端进程。'
    command=$(ps -p "$pid" -o args=) || fail '无法查询服务端进程。'
    if [[ $device == HJYY-Dev ]]; then
        [[ $command == *" $lab/serve.py" || $command == *" $state_dir/HJYY-Dev/serve.py" ||
           $command == *" $root/scripts/serve_lab.py" || $command == *" scripts/serve_lab.py" ]] || fail '端口未由指定的实验服进程监听。'
    else
        # Recognize only the isolated launch forms. Keep the resume marker and cwd checks below.
        local gm_args='^(--catalog-(copy|fresh)|--catalog-resume catalog-(copy|fresh)-[a-z0-9_]{8})( --gm-port [0-9]{1,5})?$'
        if [[ $command == *" $root/scripts/serve_gm.py --live "* || $command == *" scripts/serve_gm.py --live "* ]]; then
            [[ ${command##*serve_gm.py --live } =~ $gm_args ]] || fail '请明确指定 Web GM 隔离副本模式。'
            command=" scripts/serve_lab.py ${BASH_REMATCH[1]}"
        elif [[ $command == *" $root/scripts/serve_lab.py --catalog-"* || $command == *" scripts/serve_lab.py --catalog-"* ]]; then
            [[ ${command##*serve_lab.py } =~ $gm_args ]] || fail '隔离副本参数不符。'
            command=" scripts/serve_lab.py ${BASH_REMATCH[1]}"
        fi
        if [[ $command == *" $root/scripts/serve_lab.py --catalog-resume "* ||
              $command == *" scripts/serve_lab.py --catalog-resume "* ]]; then
            resume_dir=${command##* }
            [[ $resume_dir =~ ^catalog-(copy|fresh)-[a-z0-9_]{8}$ &&
               $command == *" --catalog-resume $resume_dir" && ! -L $lab/$resume_dir &&
               -f $lab/$resume_dir/.lab-session && ! -L $lab/$resume_dir/.lab-session &&
               $(cat "$lab/$resume_dir/.lab-session") == "$resume_dir" ]] || fail '隔离副本的标记不符。'
            isolated=1
        fi
        [[ $command == *" $root/scripts/serve_lab.py --pair" || $command == *" scripts/serve_lab.py --pair" ||
           $command == *" $root/scripts/serve_lab.py --travel" || $command == *" scripts/serve_lab.py --travel" ||
           $command == *" $root/scripts/serve_lab.py --tour" || $command == *" scripts/serve_lab.py --tour" ||
           $command == *" $root/scripts/serve_lab.py --catalog" || $command == *" scripts/serve_lab.py --catalog" ||
           $command == *" $root/scripts/serve_lab.py --catalog-copy" || $command == *" scripts/serve_lab.py --catalog-copy" ||
           $command == *" $root/scripts/serve_lab.py --catalog-fresh" || $command == *" scripts/serve_lab.py --catalog-fresh" ||
           $isolated == 1 || $command == *" -B -m tests.visit_timeout_lab" ]] || fail '请启动双人、定位、综合或数据核对实验服。'
    fi
    [[ $(/usr/sbin/lsof -a -p "$pid" -d cwd -Fn | sed -n 's/^n//p') == "$root" ]] || fail '服务端工作目录不符。'
}
check_mapping() {
    current=$(local_adb reverse --list)
    if [[ -n $current && ! $current =~ ^[^[:space:]]+[[:space:]]tcp:19001[[:space:]]tcp:19001$ ]]; then
        fail '存在其他端口映射，未改动。'
    fi
}
check_local_address() {
    local ip route
    ip=$(guest ip -4 -br addr show dev dummy0 | awk '{for(i=3;i<=NF;i++) print $i}')
    [[ $ip == "$address/32" ]] || fail '模拟器内部地址不符。'
    route=$(guest ip -4 route get "$address") || fail '无法查询本机路由。'
    [[ $route == "local $address dev lo table local "* ]] || fail '目标未经过安卓回环网卡。'
    printf '%s\n' "$route"
}
restore_adbd() {
    local_adb wait-for-device
    identity
    if [[ $(guest id -u) == 0 ]]; then
        local_adb unroot
        local_adb wait-for-device
        identity
    fi
    [[ $(guest id -u) == 2000 ]] || fail '安卓调试服务未恢复普通权限。'
}
prepare_address() {
    [[ $(guest id -u) == 2000 ]] || fail '请先恢复普通调试权限。'
    local ip
    ip=$(guest ip -4 -br addr show dev dummy0) || fail '无法检查模拟器虚拟网卡。'
    if [[ -z $ip ]]; then
        [[ $(guest getprop ro.debuggable) == 1 ]] || fail '需要可调试的安卓模拟器。'
        [[ -z $(guest pidof com.hjyy.clx || true) ]] || fail '请先退出游戏，再恢复本机地址。'
        # Android discards this host-only address on reboot. Never add a gateway.
        trap restore_adbd EXIT
        local_adb root
        local_adb wait-for-device
        check_network
        [[ $(guest id -u) == 0 ]] || fail '模拟器不支持临时管理权限。'
        guest ip -d link show dev dummy0 | grep -E '^[[:space:]]+dummy([[:space:]]|$)' >/dev/null || fail 'dummy0 并非虚拟网卡。'
        guest ip -4 addr add "$address/32" dev dummy0
        restore_adbd
        trap - EXIT
        check_network
    fi
    check_local_address
}
case "$1" in
    boot|boot-window)
        cd "$lab"
        folder="$ANDROID_AVD_HOME/$device.avd"
        grep -Fxq "path=$folder" "$ANDROID_AVD_HOME/$device.ini" || fail '模拟器路径不符。'
        [[ -s $folder/userdata-qemu.img.qcow2 && ! -L $folder ]] || fail '找不到已导入的数据盘。'
        [[ ! -e $folder/hardware-qemu.ini.lock ]] || fail '模拟器正在使用中。'
        if [[ $device != HJYY-Dev ]]; then
            python3 -B "$root/scripts/prepare_pair.py" --check "$device"
        fi
        if /usr/sbin/lsof -nP -iTCP:"$port-$((port+1))" -sTCP:LISTEN >/dev/null; then
            fail '模拟器端口已占用。'
        fi
        printf '%s  %s\n' "$digest" "$profile" | shasum -a 256 -c - || fail '离线沙箱配置不符。'
        display_args=(-gpu host)
        if [[ $1 == boot ]]; then display_args+=(-no-window); fi
        exec /usr/bin/sandbox-exec -f "$profile" "$ANDROID_HOME/emulator/emulator" \
            -avd "$device" -port "$port" "${display_args[@]}" -no-snapshot -no-audio -no-metrics \
            -crash-report-mode disabled \
            -no-boot-anim -no-sim -camera-back none -camera-front none -dns-server 127.0.0.1 \
            -no-passive-gps -no-location-ui -feature Vulkan,GuestAngle,VulkanAstcLdrEmulation \
            -memory "$memory" -cores "$cores" > "logs/vulkan-$device-$(date +%Y%m%d-%H%M%S).log" 2>&1 ;;
    check)
        check_avd
        if [[ -n $(guest ip -4 -br addr show dev dummy0) ]]; then
            check_local_address
        else
            echo '尚未设置模拟器内部地址，请在启动游戏前执行 bridge。'
        fi
        check_mapping
        echo "$current" ;;
    bridge)
        check_avd
        check_listener
        check_mapping
        prepare_address
        check_listener
        check_mapping
        if [[ -z $current ]]; then
            local_adb reverse --no-rebind tcp:19001 tcp:19001
        fi
        check_mapping
        [[ -n $current ]] || fail '端口映射失败。'
        echo "$current" ;;
    unbridge)
        identity
        [[ -z $(guest pidof com.hjyy.clx || true) ]] || fail '请先退出游戏。'
        check_mapping
        if [[ -n $current ]]; then
            local_adb reverse --remove tcp:19001
        fi
        check_mapping
        [[ -z $current ]] || fail '端口映射未移除。' ;;
    play)
        check_avd
        [[ $(guest id -u) == 2000 ]] || fail '安卓调试服务未恢复普通权限。'
        check_local_address
        check_listener
        check_mapping
        [[ -n $current ]] || fail '请先执行 bridge，恢复本机端口映射。'
        [[ -z $(guest pidof com.hjyy.clx || true) ]] || fail '游戏已经启动，保留当前进度。'
        check_client
        guest am start -W -n com.hjyy.clx/com.netease.game.MessiahNativeActivity ;;
    *) fail "$usage" ;;
esac

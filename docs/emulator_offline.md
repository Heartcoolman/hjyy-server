# HJYY-Dev 安卓模拟器离线实测

本页保留 M0 的首次验证记录。当前的 NPC、等级、生命值与离线缺口清单请看 [M1 实测](m1_framework.md)。复测 M1 时，第二个终端使用 `python3 -B scripts/serve_lab.py`。它使用另一份数据库。

2026 年 12 月 22 日，在 Mac 上的 Android 15 模拟器中，台服开发包已通过本地服务端登录、创角、选角、加载玄沙舵、步行和重登。物理手机没有接入。以下坐标是游戏小地图读数，与服务端使用的三维坐标不同。

## 画面与存档

| 操作 | 画面记录 |
|---|---|
| test_user_001 创建华山「司空渙兵」 | [捏脸](../runtime/HJYY-Dev/shots/60-face.png) · [重登预览](../runtime/HJYY-Dev/shots/75-relogin-preview.png) |
| 华山从（566，394）移动到（574，407） | [站立](../runtime/HJYY-Dev/shots/79-clean-standing.png) · [步行后](../runtime/HJYY-Dev/shots/81-clean-walk2.png) · [两端重启后](../runtime/HJYY-Dev/shots/82-after-reboot.png) |
| test_user_002 保留「少侠002」，另建云梦「霜落妙珍」 | [选择门派](../runtime/HJYY-Dev/shots/85-new-school.png) · [捏脸](../runtime/HJYY-Dev/shots/86-cloud-face.png) · [进场](../runtime/HJYY-Dev/shots/89-cloud-standing.png) |
| 同一账号切换两个角色预览 | [云梦](../runtime/HJYY-Dev/shots/93-two-roles.png) · [华山](../runtime/HJYY-Dev/shots/94-first-preview.png) · [再次选角](../runtime/HJYY-Dev/shots/97-final-roles.png) |
| 云梦在（570，398）重登，继续走到（574，404） | [上次移动](../runtime/HJYY-Dev/shots/91-cloud-walk.png) · [重登](../runtime/HJYY-Dev/shots/98-final-return.png) · [再次步行](../runtime/HJYY-Dev/shots/99-final-walk.png) |

华山角色在模拟器和服务端同时冷启动后，服务端存档的 x、z 与朝向保持一致，高度差小于 0.000004。可对照[重启前](../runtime/HJYY-Dev/checks/entry-probe/pre-reboot-avatars.json)和[重启后](../runtime/HJYY-Dev/checks/entry-probe/post-reboot-avatars.json)。云梦无需临时诊断脚本即可从新增角色一路进入场景。再次行走后，保持在线时实验库的 x、z 从约 420.206、328.677 变为 423.996、334.008，见[在线保存](../runtime/HJYY-Dev/checks/entry-probe/roles-online-save.json)。

## 连续在线验证

恢复三个开发脚本后，云梦角色在同一连接内进场并保持在线 330 秒。服务端从进场起约第 1、60、120、180、240、300 秒收到角色心跳，在第 0 和第 300 秒收到对时请求。尚未确认安卓端的周期对时响应，只有 Python 模拟客户端接收 900001 测试事件。选角和进场两次上报的缺失地图数均为 0。

这一轮实验服只接收了该连接。停服统计为 10 次已接收移动，0 次拒绝，0 条服务端错误。62 次未实现的调用对应 44 组不同的通道、实体类型和编号。客户端有 12 条脚本错误报告，最后一条出现在进场约 8 秒后，此后直至退出未再增加。在线定时保存与断开后的角色记录一致。请结合画面和服务端记录判断进度。

[会话报告](../runtime/HJYY-Dev/checks/entry-probe/five-minutes.json) · [五分钟画面](../runtime/HJYY-Dev/shots/100-five-minutes.png) · [服务端总数](../runtime/HJYY-Dev/server/logs/server.log) · [断开后的位置](../runtime/HJYY-Dev/checks/entry-probe/roles-final-stop.json)

随后重启实验服，重新选择「霜落妙珍」。小地图仍为[玄沙舵（574，404）](../runtime/HJYY-Dev/shots/101-restart-saved-position.png)。三个角色的坐标和朝向与退出前的差均小于 0.0001，只有选中角色的登录时间更新。[重登记录](../runtime/HJYY-Dev/checks/entry-probe/roles-final-relogin.json)与[重登会话](../runtime/HJYY-Dev/checks/entry-probe/final-relogin.json)已保存。SQLite 完整性及外键检查通过，没有遗留捏脸草稿。

## 排查经过

1. 最初点「踏入江湖」时本机无新会话。早期的[端口检查](../runtime/HJYY-Dev/checks/port-check.jsonl)和 Python 测试只证明服务可访问。开发包的地址检查无法使用原先的回环字面值。模拟器内部地址改为 192.168.254.1/32 后，安卓内核确认目的地仍由 lo 本机路由处理，手动登录窗口可以打开。
2. 服务端按本地开发包的双字段身份格式检查账号，补齐 Account.hostnum 的类型化赋值，再支持取回、保存和清除昵称及捏脸草稿。确认捏脸后客户端能自行提交创角并选择新角色。
3. 初次进图出现[重伤画面](../runtime/HJYY-Dev/shots/70-game.png)。主角创建包补充本人专用的 HP、HP_MAX，均使用原型测试值 100。重登后满血，可以步行。尚无真实战斗或生命值存档。
4. 安卓发来的普通移动可以省略重复的 guid。服务端始终核对外层角色 ID、当前会话和在场实例，额外 ID 出现时也必须匹配。现已验证摇杆输入和位置保存。

限时诊断只在模拟器的开发脚本副本中进行。恢复后核对三个开发脚本的 SHA-256，并用未插入诊断的脚本重登。进场仍有任务、经脉、活动、NPC 和界面相关脚本异常。新手提示会重复出现。角色进入场景时可以读取任务容器，空表未能消除任务读取异常。未实现的方法只记录索引和参数类型。完整任务进度、场景服装、多人可见性和安卓周期对时回包尚未验收。

[服务端状态日志](../runtime/HJYY-Dev/server/logs/sessions.jsonl) · [消息日志](../runtime/HJYY-Dev/server/logs/protocol.jsonl) · [测试报告](test_report.md)

## 资源核对

原始备份在 runtime/backups/com.hjyy.clx-20261221-2345。11 项清单校验全部通过。原角色数据库和研究目录的开发安装包与启动前的 SHA-256 一致。模拟器使用独立数据盘，实验服务端使用 runtime/HJYY-Dev/server 下的临时测试身份、密钥和数据库。

游戏进程停止后，对归档和模拟器的 LocalData/Patch、LocalData/CompactPatch、Engine、Package 逐文件计算 SHA-256。归档的 375,076 个条目包含目录，实际文件为 369,766 个。所有文件都在模拟器中找到。369,762 个内容一致，3 个与开发安装包的对应脚本一致，另一个是 patch_info_android.txt。模拟器另外有一个离线启动设置文件 BTechH42PatchGM。没有把模拟器数据写回归档。

补丁信息文件的 JSON 中只有 version 不同。归档为 63.1.1.79，模拟器为 0.0.0.1。独立文件 patchversion 仍为 63.1.1.79，batch_finished 为 1。登录页左下角显示版本号 0。保留这一差异仍能进入玄沙舵，没有手工改写版本号。

最后一次退出游戏后，[重新比较路径](../runtime/HJYY-Dev/checks/entry-probe/after-run-resources.json)，归档内 369,766 个文件在模拟器均存在。这轮只重新比对了路径。另对[备份清单的 11 项](../runtime/HJYY-Dev/checks/entry-probe/backup-final.log)以及[日常角色库、开发安装包](../runtime/HJYY-Dev/checks/entry-probe/unchanged.log)重新计算 SHA-256，结果均一致。

[逐文件比较](../runtime/HJYY-Dev/checks/resource-comparison.json) · [元数据变化](../runtime/HJYY-Dev/checks/metadata-diff.json) · [版本比较](../runtime/HJYY-Dev/checks/metadata-versions.json) · [资源清单复核](../runtime/HJYY-Dev/checks/reverified.txt)

## 图形与网络

Mac M4，Android 15 arm64-v8a，4 核，4096 MiB，横屏 1280 × 720。关闭 Vulkan 时，主机渲染和 SwiftShader 都出现白块。报错对应的 60 个纹理文件与补丁清单逐项匹配。使用主机 GPU，启用 Vulkan、GuestAngle 和 VulkanAstcLdrEmulation 后，安卓报告支持 GL_KHR_texture_compression_astc_ldr，模拟器日志记录了 ASTC 12×12 解码。冷启动后能显示登录页、角色模型和玄沙舵场景。

[主机渲染原画面](../runtime/HJYY-Dev/shots/18-local-selection.png) · [软件渲染](../runtime/HJYY-Dev/shots/24-software-list.png) · [启用纹理解码后](../runtime/HJYY-Dev/shots/25-vulkan.png)

模拟器进程通过本机 offline.sb 限制出站连接。安卓开启飞行模式，外部网卡关闭，未发现默认网络和外部路由。服务端只监听 127.0.0.1:19001，安卓调试桥只反向映射这一个端口。模拟器自带的报告程序曾尝试外发，沙箱拒绝了请求。启动脚本现在也显式关闭崩溃报告和使用统计，已从启动日志确认崩溃报告关闭。离线时会看到更新检查和公告获取失败，保留离线设置。

## 在这台 Mac 上复验

[本地脚本](../scripts/emulator_offline.sh) 依赖这台 Mac 上的 runtime/HJYY-Dev 和本地 Android SDK。脚本只选择 emulator-5580，并检查模拟器名称。它不会安装应用、重新导入资源或清除数据。下面三个终端都从 ./hjyy-server 运行。

第一个终端启动带窗口的安卓模拟器。无窗口测试可将 boot-window 换成 boot。两者使用同一份沙箱和独立数据盘，不能同时启动。

~~~sh
bash scripts/emulator_offline.sh boot-window
~~~

第二个终端启动隔离服务端。它与日常服务端使用同一端口，实验库位于 runtime/HJYY-Dev/server/data 下。

~~~sh
PYTHONPATH=src python3 -B runtime/HJYY-Dev/serve.py
~~~

等安卓桌面出现，在第三个终端依次执行下面的命令。check 只读。bridge 检查隔离服务端的进程、工作目录和端口映射。重启后如果需要恢复 dummy0 的本机地址，它会临时切换模拟器调试服务权限，设置单地址后立即恢复为普通权限。play 在核对网络、地址、开发脚本和登录配置后才打开游戏。重复执行 play 会保留正在运行的游戏。

~~~sh
bash scripts/emulator_offline.sh check
bash scripts/emulator_offline.sh bridge
bash scripts/emulator_offline.sh play
~~~

离线公告获取失败时点「取消」。确认选中本地开发服，再点「踏入江湖」。只输入本地测试账号 test_user_001 或 test_user_002。选择角色后点「进入游戏」，在画面左下轻推摇杆。退出前可先停留 30 秒让定时保存执行，再关闭模拟器窗口，最后在服务端终端按 Control-C。

查看单次连接的服务端记录可以运行以下命令。默认显示最后一条会话记录所属的连接，追加 `--session 完整会话编号` 可检查另一条。心跳和对时请求的时间从 IN_GAME 开始计算。移动日志按次数抽样，报告中的 accepted_moves_at_least 是下限。unhandled_methods 按通道、实体类型和调用编号去重。服务端日志无法单独证明画面已加载或角色已实际移动。

~~~sh
python3 -B scripts/emulator_report.py
~~~

本次记录中的截图、证据和模拟器均仅保存在本机 runtime 目录。不要分享整个目录，其中还有隔离服务端的私钥。

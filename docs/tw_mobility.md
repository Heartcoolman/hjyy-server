# 台服 63.1.1.79 轻功与坐骑客户端契约

依据本机静态归档与[原始研究](../../hjyy-server-research/M2E_QINGGONG_MOUNT_SPEC.md)，当前为 server-only draft。下列差异以客户端调用点为准。

- `common/consts/jump_consts.py:3–129,223` 给出起跳、下落、落地、四段滑翔和跑跳位掩码及后继状态。`StateJump._report_state:260` 上报状态、落点、高度。落点仅校验形状，沿用已校验位移、两次稳定高度和超时回地面保护，后者为本地保护措施。
- `SyncMainPlayer.change_in_water:103–116` 发 `rpc_jump_chg_water(code, space_no)`，0/1 为入水和离水，2/3 为进出深水。地面通知 `jump_change_land_state(0/1)` 与落地动作独立。
- `avatar/jump.py:236–265,411,445,580,610` 从门派 `jump_resume`、`jump_cost` 读取气力、恢复、每段消耗和滑翔耗速。普通起跳按 slow 的 normal 栏，快速按 fast 的 crash 栏。翻滚在战斗中用 pve 栏。`JumpService.skill_cost_handler:523` 发送无参数扣费请求。
- `JumpAttr` 本人持久字段为 JP、起算时间、速度、加速度、is_promoter 和 fyzb_cd_data。水域标志按 `other_avatar/jump.py` 公开。`imp_jump.py:17,22` 处理刷新与强制下落。`player_other/sync_jump.py:25,43,73` 只向旁观者发 18、19、21，载荷是 jump_state。
- `common/container/item.py:47` 普通道具省略 wraplimit 时取 1。`stuff_func.activate_mount` 经 `rpc_use_stuff` 使用背包实例。`stuff_items[no].horse_change` 必须与 `mount_stuffs[mount_no].stuff_nos`、`ride_data[mount_no]` 一致。`MountService.get_remind_time` 以 -1 表示永久，限时按物品 effect_time 小时换算。
- `MountService:100,110,227,254` 定义上下马、选装和模式请求。`mount_consts` 定义陆地 1、水上 2、飞行 3。`RideMainPlayer.can_ride` 检查 `scene_info.fb_riding`。上马失败时 `common/errcode.py` 的 34001、34010、34011 分别表示无坐骑、状态禁止、场景禁止。
- `other_avatar/equip_views.py:Mounts` 的 has_mounts、dress_mount、dress_mounts 和 `other_avatar/mount.py:MountProperty` 的 used_mount、is_riding、riding_mode 均公开并保存。is_flying 只公开。新观察者由 `RideOtherPlayer._on_enter_world` 读取快照。
- `common/sync_ride.py:23,47` 同时向本人和旁观者发 41（model_id、e_c）、43（空字典）和 44。`RideOtherPlayer._play_mode_change_anim:167` 读取 new_mode。模式受 `ride_data.riding_mode` 限制，`riding_mode_data[2]` 为牵行，另有水上坐骑专用加速功能。

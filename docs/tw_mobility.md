# 台服 63.1.1.79 轻功与坐骑客户端契约

依据本机静态归档与原始研究，当前为 server-only draft。下列差异以客户端调用点为准。

- `common/consts/jump_consts.py:3–129,223` 给出起跳、下落、落地、四段滑翔和跑跳位掩码及后继状态。`StateJump._report_state:260` 上报状态、落点、高度。落点仅校验形状，沿用已校验位移、两次稳定高度和超时回地面保护，后者为本地保护措施。
- `SyncMainPlayer.change_in_water:103–116` 发 `rpc_jump_chg_water(code, space_no)`，0/1 为入水和离水，2/3 为进出深水。地面通知 `jump_change_land_state(0/1)` 与落地动作独立。
- `avatar/jump.py:236–265,411,445,580,610` 从门派 `jump_resume`、`jump_cost` 读取气力、恢复、每段消耗和滑翔耗速。普通起跳按 slow 的 normal 栏，快速按 fast 的 crash 栏。翻滚在战斗中用 pve 栏。`JumpService.skill_cost_handler:523` 发送无参数扣费请求。
- `JumpAttr` 本人持久字段为 JP、起算时间、速度、加速度、is_promoter 和 fyzb_cd_data。水域标志按 `other_avatar/jump.py` 公开。`imp_jump.py:17,22` 处理刷新与强制下落。`player_other/sync_jump.py:25,43,73` 只向旁观者发 18、19、21，载荷是 jump_state。
- `common/container/item.py:47` 普通道具省略 wraplimit 时取 1。`stuff_func.activate_mount` 经 `rpc_use_stuff` 使用背包实例。`stuff_items[no].horse_change` 必须与 `mount_stuffs[mount_no].stuff_nos`、`ride_data[mount_no]` 一致。`MountService.get_remind_time` 以 -1 表示永久，限时按物品 effect_time 小时换算。
- `MountService:100,110,227,254` 定义上下马、选装和模式请求。`mount_consts` 定义陆地 1、水上 2、飞行 3。`RideMainPlayer.can_ride` 检查 `scene_info.fb_riding`。上马失败时 `common/errcode.py` 的 34001、34010、34011 分别表示无坐骑、状态禁止、场景禁止。
- `other_avatar/equip_views.py:Mounts` 的 has_mounts、dress_mount、dress_mounts 和 `other_avatar/mount.py:MountProperty` 的 used_mount、is_riding、riding_mode 均公开并保存。is_flying 只公开。新观察者由 `RideOtherPlayer._on_enter_world` 读取快照。
- `avatar_members/imp_sync.py:12` 的 sync_by_id 和 `monster.py:61`、`battle_npc.py:79` 的 rpc_sync 都将 data 原样交给 `SyncBase.__do_sync:259`。客户端用 data[0] 调用各事件，data[1] 仅供可选仲裁。无仲裁时用单元素列表，见 `imp_team.py:24`、`sync_monster.py:16`、`player_other/sync_revive.py:25`。字典和列表载荷均只包一层，空字典也要保留。
- `common/sync_ride.py:23` 的 41 先看 e_c，ERR_OK 为 0，失败只通知本人。成功时先同步属性再给双方发送事件。`StateRideOn._ride_on_normal:60`、`RideOtherPlayer.on_ride_on:58` 和 `Ride.get_model_id:395` 使用整数模型号。桃花驹的 dress_mount 为 39，model_id 为 `ride_data[39].model` 的 10058。
- `MountService.down:103` 主动下马默认传空串。`common/sync_ride.py:47` 的 43 以 `[{}]` 调用普通下马，缺省 way 表示非交互坐骑。interrupt_by 只决定动画。`StateRiding.ride_mode_change:160` 与 `RideOtherPlayer._play_mode_change_anim:167` 在 44 读取 new_mode。模式受 `ride_data.riding_mode` 限制，`riding_mode_data[2]` 为牵行。
- `MainPlayerService.get_run_speed:497/get_riding_run_speed:506` 与 `RideOtherPlayer.get_riding_speed:181` 将公开的 SPD_FAST、SPD_SLOW、SPD_RIDE_FAST 除以 SPEED_RATE。`formula_player` 的 BASE_SPD_* 取 `move_speed[1]` 乘 C_SPEED_RATE。坐骑速度增幅由 `ride_data[2,3].description` 与 speedup 对照验证。模式有独立 speedup 时优先使用模式值，属于待实测的服务端推断。
- `MountService.dress_mount:205` 默认参数是 MOUNT_TYPE_LAND。`Ride.is_support_ride:250/is_support_swim:268` 按地面、深水分别检查 `ride_data.riding_type`，缺省仅陆地。`Ride.get_riding_mode:740` 仅接受骑乘配置列出的模式，否则返回 1。
- `bag_new/stuff_func.activate_mount:1293` 对 206116 走 fake_activate_mount。普通激活按钮取 `stuff_button_config[stuff_items[no].click_button_config].button1_function=65`。缺失真实坐骑记录、特殊入口和重复永久激活均保留原道具。
- `RideMainPlayer.get_dress_pos:95` 按深水切到水上槽。换骑、失效、进入禁骑区或不可用地形时采用先下马的保守处理。永久解锁覆盖临时解锁，同一限时道具无确证续期公式时保留实例。
- `StateJump.__cue_jump_fly:484` 读取本人 FLY_SPD，取 `jump_cost[{school}_fast_4].fly_speed`。实表快速动作的位移检查保留原累计距离上限机制，以 `jump_operation.qg_fast*_sp_add/qg_fast_change_fly_speed` 与门派飞行速度限定空中窗口。常规走路、落地和跨图仍走原地图约束。
- `StateJump._change_state:149` 中原地第三段 307 播放 `fly_stand_1003`，`_set_speed:274` 读取动画纵向速度，`__cue_jump_fall:504` 和 `__cue_jump_land:520` 可晚于下降位置。安卓云梦在 74 从 77.602 降至 70.135 时仍离地 8.126 米。离线服只在已扣费、确认上升后原地直降时按最近已验下降速度和服务端时间补偿距离，最多补一个突发窗口。此为本地校验策略。拒绝记录没有最后四个高度，回归测试仅用已知高度差分段验证，安卓重测前保留草稿。
- `JumpAttr.__handle_big_jump:580` 在持续耗尽气力后 0.1 秒触发下落。登录只在 JP 为 -1 时补满并重设起算时间。未实证的离线恢复、沙地滑翔、双人轻功和飞檐走壁不启用。
- `JumpAttr.update_new_jp:610` 的在线耗气和恢复在动作、速率变化、耗尽、回满或退出时结算。退出先按连接结束时刻结算，防止滑翔途中退出免除耗气。此为本地存档策略，离线时间不计入。写入失败时不发布新的动作或坐骑。
- `RideMainPlayer.can_ride:113–115` 检查场景 fb_riding。临时访问不保存访问地图，断线后仍从原场景登录。本服在返回禁骑场景时把下马、速度还原和气力结算一起写入存档，保留永久坐骑及选择。原场景允许骑乘时沿用原规则。
- `unlock_consts.ID_RIDE=Button_zuoji`，`unlock_buttons` 与 `unlock_buttons_data[12]` 的按钮等级为 10。`MountService.is_ride_unlocked:188` 还看 15 级以下角色的引导进度。此处只作为界面操作依据。联调可在 15 级使用桃花驹 206043，选陆地槽并进入 2104，74 的 fb_riding 禁止上马。
- 台服 `main_player.py:252–283,492` 通过 `rpc_run_set_mode_manually(mode)` 手动切换，重置时把 `player_setting_data.saved_run_mode` 传给 `rpc_run_set_mode(mode)`。两者都更新 `move_data.run_mode`（1 快跑，0 慢跑），仅手动操作保存偏好。按 `avatar/__init__.py:778`、`other_avatar/move.py:14`、`avatar/player_setting.py:63` 同步属性，客户端监听 MoveProp 更新，无成功回包。按 `right_side_control_buttons.py:419–445` 和 `scene_info.fb_run` 检查轻功、战斗和场景限制，距离校验不变。

## 武当翻滚 400（安卓成年男角色 verified）

- 台服手机寿宴试玩副本在 400 施法后紧接着发 `rpc_server_jump_cost_by_roll`，首组移动从 0.146 秒起被拒绝。翻滚期间也会发 `jump_change_land_state(0/1)`。见主仓库 `checks/phone-play/roll-phone-before.jsonl`，拒绝日志没有原请求的坐标。
- `skill[400_1]` 与 `jump_cost[4_roll_1]` 确认门派 4、动作 roll。`school_show[4].bodytype/model_id_2` 将体型 1、3 对应到 1003、1009。HD 第五片 `skill_cues` 按 `yun-cues.json` 结构独立读取全部 8906 行。两条 (400, model) 的 105 结束事件均在 1.467 秒，`trans` 分别沿 +Z 前进 10 米、8.34 米。见 `common/consts/cue_consts.py:43` 和 `roll-cues.json`。
- 两个模型的 `base_graph` 均有 `@use_skill_400`、`wudang_dodge` 和缩放向量 `1 1 2`。`wudang_dodge.anim` 的 MOTION_DATA 各有九个时间及位移关键帧。前进量在 233、266 毫秒达到终点，之后保持不动。动作平均速度不能代表前段移动。
- 本地校验只给已成功扣气的当前技能一次前进额度。第一笔正常移动确定朝向，后续按动画最大分段速度、服务器经过时间和原地图突发容量限制累计距离，不能将整段位移一次性用于起步。高度、侧移、速度字段、换图初始位置仍走原校验。此为本地防护，尚未在手机复测。
- 同目录 `roll-before.log` 记录三项超距复现，`roll-after.log` 记录 95 项定向单测通过。测试用真实技能、扣气和位置包处理流程，坐标由动作数据构造，未替代手机复测。
- 金陵独立试玩库的武当成年男角色连续使用三次 400，服务端接到三次扣气请求和 20 次位置采样，没有超距或拉回。见同目录 world-roll-after.jsonl、world-roll2.png。其他体型及手机复测仍未确认。

## 金陵连续轻功和千斤坠（离线安卓武当体型 1 部分 verified）

- 见主仓库 `checks/phone-play/repair/`。实体手机 `before-protocol.jsonl` 共 33 次超距、8 次旧腾空位置、4 次状态拒绝、2 次超时。第 156 行记录 403 在 101 毫秒内水平前进 5.749 米，超过原 25 米/秒累计余额。第 161 行状态 0 早于 4101，4102 后第 188 行落地高度与起点只差 0.093 米。拒绝日志缺方向及部分帧坐标。
- `state_jump.py:149–202,274–288,520–535` 的快速第三跳用 fast_fly_graph 和动作速度，落地另报状态。武当体型 1 对应模型 1003。按 `air-archive.json`，`wudang_jumpcrash03.anim` 的 MOTION_DATA 含 67 个关键帧，图节点缩放 1、1.5、0.8。折算前进峰值 50.545 米/秒、跨度 57.552 米、上升 10.185 米。仅在已扣气的对应动作内按前进方向校验额外位移。
- `jump_cost[4_drop_1,4_drop_2]` 规定 4101 接 4102。HD `skill_cues[4101_1003]` 动作长约 0.687 秒。千斤坠仅补已升空、退出跳跃后，已核验技能沿原处向起跳地面回落的距离，不能把下降量转成水平移动或向上移动。
- 第 269–276 行，落地 2113 后下一跳 337 比第二个稳定高度早约 10 毫秒。`jump_consts.py:223,262` 允许落地后按移动输入重新起跳。第 721–744 行，2114 后同一落点连续两帧在起点上方 1.65 米，随后在更高处行走，旧校验按 1 米落差回退。前一跳未确认时保留原地面备份。较高落点须有离地、明确落地和下降轨迹，两次稳定高度仍必需。以上为本地校验，未替代碰撞检测。
- 金陵离线安卓 `landing-before.jsonl` 第 153–168 行，原地 305、306、307 接 4101、4102 和接地后，968 毫秒才来同一水平位置的下降包，从 6.39525 到 -3.6836 共 10.079 米。旧版两个 4 米额度相加也不够。仅在已核实的落地连段和地面高度范围内接收该返回。
- `air-before.log` 记录修复前 5 例复现，`air-after.log` 记录 101 项定向回归。测试按最后朝向重建缺失坐标，包含换动作失效、跨地面高度拒绝及顶点不能落地。即时连跳及上坡仍待实体手机复测。
- 补测 fast-before.jsonl 的 403 实际延迟 436 毫秒，向前 8.207 米，高度从 14.738 升至 17.294。原单包上限按普通飞行速度折算，仍会拒绝合帧。仅该动作的前向上限按同样的时间窗口乘归档峰速折算。手机第 161 行状态 0 后 4101 起手，才收到上一段上升尾帧。尾帧额度只算到动作结束，下降后失效。
- fast-2.jsonl 第三跳停帧 617 毫秒后合并 19.388 米。超过单个窗口时按实测服务端间隔与动作峰速计算，不叠加余额，仍限起跳方向、上升、动作总跨度、时长及起手后的尾帧总额度。
- fast-3.jsonl 第二跳 119 毫秒上升 2.824 米、水平 2.009 米。jump402.json 为 wudang_jumpcrash02.anim 全 54 帧，333 到 366 毫秒上升 2.25 米，266 到 633 毫秒上升 10.81 米。只在该段上升时核对纵向额度，水平限速不变。4101 请求后有数个尾帧同时到达，改用结束时冻结的坐标和总额度，不随帧数增加，下降即停止。
- 金陵城门台阶 stairs-before.jsonl：原地三跳后千斤坠落点下移约 0.30 米，末帧水平 0.246 米。仅已离地、确认千斤坠且接地的武当允许向下踏阶，限起点三维 0.5 米到达半径。仍需两次稳定采样，拒绝跨距、向上或未确认的阶差。
- 离线安卓独立副本 verified。verified-play/protocol.jsonl 和 jump-final.png 记录跑步 401、402、403、0、4101、4102，空落地确认且未拉回。该次后续原地跳到台阶仍拉回一次。6b7623e 修复后同位置 steps-play/protocol.jsonl 与 stair-end.png 记录 305、306、307 后落到 -3.03179，零拒绝、纠正及超时。定向 stair-before.log 和 stair-after.log。

## R5 羡鱼港两处屋顶（server-only draft）

- 台服 63.1.1.79 的 spaces.s2040、s2041 两套表一致。event 134 和 60 分别启用 quest 32 和 34。轻功 navipoint 50、51 的 position、qinggong_coordinate 连到目标导航点 30、31，qinggong_choice 均为 2。trap 1 为踩点，trap 20 仍需点击「窥视」。
- state_navigating.py:1389–1440 先发 start_local_move，再以 model.navigation_fly_graph、导航选择、qfly 和目标位置发 JumpDes。sync_main_player.py:49、65、123 另报副本实例、结束位置及地面状态。tw_sync_events[20] 为 FLAG_PLAYER_OTHER，只给旁观者发送服务端核对后的动作。
- 手机 R5 protocol.jsonl 第 13078–13099 行是自动飞跃。拒绝包缺坐标。第 13108–13238 行手动起跳后穿过机关 1，收到落地 2178 及接地信号，在斜面移动后再次起跳 401 被拒，随后超时退回地面。
- 本地校验只在本人当前羡鱼港实例和对应阶段启用。自动飞跃检查起点、目标、离地、中段、时长和末段，只落到表内导航点。手动飞跃保留气力和逐包移动校验，落到高处须有下降、落地、接地和两次稳定采样。经过第一机关后允许在屋脊附近再次付费起跳，仍保留原回退点。容差沿用机关半径、导航容差和移动突发距离，未还原碰撞网格。
- sync_main_player.py:42–69 的缺场景占位为字符串 0，stop_local_move 默认 b=True。仅接受匹配的副本 ID。未见 JumpDes、未离地、缺中段、结束标志为假或过期都不提交位置。player_other/sync_jump.py:57 读取四字段播放动作。
- 本机 Python 回放保留 R5 第一段真实已接收坐标，第二段按原高度与水平距离朝机关方向重建，另补一帧稳定高度。两种难度的本机 TCP 测试在机关 50 处准备角色，再按表内起终点构造中间采样，到 20 后按「窥视」进入 33。未做安卓或实体手机复验。

## R5 重复激活坐骑（server-only draft）

- 台服 63.1.1.79 的 stuff_items[206099,206102] 均指向 horse_change=82，后者 effect_time=72。mounts_data.has_mounts 记录永久或到期时间，判断同一坐骑时不以物品编号区分。
- 永久重复激活按 stuff_consts.E_ERROR_MOUNT_HAS_UNLOCK 和 text_msg[108618]，用 imp_stuffs.py:14 的 rpc_stuff_operation_back(1,108618,{No}) 回应，StuffService.rpc_callback:219 显示原始文案。
- 限时重复激活用 imp_notice.py:15 的 rpc_notice_pop(Int, List) 经 common/gui_service.py:12 和 common/errcode.py:5803 格式化 text_msg[152216] 的 `{0}`。本地服仅向本人说明已拥有或暂不支持续期，不扣物、不更改到期时间。限时转永久沿用原规则。

## R6 骑乘、车夫与导航飞跃（server-only draft）

- R6 存档的 has_mounts 只有永久逍遥游 82，未装槽。ride_data[82].riding_type=(2,) 只支持水上。ride_mainplayer.py:95–107、153、179 按地形选槽，空槽检查缺省陆地，长途导航会静默请求骑乘。mount_service.py:205、241 以手动选装为准。
- protocol.jsonl 的 9 次请求在 world.jsonl 均有本人事件 41。sync/common/sync_ride.py:23 遇到 e_c 非零只记录错误并结束，新增 imp_notice.py:15 的本人提示，使用 text_msg[152216]。原日志未保存 e_c。
- local_npc_manager.py:525、583、784 和 world/entity/entity_manager.py:1086 在客户端创建车夫。R6 对话前在金陵长乐巷车夫（spaces.s7.transportation_npc[8]）附近，旧日志无目标编号。仅在服务端确认的车夫位置按本地 ID 配对通知，不授予战斗、传送或任务权限。
- task_navigate.py:178、state_navigating.py:1389、1440、sync_main_player.py:42、51、69 给出飞跃选择、起止和旁观消息。羡鱼港导航点 50 的最后地面采样离起点 2.148 米，旧半径 2 米。仅自动飞跃起点加现有 0.5 米抵达容差。
- 万劫山庄 2050、2060、2070 的 navipoint[223].qinggong_coordinate 等于 quest[1].trap_id 对应机关 1 的位置。R6 首次停报在 5.608 秒，超过普通 4 秒动作窗口。仅该路线按路程除以最大速度补足时间，仍校验当前副本、有效机关、动画、目标、中段和结束采样。上述容差与时限属本地策略。
- 2040、2050 的 TCP 回放沿用 R6 已接收起飞帧。旧日志未保存越限坐标，中段按两端插值，终点取导航表。切图前后 7 次抵达坐标拒绝均在 0.13 秒内收到有效抵达，保留验证。

## 双安卓动作回放（63.1.1.79，server-only draft）

- 证据为 route1-android-20261231 的主服和纯净服 protocol、world。位置包未记录施法目标和 STOP 原参，回放用同次怪物位置、已核对的动画和终点重建，不能视为复测。
- SkillHelper.check_dest_pos:421–495、StateSkill:161–208、skill_cues.trans 及 skill.attack_move_control/skill_dest_pos 区分锁定终点和动画平移。主 P14676、15405 击杀后仍有后撤。纯 W2491、P6127–6143 的锁定突进直到下一招才报位置。结束时冻结剩余额度，清选中不改变原施法锁。
- 主 P12541–12575 没有击杀。tw_ground_motion_skill 的 420_1003 在 0.700–0.833 秒前进 8.002 米，2.866–3.033 秒原路返回。无锁定时仅识别本地动画采样，不发布突进或增加位移。
- JumpService.skill_cost_handler、jump_cost、MOTION_DATA 和 SkillHelper._try_chang_send_interval:399 支持已付费翻滚的合帧。P6525–6529 走完 10 米，P8754、9059 侧向偏差 0.579、0.571 米，P10212 首帧仅 0.0585 米。
- SyncMainPlayer.on_sync_server_position:21 和 start/stop_local_move:42–67 对应 P15421–15427 的本地控制切换。延迟重发、坡度容差、极端下坠上限和采样窗口均为本服防护策略，未修改响应格式。
- Physics.init_gravity:260、jump_change_land_state 和 P6553–6580 区分下落和抬升。江南 P6860 锚点 Y 为 −228.200，P6987 水平约 1.318 米、累计上升 1.693 米。
- StateNavigating.__fly_anim:1389 与 _use_fly_navigate:1642 使用模型 graph、flag、qfly、dest。P11957 等四次发的是上一条边已确认的终点，仍须匹配同实例已到达的有向边和对应动画。
- StateJump._report_state:260、__cue_jump_land:520 与 P7939–8011 显示 LAND 后接触平台再 RUN。沿用原回退点和期限。纯 P6705–6709 的重复 STOP 姿态仅丢弃，不写高度。
- Combat.begin 读取 skill_dmg，battle_hits._point 读取 hit_points、buffs 和 skill_cues，formula_player/monster 读取 battle_params。P764、775、纯 P571 仅有整段耗时，函数级归因以独立进程跟踪为限。

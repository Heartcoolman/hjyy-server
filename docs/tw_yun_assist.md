# 寿宴金刀刹与云永望（台服安卓 63.1.1.79）

- [出场字段、血条协议与公式依据](phone_story_mobs.md#云永望出场)。以下文件均在[本轮本地证据目录](../runtime/HJYY-Dev/checks/phone-play/)。
- 实体手机原始记录只有一只 81022，没有 96005。任务 50607 和场景 74 第 77 号点位均指向云永望助战，后续海船任务 15248 的 81023 没有这项配置。见 jindao-data.log、yun-scene.log。
- 本地上限按等级 12 × 原型 100 × 模板 500 × 实例默认值 1 得到 600000。台服该场实例系数未证实。玩家已获得 31188 强化，RATE_UP_FINAL 上限为 4，公式图未找到 RATE_UP_FINAL_REAL 输入。见 yun-math.log。
- 服务端模拟角色逻辑和客户端技能读取均查 npcs_fight[96005]。核对 10982 个二进制表索引及 62405 个脚本路径，未找到该行及出招配置。见 assist-refs.log、yun-table-index.log、yun-names.log、yun-scene.log。
- 300406「教学金刀刹暂停」出现在另外五个原型的技能列表，23112 未列出。81022 出生增益只列 103，未找到 10058「教学金刀刹不死」的触发条件。15245 脚本仅启动过场并在 9.1 秒结束。见 yun-cross.log、yun-stages.log、yun-scene.log。
- 安卓独立副本使用手机存档版本 465 的副本。[云永望出场](../runtime/HJYY-Dev/checks/phone-play/yun-spot.png)后约 40 秒玩家未出手，首领未扣血。三击后剩 599873，误显示 [0.0%](../runtime/HJYY-Dev/checks/phone-play/yun-combo.png)。见 [战斗事件对照](../runtime/HJYY-Dev/checks/phone-play/yun-duel.json)。
- 改用双精度上限传输后，首击[显示 99.9%](../runtime/HJYY-Dev/checks/phone-play/percent-fixed.png)。重登仍只有一个云永望，见 percent-yun-rejoin.png、percent-rejoin-hit.png。首次进图曾在模拟器图形库 libGLESv2_angle.so 闪退，随后两次未复现，原因未定，见 percent-crash.log。
- 回归用例见 tests/unit/test_island_combat.py，修复前后分别见 yun-before.log、yun-after.log（33 项），percent-before.log、percent-after.log（52 项）。
- 手机服离线更新后与备份逐项比对相同，见 yun-save-check.log。未改血量、奖励或任务。实体手机待复测，云永望攻击、剧情阶段与通关均未验证。
- 首轮 yun-final.log 沧海交付缺少任务完成字段，组队投票等待超时。单独复测见 percent-island.log、percent-vote.log。[全量重跑](../runtime/HJYY-Dev/checks/phone-play/yun-checked.log) 1200 项通过。yun-board-results.log 仅分离四处插在测试名和结果之间的缺表警告。

## 寿宴调试副本
- 台服 resources.tar 的 14988 个 graph 中，model[14659].base_graph 指向 Char/graph/monster/xinshou_yunyongwang_skill.graph。它和另一份同名文件含 203004–203008、203010，其他动作文件没有这些技能状态。见 yun-graph-proof.log。
- skill、skill_all 与 hit_points 确认 203004–203007 普攻、203008 裂地斩，距离 4 / 5、公共冷却 2 秒、命中区域与伤害占比按行读取。203010 没有技能行，排除。model.run_move_speed 为 5。见 yun-skills.log、yun-models.log。
- battle_npc/sync_skill.py:11 复用 common/sync_server_skill.py:29，battle_npc.py:79 接收 rpc_sync。按 ServerSkill 14 发送序号、技能、朝向、目标列表、空列表、0、位置。ChangePos 0 校正位置，BehitPacked 9 按 hit_server.py:652 发送实际扣血。见 yun-sync.log。
- 10982 张表共 2071699 行未找到云永望的基础攻击力和出招顺序。按用户授权，只有从备份新建并单独标记的调试库允许按指定力度轮流试招，保留最后一点血给玩家正常击杀。正式数据、原角色、后续海船战斗均不套用，不能据此验收台服战斗规则。
- HD 的 py2cpp_split.skill_cues 中 203004–203008 与 14659 均有配对，104 号事件指向各自 01 命中点。按对应 ts 延迟结算，duration 与公共冷却取较大值，调试时由服务端判定命中。原数据为 wait_client=True，尚未验证原服仲裁。
- 见 yun-cues.json。七片共 62344 行，cue_consts.py:39 中 104 为 CUE_SKILL_HIT。调试库由 PYTHONPATH=src python3 -B -m scripts.banquet_trial --backup <备份> --power 100000 新建，调试标记绑定库名、设备及文件编号。按技能编号升序循环，基础值乘技能威力和命中比例，剩 1 点即停。只在这份副本的寿宴遭遇中启用。
- 台服安卓独立调试副本从存档版本 465 进场。云永望按真实动作时间出手八次，共扣 599999，首招后 18.42 秒[剩 1 点血](../runtime/HJYY-Dev/checks/phone-play/banquet-1hp.png)，玩家走近用 401 [击杀一次，主线 1/1](../runtime/HJYY-Dev/checks/phone-play/banquet-finish.png)。
- 点击任务播放过场，结束后再点任务。客户端发起交付 50607、15258，[出现扬帆起锚](../runtime/HJYY-Dev/checks/phone-play/banquet-handover.png)。见 [事件顺序](../runtime/HJYY-Dev/checks/phone-play/banquet-pass.jsonl)、banquet-results.log、banquet-scene.png。这次过场从启动到结束约 41 秒，不能只依据脚本的 9.1 秒标记推断播放时间。
- 手机 Wi-Fi 另开一份从版本 465 开始的独立试玩库，未复用模拟器通关存档。见 banquet-isolation.log、banquet-wifi.log。原服已停，副本进度不回写。调试副本仅用于继续试玩，台服助战伤害、顺序和海船教学战仍未验证。
- 24 项定向测试见 banquet-unit.log。[全量 1202 项通过](../runtime/HJYY-Dev/checks/phone-play/banquet-full.log)。看板副本只分离测试名与结果之间的缺表警告。
- 手机 Wi-Fi 寿宴副本实测，云永望八次共造成 598902 伤害，玩家完成击杀和过场，交付 50607、15258、50608、15246、15247。见 [手机记录](../runtime/HJYY-Dev/checks/phone-play/phone-banquet-play.jsonl)。海船第二场 81023 保留 60 万血，未加助战或调试伤害。

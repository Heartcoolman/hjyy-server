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

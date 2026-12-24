# Wave P1–P4 与 P3.5 离线安卓联调（2026-12-24）
实测状态以本页为准。下列 verified 只覆盖列出的操作，未跑通的整项仍为 server-only draft。[本机证据目录](../runtime/HJYY-Dev/checks/wave-android-JGUvbf/)内截图均在 shots，文件名省略 .png。
台服 63.1.1.79 使用 emulator_offline.sh。A 少林、B 云梦用原配置，C 华山用现有 rpc-a 独立副本。版本取 patchversion，保留 patch_info 的 0.0.0.1。未测实体机。
新建隔离库后再复制一份做场景实验。控制台提供等级、物资、定位及刷怪，副本内为 B/C 设置序章完成条件以显示入口，未发序章奖。原库日志在 original，第二库在 scenario。临时控制台操作见 fixtures.py 和 scenarios.jsonl。
## 4 项兼容修复及回归
1. 9489498 血药、蓝药先同步本人属性，再发各自的设置回调。action 沿用快捷药回调的 0，界面不读取其含义。quick-before-b 与 quick-tap-b 仍为空，drug-use-b 使用才刷新。修后 B 有设置回调，C 从 upgrade-c 返回 quick-after-c，未用药就显示两格各 5。见 quick-drug/before.log、after.log。
2. 03461c2 江南按 spaces.s5.npc 第 17 号点下发 9007。lesson-go-c 报人物不在，pm-near-c 出现小小书生对话。见 piaomiaolu-before.log、piaomiaolu-after.log。
3. db1d56c 根据 npc_talk.py 第 1147 行给战斗人物下发 chat.avail_chat_options。pm-interact-c 缺按钮，pm-choice-c 与 pm-check-b 显示「前去打探」。见 option-before.log、option-after.log。
4. 30696c7 按已接任务限定入场人物的可见性和对话。pm-task-idle-b 在 9008 目标点无人，临时验证 pm-task-present-b 与 pm-7103-b。见 guide-before.log、guide-fixed.log。
## verified
- [金陵独立试玩服](jinling_trial.md)的武当新号从 11 级「打探消息」开始，世界地图经车夫往返江南，返程自动交付并重登保留二章。另实测[武当成年男角色翻滚](tw_mobility.md)三次，其他门派、地图及手机新号未验。
- 创角、选门派进图。school2-a/b、create-a/b、guide-a/b、hs-create-c、hs-in-c。少林序章对话、找药、救人、击杀，推进到 15256，见 guild-a、corpse-a、rank-before-a、rescue2-a、title-use-a。
- 技能快捷栏换位、保存及药品使用。attr-hp-c、slot-saved-c、drug-use-b，原库协议有 skill_slot_confirm、rpc_skill_manager。
- 云梦 320 法阵命中和 324 治疗，见 heal-tag-b、heal-tag2-b。野狼损失 59 血，仇恨从 143 升到 478，差额 276 与有效治疗 368 × 0.75 相符。未验证多人换目标。
- 华山 131 护盾 1018 计 1830.8，见 shield-live-c。少林 207 嘲讽生效到解除，见 taunt-on-a。scenarios.jsonl 的怪物数组依次为模板、当前血量、上限、仇恨表、目标、嘲讽者、阶段。
- 实验服单人进入羡鱼港 2040，手动启用 5 号机关后客户端可点「解救」并撤回提示。首领 18017 调至阶段阈值上方，由客户端攻击触发二、三阶段和轻功避暗器提示。见 trap-prompt-a、trap-done-a、tip-5-a、boss-edge-a、tip-14-a。
- 云梦修理耐久 200/220 到 220/220，扣 1000 铜钱，分解得二级源石 1。见 dungeon-entry-b、repair-open-b、repair-after-b、decomposed-b、decompose.json。
- 玉钩新月解锁后气血上限 10038 到 10048，装备属性后 10432。卸下头顶称谓仍保留独立属性体 +12。见 attr-before-b、title-list-b、title-choose-b、title-selected-b、title-off-b、attr-hp-b、title-equipped.json。
- 课业候选、帮派列表与创建页、华山论剑 1v1 匹配页，见 school-task2-b、guild-b、guild-create-b、pvp-open-b。每日签到回包并盖章 1/7，见 signin-after-c。缥缈录列表、接取首关见 pm-unlocked-b、pm-choice-b。
## 未通或未验证
- 天下宗师提示赛季未开放，见 sect-test2-b。本地服缺赛季映射。修为榜只有空界面与占位数字，见 rank-total-b、rank-routing.log，客户端另走离线不可用的榜单服务。未改赛季、未连接外部服务。
- 课业前往停在驿站（coach-b），万劫山庄未自然入场。未验证十门派全程、机关自然触发、副本全通、建帮与论剑结算。缺课业 2073/14390、额外奖励及补签周期、宗门部分奖励、帮派 7004 和打坐奖励、缥缈录重复奖励次数、论剑积分和胜负奖励依据。
- 首领时机、损耗及仇恨优先级等沿用原实验规则，未据此推定台服公式。其余限制见各 Wave 审阅记录。
## 合并后复验
30696c7 用 scripts/serve_lab.py 原入口重启，华山在隔离副本从江南活动页自然寻路。clean-scholar-c → clean-panel-c → clean-accept-c → clean-task-guide-c → clean-7103-c，协议记录 409007 对话、apply_enter_space 和 7103 到达。首关入场 verified，未验证通关奖励。
定向日志 targeted.log（149 项）、guide-fixed.log（20 项）。首轮 all.log 暴露经脉测试实体工厂返回空，173024a 改用 Server，原恢复断言不变。最终 [全量原始日志](../runtime/HJYY-Dev/checks/wave-android-JGUvbf/final-1183.log)通过 1,183 项，含单元 867、集成 93、端到端 223。
看板副本 all-board.log 仅分离夹在 4 项测试名称和结果之间的缺行警告。原始日志保留 2008_1、9010403_1、9010803_1 及测试故意传入的无效编号。两份实验库 quick_check 均通过，两轮 errors.log 均为空。

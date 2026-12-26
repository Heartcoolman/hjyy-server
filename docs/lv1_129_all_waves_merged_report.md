# 台服 63.1.1.79 里程碑回归（1–129 级）

最终受测的 `main` 为 `272f897`，与三路合并提交 `d03bd48` 的文件树相同。基线 `f43a03b`，依次合入 R5 `d3ebdf5`、B2 `a2b99ff` 和 B3+B4 `b841657`。本报告与看板记录的提交号可用 `git log -1 --diff-filter=A --format=%h -- docs/lv1_129_all_waves_merged_report.md` 查询。
本轮仅验证本机 Python、临时 SQLite 和环回通信，新增内容均为 **server-only draft**。未操作安卓原配置、独立测试副本或实体手机。

## 本机验证

- [锁表检查](../runtime/HJYY-Dev/checks/all-waves-main/lock.log)通过。113 组补充表共 2,115 张，加 95 张独有基础表，共 **2,210 张唯一表**。新增 11 组 420 张均为 APFS 克隆的实体文件，重建、安装和符号链接均为 0。
- [指定测试](../runtime/HJYY-Dev/checks/all-waves-main/contracts.log)通过 75 项，用时 76.811 秒。[全量回归](../runtime/HJYY-Dev/checks/all-waves-main/all.log)通过 **2,674/2,674**，单元 2,206、集成 214、端到端与模拟端自检 254，用时 **982.805 秒**，失败 0，错误 0。指定测试已计入全量。[看板副本](../runtime/HJYY-Dev/checks/all-waves-main/all.board.log)仅合并一处跨行用例说明。
- [R5 手机反馈](playtest_r5.md)的七项修复均通过本机回归。精炼空栏提示按条件出现，秘籍升级成功回 30101、需进阶回 30121。羡鱼港按嵌套路径同步 `space_data`，屋顶路线可推进到阶段 33。博山明玉解锁后重登保留，重复使用坐骑有提示且不扣道具，场景通知与战斗选敌、升级特效分开处理。
- [B2](wave_b2_review.md) 与 [B3+B4](wave_b3_b4_review.md) 共用物品路由，类型 384 进入百业背包。迁移按 020、023、025 加载。十人副本保留全员名单、换位和队长转让回执检查，战斗中转门派仍拒绝并保留装备与背包。

## 请求与审计

- [注册表](../tests/unit/test_lv1_129_release_gates.py)共 **2,237** 条客户端上行请求（C2S）。业务 1,577 条中，角色专用 1,570 条、账号专用 5 条、捏脸共享 2 条。账号可用 7 条，角色有 1,572 条业务入口。另有 P13 安全拒绝 660 条，含停用 652 条、超等级 8 条（面对面交易 4 条，其他等级限制 4 条）。
- 注册表名称和索引重复 0，已登记签名不匹配 0，含 48 条单独复核的间接调用。`data/rpc_names.json` 无改动。另计[基础协议](../src/hjyy/protocol/rpc_router.py)的 11 条入口，全服去重共 **2,248** 条。
- 沿用[原协议限制](wave_p12_p13_review.md)。`team_apply`、`team_invite`、`call_other_clients` 仅接收部分已知形式。基础协议的 `player_login` 额外允许双参数，`space_sync_not_download` 只接收单参数。
- [P11 后审计](lv1_129_post_p11_gap_audit.md)按原名逐项核对，A 类 56/56 表、107/107 请求，B 类 558/558 表、516/516 请求。合计 **614/614 表、623/623 C2S**，原审计清单的静态覆盖率为 100%，两项差集均为 0，未计入 P13 拒绝。下一步需在台服客户端复测 R5 七项、入口可达性与完整玩法。

# Playtest R2 审查

R2-A 至 R2-D 已按顺序无冲突合并。

## 合并和路由

基线 5e77ecc。合并提交 51483db、0674da6、1054ccb、c0c6e4e。台服 RpcCatalog 核对报告的 RPC 名称、索引和参数数量，25/25 匹配。Registry 从 492 增至 517，净增 25，重复 0，报告所列未注册调用剩余 0。A、B、C、D 分别新增 11、3、5、6 条。额外的 equip_rebuild_confirm 函数保留但未注册。

[路由核对日志](../runtime/HJYY-Dev/checks/playtest-r2-5zGgpt/routes.log)

## 审查要点

- 退队和踢人先释放操作者锁，再锁离队者并复核会话、副本。apply_exit_space 能处理无队伍的副本角色。没有跨玩家持锁等待。
- report_enter_action_end 仅记录一次怪物入场动作完成，不采纳位置，不改变单人或组队战斗状态。
- rpc_guild_pull_stub_data 支持两种真实关键字签名，拒绝非法组合。无帮派返回空数据和错误码。
- 邮件登录高水位和未读数一次读取。即时邮件、写库轮询和手动拉取按邮件编号去重。断线停止轮询，离线信件仍在库。
- 四种道具在同一事务保存称谓 32061、表情 748、永久头像框 137、书籍 830400 解锁并扣除道具。重复使用不扣物。旧档字段补齐用 setdefault 保留原值。
- 书籍首读奖励所需 reward_money 数据缺失，不发奖励、不伪造领奖标记。每日礼领取时间和傲剑选择已持久化。
- 手动退出经既有清理路径落盘并释放在线角色。任务追踪和商城刷新无独立回调声明，按需同步属性。报告第三节未发现还需补的独立回包。

本轮为 server-only draft，未操作实体手机、安卓客户端或原存档。

## 全量验证

单元测试通过 1276 项，失败 0，错误 0。

run_e2e 全量测试通过 1621 项，其中单元 1276、集成 93、端到端及模拟客户端自检 252，失败 0，错误 0。

[单元测试日志](../runtime/HJYY-Dev/checks/playtest-r2-5zGgpt/unit-final.log) · [全量测试日志](../runtime/HJYY-Dev/checks/playtest-r2-5zGgpt/all-final2.log)

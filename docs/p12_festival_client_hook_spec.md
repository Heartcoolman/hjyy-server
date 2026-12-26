# 独立测试副本的节日窗口适配

仅限台服 63.1.1.79 的独立测试副本，**server-only draft**。本轮只提供[适配模板](../scripts/festival_client_patch_template.py)，不运行客户端，不改安装包、表、系统时间或 DateTimeManager.now。

## 窗口约定

Avatar 的 activity_open_info 在 avatar/__init__.py:1186 和 other_avatar/__init__.py:357 的权限为 4。原版没有 GM 窗口声明。独立副本须在该容器接受整数入口键，值由 [窗口结构](../src/hjyy/sync/p12_festival.py) 定义，这是 SERVER_DRAFT_POLICY 测试扩展。原有字符串成员不参与判断。原配置仅收取属性不会自动点亮旧入口。
每项包括 start_ts、end_ts、exchange_until（Unix 秒，左闭右开）、phase、active_modes 与 shops。兑换期只列可兑换项目。入口消失即失效。修订号、批次、限购账本和私有奖励不上公共通道。服务端每次交易重新检查活动阶段。
由副本装配代码将 util 模块、manager 模块及实例、festival_service、sale_service 实例传给 install。read_windows 从本角色的 activity_open_info 读取快照，now_int 读取客户端已同步的整数时刻，timestamp_to_datetime 使用原有 DateTimeManager 方法。current_entrance 返回正在渲染的入口编号，无法确定时返回 None。均不执行表中表达式。

## 四处核对

| 位置 | 字节码依据 | 命中时的返回值 |
|---|---|---|
| 整个节日 | festival_activity_util:172–176，festival_activity_manager:226–247 | 返回两个年月日时分秒元组，保留 manager 按值导入的别名 |
| 子活动 | festival_activity_util:68–107，festival_activity_manager:978–987 | 前者返回 (True, 'doing')，后者返回布尔值 |
| 服务器编号 | festival_service:744–746 | 仅当前入口在运行时放行。1008、1009 共用 num_list，不能单凭列表推断 |
| 商城上下架 | festival_sale_service:56–89、337–362 | 仅在下发的 data_index 命中时返回剩余秒数，其他商品保留 onsell_time 和 offsell_time |

未命中时调用原函数。安装返回 changed 和 undo。收到窗口变更时调用 changed 清除已过滤过期入口的缓存。退出副本调用 undo 恢复绑定。尚未验证副本的动态键支持、界面刷新和真实玩家点击，不把模板单测当作客户端实测。

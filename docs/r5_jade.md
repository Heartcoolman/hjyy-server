# R5 博山明玉与宝石解锁（台服 63.1.1.79，server-only draft）

- character_property_info.py:872–914 查 new_attr_unlock[1]。19 级领取 sys_emails[128]，邮件标记仅用于查信。领取后 use_stuff_by_no 选背包内的博山明玉，stuff_service.py:1167、1125 发送 rpc_use_stuff(ID)。
- 物品 3169117 为 type=3、subtype=1，按钮 875 对应 function=146。按 new_attr_unlock[1].item 匹配，不能仅按按钮处理。同按钮的 397780 不解锁。stuff_items.buff_no 指向 buffs['3168150_1'].DMG_DC_FIRST=1。
- common_prop/attr.py:159 把 DMG_DC_FIRST 定为默认 0 的持久整数，flag=8。仅存角色属性，使用后与普通包扣一件同时提交。登录恢复时不从发信标记推断已激活。
- character_property_info.py:604、1080–1124 读取 DMG_DC_FIRST 及 STEADY、VARI 的振击和无咎。stuff_service.py:124–131、401–411 读取 IS_DMG_DC。character_property_info.py:653 检查锁图标，先发 imp_stuffs.py:14 的 rpc_stuff_operation_back(1, err, {'No': 编号})，再用 imp_attr.py:13 的 rpc_get_attr_back(Dict) 更新本人缓存。
- 台服 HD/bin_table/index135#0 中只有博山明玉的 jump_to=1。stuff_func.py:227–229 使用后立即再查 IS_DMG_DC，attr_service.py:87–96 写入缓存，stuff_service.py:963 按此标记筛选属性 115、116。R5 三次使用后都紧跟一次 73 字节属性查询，长度吻合，未记录字段名。
- 面板主动推送已同步的解锁字段需同时更新本连接的旧查询值，避免下一次镶嵌时再次发送相同的解锁通知。只维护已请求的字段。
- diamond_select.py:210–217 和 attr_name_consts[115,116] 分别对应振击、无咎。303279、303289 的 num_prop 均为 12。仅已穿戴且有效的装备贡献数值。avatar/equips.py:736–785 读取镶嵌的 gem_prop 和 num_prop。
- 本地处理约定：用真实 DMG_DC_FIRST 同时回答 IS_DMG_DC 查询与校验镶嵌，两个字段的服务端换算公式未在台服玩家公式图中找到。装备的已知数值计入面板稳定分项，不推算战斗概率和修为。使用门槛沿用领取等级，低等级返回 112006，重复使用保留余件。
- 未实现的普通物品使用走物品错误 105097。仅 type=2 且属于已接入外观子类的物品进入外观解析。R5 日志未记录实际使用物品编号，不能从 unknown_view 断定当时点的一定是博山明玉。

[隔离测试](../tests/integration/test_r5_jade.py)中，邮件领取后仍锁定，使用一件后两颗宝石可镶嵌。重启后振击与无咎各 12，取下虎眼石后为 0 和 12。重复使用、低等级和同按钮的其他道具不会误扣。尚未在手机验证。

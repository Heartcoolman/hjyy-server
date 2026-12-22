# 台服技能与商品查表契约

当前状态为 `server-only draft`。本页只说明台服 `63.1.1.79` 明文表能回答哪些问题。查询不创建角色状态，不发远程调用，不决定技能是否能施放、效果是否生效或商品是否可买。实际安卓客户端和实体手机尚未验证这些玩法。

## 数据来源和查询边界

使用用户提供的 `exported_tw_data/tables_index.json` 定位表，按 `exported_tables_manifest.json` 和 `TwData` 校验导出版本、行数及内容摘要。下文的 `index编号#位置` 均指清单中的 `HD/bin_table/` 索引。技能面板单独来自 `hexm/client/data/skill_panel.py` 的静态导出。查询只读现有 JSON，不运行客户端代码。所有引用的表均在原包内，`ExportRows` 拒绝与主包重名的补充表。

`GameplayCatalog(tw)` 接受已加载的 `TwData`。每次查询返回可序列化的普通字典，含 `status`、原始 `key` 和缺口列表 `gaps`。元组键和编号数组在结果中表示为 JSON 数组。主表行不存在、主键与行内编号不符或键类型不对时抛出 `TableError`。关联行找不到时保留原编号和缺口。原行没有的数值字段保持缺省，明确写出的 0 照常保留。

## 面板与技能

| 查询和表 | 已核对的键与字段 |
|---|---|
| `panel(school, slot)` | `skill_panel[(school, slot)]` 的 `id` 等于元组键，`school_id` 等于门派号。读取 `level`、`change`、`default_skill` |
| `avatar_skill_base`，index64#46 | 整数键等于 `id`，读取 `school`、`level`、`cd`、`common_cd` |
| `skill(skill_no, level)` | `skill` 的 index123#20 和 `skill_all` 的 index151#8 同用字符串 `sid`。用编号和等级按下划线连接，核对 `id` 和行内已有的 `level` |
| `operation_config`，index219#92 | 键 1 等于 `ID`，只展示 `skill_common_cd_time` |

`hexm/common/property_define/other_avatar/skills.py` 第 50–55、116–130、176–195 行展示槽位查询和冷却字段。客户端 `gui/controller/fuben/yinyangliu/yyl_yxh_fire.py` 第 72 行与 `gui/controller/guider/guider_skill_show.py` 第 79 行有编号加 `_1` 的查法。这两处只能证明对应的查表方式。

- 151 个槽位的默认技能都能找到整数基础行和 `_1` 明细行。面板 `(1, 0)` 的默认技能为 101，`(1, 1)` 的默认技能为 130。后者面板 `level=2`，返回的 `skill_sid` 是查到的 `130_1`。面板等级不能直接当作明细等级。
- 两份技能表各 2,790 行，逐键比较内容相同。所有键都以 `_1` 结束，1,691 行未提供独立的 `level` 字段。只精确匹配指定等级，查不到时不降级。2,138 个技能编号在 `avatar_skill_base` 中没有行。
- 结果用 `skill`、`skill_all`、`avatar_skill_base`、`operation_config` 分别列出原值。技能 `101_1` 的 `cd=0.5`，两份明细的 `common_cd=0.27`，基础行及公共配置对应值均为 0。537 处基础行与技能明细的 `common_cd` 不同。用 `common_cd_differs` 提醒调用者，不选取优先级。明细 `start`、`combo` 只显示编号，`combo_sid` 仅指同表中查到的关联行。

## 效果编号

`buffs` 的 index230#0 含 22,273 行，按 `sid` 查，字段 `No` 反映效果编号。客户端 `entity_new/component/buff/buff.py` 第 1303 行使用编号和等级拼接。查询按 `No` 汇集已有键，不把技能等级套给效果。316 条效果记录缺少独立 `level`，原始键仍在。

从技能原行的 `with_buff`、`skill_begin_buff`、`add_buff`、`remove_buff_skill_begin`、`skill_buff_connect`、`forbid_self_buff_list`、`forbid_buff_list` 七个整数数组以及单个整数 `forbid_buff_no` 取编号。`effects` 逐项保留来源字段、`No`、候选行数和唯一可查的行。只展示该行已有的 `sid`、`No`、`level`、`state_type`、`type`、`rm_cond`、`zq_rate_up`。这些是静态交叉引用，不构成施加、移除、禁用、持续时间或伤害规则。

- `101_1.with_buff` 指向 1041，只有 `1041_1` 一行。`131_1.with_buff` 指向 1020，有 200 个等级候选，返回 `row=null` 并标记 `multiple_buff_levels`。
- `217_1.skill_begin_buff` 含 2008，当前 `buffs.No` 查无此号。该字段共有 333 个引用，其中 328 个能按编号匹配。其余保留 `missing_buff`，不替换成 `buff_setting`。后者位于 index163#46，用整数 `id` 记录分类配置。
- `60100_1.skill_begin_buff` 中的 0 没有对应行，原值仍留在 `effects` 中。`100001_1` 缺少独立的等级字段和基础行，原始 `sid` 可以查询，两处缺口分别保留。
- `310_1.forbid_buff_no` 为整数 30541。`1001012_1.forbid_self_buff_list` 含 540016，`forbid_buff_list` 含 540018 和 540016。这三项字段在 5 条技能中共出现 7 个编号引用，每次都能按 `buffs.No` 唯一匹配。相同编号在不同字段出现时按来源分别保留。
- 6 条 `kill_with_buff` 和 4 条 `grey_buff_charge_level` 含成对的值，暂时只显示未解释的字段名。例如 `60377_1` 中的数组为 `[112727, 20]`，不能将其中每个整数都当成效果编号。表索引另列 `school_skill` 的 index86#32 和 `hexm/client/data/hit_points.py`，本次 73 张表中未附这两张。没有据此推算命中或门派技能结算。

## 商品、币种及物品

`goods(shop_item_key)` 精确读取 `npcshop_items` 的 index13#0，键等于 `goods_no`。结果的 `goods` 按原行提供 `npcshop_np`、`prop_equip_no`、`currency_type`、`price`、`currency_type2`、`price2`、`need_token_type_num`、`level_limit`、`school_limit`、`limit_time`、`limit_max`、`skip`。未推断商店归属、限购周期、余额字段或扣款顺序。

客户端 `gui/controller/daibi_exchange/daibi_exchange_detail.py` 第 44、60–62、77 行按商品号查价格、币种及额外条件，再读 `wealth_token_definition` 的 `token_name`。币种表位于 index84#32，主键为 `token_id`。结果中的 `token` 和 `token2` 分开列出可核对的编号和名称。

- 8,398 件商品中，4,182 行的第一币种可查，4,198 行查不到对应币种。商品 347 的 `currency_type=301032` 虽也出现在普通物品表中，仍保留 `missing_token`，不推断它可支付。商品 3047 的币种 0 是有效键。
- 另 18 件只写第二组币种和价格，均能查到第二币种。商品 2595 的 `currency_type2=36`、`price2=20000`，第一组的缺口保留。25 行带 `need_token_type_num`，例如商品 2463 的原数组为 `[1035, 288]`，未决定如何扣除。
- 客户端 `service/mid_autumn_visit/mid_autumn_visit_service.py` 第 195–201 行展示按同一物品号依次找装备、普通物品和任务物品。将商品的 `prop_equip_no` 与这三张表的原始键比对，`item` 保留命中表名和编号，以及原行已有的 `type`、`subtype`、`level_require`、`wraplimit`、`bind_type`。这是模板对应关系，不能证明商品的实际发放方式。

| 物品模板 | 键 | 匹配商品行 | 可复核的商品号 |
|---|---|---:|---:|
| `equips`，index53#0 | `id` | 282 | 1 |
| `stuff_items`，index135#0 | `no` | 3,435 | 81 |
| `task_stuffs`，index105#24 | `no` | 65 | 11 |
| 三张表均无对应项 | 保留原 `prop_equip_no` | 4,616 | 3 |

商品 1 的模板号为 101001，能查到装备，币种为 3，价格为 1000。`skip=1` 与可否交易的关系仍需客户端证据。没有商品同时匹配多张模板表。2,459 件商品既缺物品模板又查不到第一币种，2,032 件商品在上述字段中没有查询缺口。这些数量不能当成可购买的商品数。

## 离线复验

在服务端目录运行以下命令，使用本地台服明文表，无需启动游戏或联网。

```sh
PYTHONPATH=src:. python3 -B -W error::ResourceWarning -m unittest -v tests.unit.test_gameplay_catalog
```

本轮 11 项测试通过。151 个技能槽、2,790 条技能和 8,398 件商品合计 11,339 次查询，逐条转成 JSON 再读回，结果一致。技能中有 21 条涉及多个效果等级，5 条有查不到的效果号，10 条有尚未解释的组合字段。以上数字按技能行计数，各类缺口独立统计。

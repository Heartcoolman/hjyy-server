# 台服外观查表与本地试穿

本轮只处理门派发型、门派衣服、时装发型和时装衣服。使用用户提供的 63.1.1.79 明文包。服务端直接查原表，试穿只返回拟替换的公开字段。它不会发物品、消耗物品、解锁外观或写存档。

## 先选角色和套装

表中每个编号都对应一个明确的用途。外观号用来穿脱。物品号用来核对来源。套装号只用来查询该套的成员。

| 套装号 | 发型和衣服的外观号 | 来源物品示例 | 华山可用体型 | 云梦可用体型 |
| --- | --- | --- | --- | --- |
| 38 | 160、161 | 201099、202099 | 1、0 | 0、2 |
| 43 | 175、176 | 201043、202043 | 1 | 无 |
| 45 | 181、182 | 201045、202045 | 0 | 0、2 |
| 5 | 15、16 | 201008、202008 | 1、0 | 无 |
| 7 | 25、26 | 201005、202005 | 无 | 0、2 |

三套时装的 6 个外观号合计有 9 个非空模型引用。查表可以确认引用存在，模型能否被当前客户端加载仍需实测。

## 服务端如何使用

~~~python
from hjyy.services.outfits import Outfits

catalog = Outfits(world.tw)
nos = catalog.suit(38, base=base)
sources = [catalog.eligible_items(base, number) for number in nos]
proposal = catalog.plan(base, owned, worn, nos)
catalog.validate(base, owned, proposal)
~~~

- 由本地服务端从当前角色取出 base、owned 和 worn。owned 是这个角色已获授权的外观号集合。不能直接拿请求参数、查询结果、物品编号或另一角色的清单当授权。旧测试衣柜与真实外观分别保存。
- worn 是当前角色的 equip_views.dress_views。试穿时只检查 proposal。真正提交时，外层事务只替换该字段，保留 hide_weapon 等其他字段。脱下时调用相同的 plan 并传入 take_off=True。失败会抛出 OutfitError，reason 给出原因，原状态不变。
- 本地实验暂用外观号作为 dress_views 的整数键，每项只含 index，暂取 view_type。M2_GAMEPLAY_DATA_SPEC.md 第 88 行确认了 Map、公开范围和 index 的默认值 −1。实际键与部位的对应关系仍需界面验证。暂不生成 dress_pos、染色值和挂点偏移。

## 如何核对每条数据

1. 从 equip_view_suits 的 item_ids 取外观号，再从 equip_views 的 view_suit_id 反查。共有 6 套同时列出两组体型。传入 base 时，suit 按门派和体型选择一组，避免同一部位重复。
2. 用 school_show.bodytype 验证角色组合，再读外观自身的 school_require 和 body_require。按 M1_WORLD_AOI_SPEC.md 第 42 至 64 行，体型 0、2 对应女性，1、3 对应男性。一个门派可同时开放两种性别，不能用门派的单个 sex 值替代体型表。
3. info 返回的 unlock_stuff_no 来自 equip_views，mapped_items 来自 equip_view_to_items。verified_items 只保留双方都列出且 stuff_items 编号一致的物品。比如 175 的反查项也列出 201045，但 175 的直接来源并没有它。eligible_items 还会检查物品类型、发衣子类、门派、体型与等级。通过这些检查只能确认来源符合本实验的规则。
4. 按 cloth_classify.exclusion_category_id 处理互斥。部位 1 与 6 互斥，2 与 7 互斥。同批请求包含冲突部位时整批失败。新衣替换旧衣时保留其他部位。缺少模型引用、缺少可交叉核实的来源或另有预览限制的条目仅供查询。

## 已核对的消息和颜色字段

明文包 rpc_catalog_full.json 的 by_name 记录了 rpc_dress_equip_view 和 rpc_take_off_equip_view 各有一个、两个位置参数两种调用。M2_GAMEPLAY_DATA_SPEC.md 第 391 行给出常规调用的 Nos 与 from_src。套装调用 rpc_dress_view_suit 有一个参数。from_src 不能授权衣物。

同一份目录记录了 rpc_equip_view_hide_weapon_back 和 rpc_equip_view_switch_standing_back 各接收一个整数 err，rpc_cloakroom_event_back 接收一个字典 msg。未找到穿脱或染色专用的成功回包声明。rpc_equip_view_dyeing 有三个上行参数，rpc_hair_dyeing_unlock 和 rpc_hair_dyeing_use 分别有三个和两个，rpc_unlock_dyeing_plan 与 rpc_use_dyeing_plan 各有两个。这些数量不足以推断参数值或解锁条件。

cloth3_color 仅有 1593、1632 两行，记录叠色、饱和度和强度参数。cloakroom_hair_dyeing 六行只有方案号和收藏值。两张表均未给出角色已解锁的颜色，所以本轮试穿不生成颜色。

## 离线复验

在服务端根目录执行以下命令，无需运行客户端或服务端进程。

~~~sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest -v tests.unit.test_outfits
~~~

测试读取 3,306 个外观和 543 套组合。以测试内独立授权遍历 22 种门派体型，共 11,946 次。按首次拒绝原因计，3,642 次门派或体型不符，7,868 次缺少可核实的预览条件，216 次缺少可核实的来源。其余 220 次均完成试穿、复核和脱下，覆盖 53 套发衣组合、2 套单件衣服、108 个外观号与 120 个来源物品号。华山两种体型各通过 18 套，云梦两种体型各通过 14 套。以上数字只表示本地规则下的查表结果。

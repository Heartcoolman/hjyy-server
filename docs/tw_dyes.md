# 台服 63.1.1.79 衣柜、染色和武器

## 衣柜可见的限时武器（server-only draft）

- `cloth_new/cloth_utility.py:919–965` 的 `get_datas` 会跳过 `is_show` 为真的行。203043 和 203045 对应的 177 和 183 都被过滤。保留其既有解锁记录。衣柜方案另走 `ClothMain:607–621` 的存储请求，`uwsgi_http_helper:175–185` 离线重试失败返回 1，`text_msg[1]` 为“未知错误”。
- `cloth_utility:1700–1740,1781,2835–2856` 及 `clothes3/cloth_util:393–415` 以 `has_views[str(No)]` 读到期秒数。仅值为 1 且 `is_independent=1` 时读 `common_expire_ts`。直接计日的 `unlock_mode=1` 用 `add_time_num` 天，仅记该外观的绝对到期时间。重复激活不叠加，公共时长和续费未实现。
- `stuff_items` 与 `equip_views`、`equip_view_to_items` 双向验证后，75 个可见武器来源有直接 `meshes` 映射，均为 30 天。华山 203023→63、203003→33，云梦 203025→68、203005→28。`equip_view_change_data` 对应两个门派的变体，`view_set` 25 或 37 未列入这些外观的 `view_suit_id`，不联动解锁。`EquipService:878–882` 仅提交所选外观，武器占同一 4 号槽。

## 既有外观和染色约定

- `cloth_classify[4]` 为武器，101 个解锁关联项的 `stuff_items.subtype=3`，例如华山 203043 对应 177。仍须核对源物品、门派、体型、拥有期限及互斥槽位。`EquipService:876` 传隐藏开关，`other_avatar/equip_views:43` 定义布尔值，`imp_equips:38` 回传单个整数错误码。
- `ClothColor:1234–1237,1627–1638,1850–1874` 提交物品外观号、从 0 开始的方案索引及三个 0 至 1 的滑杆值。`cloth_util:288–298` 本人使用当前体型及实际外观号。`common_color:128–144,217–248,274–321,502–561` 给出颜色矩阵、黑白区间统计、预览和公开渲染数据，`misc:3395,3631` 按体型门派选取模型引用，按半径及色差选消耗，`ClothColor:201,1334` 默认距离类型为 2。
- `ClothColor:1380–1396` 以数字外观号读 `equip_views.dyeing`，私人方案和费用按 `avatar/equip_views:33–37,147` 存储。仅佩戴中的 `dyeing_param` 和 `dyeing_color` 可公示。普通染色退出染坊调整期，依据 `text_msg[222212]` 与 `ClothColor:1857–1877`，不实现家园染坊、特殊发色或付费元宝解锁。
- `ColorPlanChoose:224–239` 按当前数量加一查 `cloth_color_plan_cost`，`money_consts:12–16` 指定 3 对应 gold，2 对应 silver。`equip_consts:36–38` 和 `EquipService:429–446` 定义回调事件 7、8、9，`ClothColor:719–729` 读取 data.view_no。

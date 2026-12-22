# 台服 63.1.1.79 衣柜、染色和武器

- `cloth_classify[4]` 为武器，101 个解锁关联项的 `stuff_items.subtype=3`，例如华山 203043 对应 177。仍须核对源物品、门派、体型、拥有期限及互斥槽位。`EquipService:876` 传隐藏开关，`other_avatar/equip_views:43` 定义布尔值，`imp_equips:38` 回传单个整数错误码。
- `ClothColor:1234–1237,1627–1638,1850–1874` 提交物品外观号、从 0 开始的方案索引及三个 0 至 1 的滑杆值。`cloth_util:288–298` 本人使用当前体型及实际外观号。`common_color:128–144,217–248,274–321,502–561` 给出颜色矩阵、黑白区间统计、预览和公开渲染数据，`misc:3395,3631` 按体型门派选取模型引用，按半径及色差选消耗，`ClothColor:201,1334` 默认距离类型为 2。
- `ClothColor:1380–1396` 以数字外观号读 `equip_views.dyeing`，私人方案和费用按 `avatar/equip_views:33–37,147` 存储。仅佩戴中的 `dyeing_param` 和 `dyeing_color` 可公示。普通染色退出染坊调整期，依据 `text_msg[222212]` 与 `ClothColor:1857–1877`，不实现家园染坊、特殊发色或付费元宝解锁。
- `ColorPlanChoose:224–239` 按当前数量加一查 `cloth_color_plan_cost`，`money_consts:12–16` 指定 3 对应 gold，2 对应 silver。`equip_consts:36–38` 和 `EquipService:429–446` 定义回调事件 7、8、9，`ClothColor:719–729` 读取 data.view_no。

# 台服 63.1.1.79 宝石背包与商会

- `common/property_define/avatar/__init__.py:469` 的 `diamond_stuffs_data` 掩码为 10，仅本人可见并持久保存。
  `avatar/stuffs.py:685,766–767` 中 DiamondStuffs 继承 NormalStuffs，使用 NormalStuff 值。
  `avatar/stuff_base.py:16–17` 的 index 缺省为 -1，bind 缺省为 0。只使用现有普通物品的字段子集。
- `common/consts/stuff_consts.py:19,126,540,641,988` 定义物品类型 303、子类 3、背包名和容量配置编号 6。
  `stuff_config[6].initial_num` 为 200。按 `stuff_item_no_to_type[no].stuff_type` 路由并反查 `stuff_items`。
  298 项均有 gem_level、gem_prop、num_prop 和 9999 叠放上限。501025 同为子类 3，实际在普通包。
- `StuffService:789–795,1010–1019` 按 ID、No、index、wrap_count、bind 读取宝石，按模板汇总数量。
  `container/item.py:47,63` 和 `container/bag.py:316,340,382,456` 对应 wc 与已占格数。存档格号从一开始，客户端从零开始。
  `StuffService:1462–1471` 区分按物品实例列表合并与按背包类型整理，整理只操作指定的背包。
- `DiamondShopService:31–63,101–107` 从商会读取价格。81 种宝石有可见报价。买卖与限购沿用[商会协议](tw_chamber.md)。
  `diamond_sell_float.py:492–508` 的批量出售逐项发送模板号、数量和 -1，价格由服务端按实表决定。
  仅对宝石卖出识别这个标记。普通报价请求和单笔买入仍须校验价格。没有新增交易流水号。
- 离线选择沿用已有背包的先填原格再取空格。旧测试档缺少宝石包时按原格顺序移入宝石并保留实例键、数量和元数据。
  已有独立包却发现跨包冲突、非法叠数或格位时拒绝恢复。只对授权的隔离测试副本使用本机 `@add` 发放。

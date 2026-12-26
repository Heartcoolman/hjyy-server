# 台服 63.1.1.79 R4 物品与秘籍（server-only draft）

- common/stuff_misc.py:151–180 取真实物品类型，common/consts/stuff_consts.py:526–540 读取 stuff_item_no_to_type[No].stuff_type，636–676、785–860 映射包名。只接已有存储和同步定义的包。未接线的活动、技能、宠物等分类沿用原逻辑。
- stuff_items 中 type=32 且 subtype=20/21 的 247 行均指向类型 32。320000 是 type=3 的经验占位，320999 未设 wraplimit，按 container/item.py:47 缺省一件。stuff_config[5] 初始 30、上限 2000。avatar/stuff_base.py:16–34 的 bind 决定能否合叠。
- collect_toy_service.py:82–84 发 gm_add_stuff 后再发 tianji_collect_toy。toy_items 属于可收藏清单，普通发放仍按物品类型，收藏成功才写 toy_stuffs_data。
- common/property_define/avatar/__init__.py:478、651，secret_book.py:231–235、287–293 声明本人持久化两根、current_plan=1、dunwu_total_times=0。last_switch_ts 仅服务端。方案数和冷却取 secret_book_plan_config[1]。
- stuff_func.py:467–512，stuff_service.py:679–682、1494–1501 按编号选包，无包时返回 None。整本打开激活页，碎片由 secret_book.piece_type 反查 id，绑定时先确认。
- secret_book_service.py:25–51、138–159、172–202、289–295 合成、激活传整本编号，保存传方案号和实例 ID 到槽号的映射，切换传方案号，升级、突破传实例 ID。imp_secret_book.py:13 回 action、err、extra_data。
- 本地迁移保留原有实例，按绑定和元数据补叠、补空槽。原容量用尽时只为历史物品按五格扩至足够，超过表上限则放弃整次写入。新发奖仍严格受当前容量限制。

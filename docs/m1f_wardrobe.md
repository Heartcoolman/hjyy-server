# M1f 物品和衣柜的离线验证

本页保留早期离线实验的复现记录。旧场景和衣柜只在独立回归测试中使用。当前实验服以[台服归档字段和验证边界](tw_contracts.md)为准。

这组测试只使用自建物品和颜色，验证角色数据能否正确更新、保存和恢复。没有导入游戏资源，没有启动客户端。这里的预览指一份可与场景数据逐项核对的外观字典，画面效果留待整批联调。

## 数据依据和本地设定

研究目录的 `M2_GAMEPLAY_DATA_SPEC.md` 第 88、101–105、129–131、268、391 行区分了物品实例、模板号、格位和外观号，也说明了公开外观和个人背包的可见范围。`M1_WORLD_AOI_SPEC.md` 第 150、157 行要求保护本人数据，保持物品键的类型。

普通背包取类别 2。研究文档第 161、169 行记录的 15 格是读表样例，本页旧测试曾用 15 格。现已核实普通包实际读取 stuff_config[2]，初始为 40 格。物品 1 的堆叠上限沿用 `tests/fixtures/world.json` 的测试行。其余规则都写在标有 `test_only` 的 `tests/fixtures/wardrobe.json`，只能在 Python 模拟环境使用。

| 测试券 | 外观号 | 部位 | 可选色号 |
| --- | --- | --- | --- |
| 91001 | 92001 | 时装 | 1、2 |
| 91002 | 92002 | 发型 | 1 |
| 91003 | 92003 | 饰品 | 不可染色 |
| 91004 | 92004 | 发型 | 2 |

每种券最多叠 5 张。测试中的部位索引、券和外观的对应关系、染色列表里的红绿蓝三个分量都是本地约定。没有证据能把这些编号用于安卓客户端。

## 业务调用

调用方提供当前角色的原生字典。下例只在内存中运行。

```python
from hjyy.services.wardrobe import Wardrobe

catalog = Wardrobe.load()
data = dict(normal_stuffs_data={}, equip_views={'hide_weapon': False})
catalog.apply(data, 'grant', 91001, 7)
catalog.apply(data, 'unlock', 92001)
catalog.apply(data, 'dye', 92001, 2)
preview = catalog.preview(data, 'wear', 92001)
catalog.apply(data, 'wear', 92001)
assert preview == catalog.public(data)
catalog.apply(data, 'weapon', 1)
catalog.apply(data, 'off', 92001)
catalog.apply(data, 'reset')
assert data['equip_views'] == {'hide_weapon': False}
```

发放时按格位顺序补满已有堆叠，剩余物品放进最早的空格。消耗用 `apply(data, 'consume', instance_id, count)`，实例清空后归还格位。新发放的实例号单调增加，旧实例的操作不会误扣后来放进同一格的物品。

每次解锁扣一张对应的券。重复解锁、缺券、容量不足、穿戴未解锁外观和非法染色都会抛出 `WardrobeError`，原字典不变。同一部位只穿一件，换发型保留另一款的颜色。武器参数 1 隐藏，0 显示。`reset` 清除试穿的部件并恢复首次使用衣柜时的武器状态，解锁和染色记录保留。

## 保存与可见范围

私有根 `wardrobe` 使用规则 `WARDROBE`，保存下一个实例号、初始武器状态、原先是否有穿戴集合，以及解锁外观号到色号的映射。色号 0 表示未染色。背包沿用 `normal_stuffs_data`，实例键与 `index` 分开。旁观者只收到 `equip_views` 允许公开的字段。未穿戴的外观即使换色也不会产生旁观更新。

公开根复用 `AVATAR.children['equip_views']`。穿戴的外观号和部位持久化，`dyeing_color` 仅用于显示。读取存档后，对合并好的原生字典先调用 `catalog.restore(data)` 补回颜色，再调用 `catalog.validate(data)` 校验后发布。已有衣柜的存档如果出现重复格位、未知外观或颜色不匹配，恢复会失败并保留原数据。

旧存档没有 `wardrobe` 时，加载和校验都跳过衣柜。首次成功操作才建立私有根。遇到已有但不受本表管理的穿戴记录时，拒绝改写，避免覆盖。服务端的操作去重、数据库事务、客户端身份检查和消息发送由外层处理。

## 双人验证

本机控制台必须显式启用 `Console(world, test_inventory=True)`，目标必须是 Python 测试角色。可依次输入 `@wardrobe grant 91001 7`、`@wardrobe unlock 92001`、`@preview wear 92001`、`@wardrobe wear 92001`、`@wardrobe dye 92001 2`、`@wardrobe off 92001` 和 `@wardrobe reset`。两人在线时在每条命令前加 `@as 当前角色编号`。每笔新操作使用独立的操作号，只有重试同一笔操作才复用原号。

服务端只在穿戴变化时给旁观者发送公开字段。最后一件脱下后，Python 端按整组替换清掉旧服饰。切图加载期间可以提交多条变更，待落地一次发出最终外观。如果加载时断开，下一次登录按已保存结果恢复。预览返回拟穿戴的公开数据，选角页仍显示原来的创角外观。安卓实验服不开放测试券、试穿或本地色号。混合测试中，带模拟衣柜的角色不进入安卓端的可见名单。

## 复验

在服务端根目录运行以下命令。单元测试包含 300 次固定随机的发放与消耗。集成测试在临时目录创建 SQLite 数据库，核对旁观差量、关闭重开、重复操作和组合命令失败后的回滚。

```sh
PYTHONPATH=src:. python3 -B -m unittest -v tests.unit.test_wardrobe tests.integration.test_wardrobe tests.e2e.test_wardrobe_flow
```

[20 项本机测试](../runtime/HJYY-Dev/checks/m1f-wardrobe/wardrobe-flow.log)包括 12 项单元、5 项存档集成和 3 项[双人端到端测试](../tests/e2e/test_wardrobe_flow.py)。[连续游玩](../tests/e2e/test_tour.py)另测了加载中换装、换角和重登。尚需核对安卓实际物品模板、预览、穿脱、颜色格式和最后一件脱下时的表现。

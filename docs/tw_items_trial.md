# 金陵物品页的离线复核

**台服 63.1.1.79，2026 年 12 月 22 日，server-only draft。** 离线安卓模拟器里，两名角色都打开过衣服和头饰预览。五个指定操作时段内各有一条使用请求的采样记录，均匹配当前角色已有的物品。重启前后保存的背包摘要一致。没有证据表明实际使用成功、解锁外观或完成穿戴。数量显示也仍有差异。

[复验脚本](../scripts/verify_tw_items_trial.py)默认只向终端输出一行脱敏 JSON。[本轮结果](../runtime/HJYY-Dev/checks/tw-live/item-trial.json)中的 `verified` 只表示现有资料相互吻合。脚本不接触设备、存档或网络，不输出会话号、角色标识、物品实例键、坐标、原始请求和账号资料。

在服务端根目录执行以下命令即可复验。需要另存时，第二条命令要求目标文件尚不存在。

```sh
python3 -B scripts/verify_tw_items_trial.py
python3 -B scripts/verify_tw_items_trial.py --out runtime/HJYY-Dev/checks/tw-live/item-trial-rerun.json
```

## 五个操作时段

脚本读取 `runtime/HJYY-Dev/checks/tw-live` 下同名的 `.start` 和 `.stop`，在 `catalog-server/logs/unknown_rpc.jsonl` 中同时按时间、会话和方法查找。每条样本均来自游戏内的 PlayerAvatar，使用 `rpc_use_stuff`，带一个字节串位置参数，没有关键字参数。方法编号、方向和一参调用来自明文 `rpc_catalog_full.json`。日志行号从 1 开始。

| 操作截图 | 角色组 | 日志行 | 会话内第几次 | 匹配模板 | 候选外观 |
| --- | --- | --- | --- | --- | --- |
| [94](../runtime/HJYY-Dev/checks/tw-live/shots/94-use-202043.png) | 甲 | 580 | 1 | 202043 | 176 |
| [96](../runtime/HJYY-Dev/checks/tw-live/shots/96-use-201043.png) | 甲 | 582 | 2 | 201043 | 175 |
| [98](../runtime/HJYY-Dev/checks/tw-live/shots/98-use-task.png) | 甲 | 585 | 4 | 700203 | 任务物品，无外观 |
| [111](../runtime/HJYY-Dev/checks/tw-live/shots/111-use-202045.png) | 乙 | 666 | 1 | 202045 | 182 |
| [113](../runtime/HJYY-Dev/checks/tw-live/shots/113-use-201045.png) | 乙 | 668 | 2 | 201045 | 181 |

[服务端采样逻辑](../src/hjyy/gateway/session.py)只为同一方法的第 1、2、4、8 等次调用记录详情。甲组第 3 次没有独立样本，不能推断它的参数。五个时段各有一条记录，不能据此断言总共只点了五次。81、82、85 的时间窗内没有匹配的使用样本，不能据此排除其他上行。其余没有独立起止文件的截图只参与图像核对。

[归属检查](../src/hjyy/diagnostics/observations.py)先确认会话绑定当前玩家，再在本人普通包和任务包中按实例键查找。只有恰好一处命中才记为 `owner_item`。脚本核对该标记、容器、模板以及另一角色的独立背包摘要。原实例键已脱敏，不能从日志还原每次点击的具体实例。

甲乙两组服饰都交叉核对了 `stuff_items.shape_meshes_list`、`equip_views.body_require`、`equip_views.unlock_stuff_no`、`equip_view_to_items.unlock_stuff_no` 和 `school_show.bodytype`。甲组衣服与头饰同时匹配体型 1、3，乙组同时匹配 0、2。表中一个来源物品可列出多种体型。现有报告没有直接给出每个角色的体型数字，只能证明两组候选范围和本人使用时的反查结果相符。

## 重启和背包摘要

脚本只读操作日志前 140 行及上述采样日志前 814 行，后续追加记录不会改变本轮范围。核对的七份会话报告为 `report-a-id`、`report-a-check`、`report-b-check`、`report-b-confirm`、`report-b-tracking`、`report-b-tracked-login`、`report-a-doing`。它们均标记 `simulated=false`，状态记录以 IN_GAME、CLOSED 结束，报告的服务端错误数为零。结合安卓截图可以将这批观察归于离线模拟器，不能算作实体手机实测。

两次双角色同时在线时，各自的会话报告都记录了另一角色进入视野。命令日志中的在线清单、临时编号和属性版本也与相邻背包摘要对应。重启后临时编号会复用，因此不能仅凭相同编号认定为同一角色。

- `commands.jsonl` 第 106、119、128、134 行记录控制台启动提示和空在线清单。第 107、117、120、139 行用于核对随后在线的角色和属性版本。
- 甲组第 108、114、118、140 行的普通包六叠、任务包两叠完全相同。普通包按格位为 331141 × 3、313001 × 9,999、314001 × 4、313001 × 7、201043 × 1、202043 × 1。任务包两格分别为 700203 × 1。
- 乙组第 109、111、115、121、125、129、135 行的普通包均为 201045 × 1 和 202045 × 1，任务包为空。两组所有摘要均检查实际模板、单叠上限、格位唯一性及表中容量。

`net_quantity_change=0` 表示所列快照的模板、格位和数量没有净变化。它支持这次试验中物品仍在包内的结论。命令日志缺少逐条时间戳，快照也没有稳定角色号和实例键，不能证明每次点击前后都毫无中间变化，更不能确认重启后仍是原实例。

## 人工看图与脚本核对的区别

本轮人工查看了 13 张截图的物品和人物区域。脚本仅比对已审阅原图的 SHA-256 摘要，不能自动识别服饰、图标和数量。更换图片后需要重新审阅，不能直接把新摘要当作通过依据。

- [81 衣服详情](../runtime/HJYY-Dev/checks/tw-live/shots/81-clothing.png)能看到使用入口和预览入口。[82 衣服预览](../runtime/HJYY-Dev/checks/tw-live/shots/82-outfit-preview.png)显示青白长衫，[85 头饰预览](../runtime/HJYY-Dev/checks/tw-live/shots/85-hair-preview.png)显示头饰和不同发型。
- [93 普通包](../runtime/HJYY-Dev/checks/tw-live/shots/93-slot0.png)的六个图标从首格开始，前四格角标均显示 1。94 和 96 仍能看到这些图标。[97 任务包](../runtime/HJYY-Dev/checks/tw-live/shots/97-task-slot0.png)与 98 都能看到两个任务物品图标和 0/25。不能由图标推断真实总件数。
- [109 乙组普通包](../runtime/HJYY-Dev/checks/tw-live/shots/109-female-bag.png)能看到两件物品。[110 衣服预览](../runtime/HJYY-Dev/checks/tw-live/shots/110-female-clothing.png)和[112 头饰预览](../runtime/HJYY-Dev/checks/tw-live/shots/112-female-hair.png)分别显示衣服、发型和头饰变化。111、113 回到物品界面后仍显示两件物品。预览画面不能证明其他玩家看到变化。

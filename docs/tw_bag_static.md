# 台服背包的角标、格数和实例

适用版本为 `63.1.1.79`。这份记录核对用户提供的归档读取器返回的内存代码对象、嵌套方法、指令参数和源行。只读归档，未运行客户端代码，未将字节码或反汇编写到磁盘。首次记录时，客户端仍显示每叠 1 件和已用 0 格，状态为 `server-only draft`。

## 两个计数的来源

下面的目录均相对 `hexm/`。查证时扫过 `client/gui/controller/bag_new/` 的全部 53 个模块，选择主背包中实际填充图标和底栏的分支。批量处理、临时背包、仓库各有独立入口。

* `client/gui/controller/bag_new/bag_item.py` 的 `BagItem._handle_normal_stuff` 第 127 至 128 行、`_handle_task_stuff` 第 202 至 203 行先设物品卡片，再把 `stuff.wrap_count` 传给 `show_number`。两个分支都用实例数量。
* `common/property_define/avatar/stuffs.py` 第 180 行的 `NormalStuff` 继承 `StuffBase`，`avatar/stuff_base.py` 第 14 行让它继承 `Item`。`stuffs.py` 第 409 行的 `TaskStuff` 直接继承 `Item`。`common/container/item.py` 第 60 至 63 行给 `wrap_count` 定义了只读访问器，取映射键 **`wc`**，缺省值为 1。第 31、40、45、50 行分别读 `No`、`ID`，给出每叠占 1 格，从模板的 `wraplimit` 读取上限。`last_wrap_count` 是另一个访问器。
* `client/gui/controller/bag_new/bag_main.py` 的 `_get_data_and_rule` 第 1434 至 1442 行按当前类型找包名，通过属性服务取包。`common/consts/stuff_consts.py` 第 636、638 行分别指向 `normal_stuffs_data` 和 `task_stuffs_data`。`_fetch_data` 第 1446 至 1454 行将 **`data.count` 与 `data.capacity`** 写进背包底栏，之后才按分类或普通模式取格子。
* `common/container/bag.py` 的 `Bag` 第 23、24 行声明 `capacity` 和 `count`，均为本人可见、持久化。`count` 默认 0。第 211 行剩余格数为容量减已用格数。`add` 第 316、340 行在新增实例时增加占用，`rm_item_by_No` 第 382、411 行和 `rm_item_by_ID` 第 456 行在整叠移除时减一。`get_item_count_by_No` 第 142 至 148 行另按模板合计件数。合叠后格数不随件数增加。
* `common/property_define/avatar/__init__.py` 第 397 至 398、468、477 行把上述两种包声明为仅本人可见、持久化。`stuffs.py` 第 490 至 492、684 至 689、835 至 839 行给出包继承关系和动态值类型。任务包的 `total_count` 是单独的映射，不是底栏读取的字段。`stuff_config` 第 2、3 行初始容量为 40 和 25。`NormalStuffs.get_sys_d_initial_cap` 第 713 行明确取第 2 行。任务包容量另有 [安卓截图](../runtime/HJYY-Dev/checks/tw-live/shots/76-task-capacity.png)。
* `bag_main.py` 第 1461 至 1497 行取实例、按 `index` 排序，从 0 开始补空格，跳过 −1，卡片用 `ID` 和 `No`。已实测[普通包第一格](../runtime/HJYY-Dev/checks/tw-live/shots/93-slot0.png)和[任务包第一格](../runtime/HJYY-Dev/checks/tw-live/shots/97-task-slot0.png)。

## 对本机服务端的约束

只对有真实 `capacity` 的两个本人包做发送转换。每个已校验的实例输出 `ID` 等于实例键、`index` 等于本机格号减 1、`wc` 等于存档 `wrap_count`。包级 `count` 按实例条数计算，排除容量等元数据。存档保留原有格号与数量字段，发送时统一计算派生值，避免删除、合叠、重登后出现两份不同的计数。旧样本中未设置容量的模拟器数据不走该转换。其他玩家不接收两个背包。

复验需分别确认空包、合叠、满叠后新增实例、整叠移除和重登。现有实验角色有 6 叠普通物品，其中前四叠为 3、9999、4、7 件，另有 2 叠任务物品。以真实界面为准，预期底栏分别显示 6/40 和 2/25。数字较大时还要核对客户端自身的显示格式。

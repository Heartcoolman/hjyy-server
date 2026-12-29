# 台服补充表的来源和复建

> 本页保留各阶段的技术记录和当时的验证范围。当前启动方式见[首页](../README.md)，随仓库发布的表见[数据说明](../data/README.md)。

台服 `63.1.1.79` 的主包有 73 张表，另有 39 组、192 张补充表。合入 [M2 扩展表](tw_m2_contracts.md) 的 23 张表并去除重复的 `move_speed` 后，共 287 张。用 `python3 -B scripts/verify_tw_tables.py --extra --m2` 校验完整目录。复建只核对离线数据，不能证明安卓客户端已经跑通相关玩法。

## 装备成长、邮件与副本

以下三组只使用 `bin_table`，主键均为整数。锁定清单中的来源、行列数和主键类型可用 `python3 -B scripts/prepare_tw_supplements.py --check` 对照原始索引核验。

- `tw-typed-equip-growth` 含装备继承、合成、升阶、升级、套装和特技配置，共 7 张表、5,675 行。
- `tw-typed-mail` 含系统、副本和交易邮件模板，共 3 张表、183 行。
- `tw-typed-dungeon-69` 含 6 张副本配置表及场景 2040、2041、2050 各自的怪物、人物和陷阱表，共 15 张表、585 行。

## 成长与战斗补充

`tw-typed-growth` 由 `skill_enhance_level_str_key`、`skill_enhance_money_str_key`、`skill_intensify`、`juexue_enhance`、`avatar_rebirth_attrs`、`life_attr_hum_config` 组成。战斗组 `tw-typed-battle` 用 `battle_params` 和 `magic_fields`。索引和逐表摘要在 [锁定清单](../data/tw_supplements.json)。
`SCRIPT_KEYS` 中登记的组使用静态脚本读取器，其余组固定使用二进制表，不作自动回退。例如 `tw-typed-juexue` 中的 `juexue_enhance_exp` 只见于 `hexm/client/data/juexue_enhance_exp.py`，保留 19 条元组键。

## 通用主线

两组均固定使用 `bin_table`。即使场景索引同时列出脚本，也只读二进制分片。

- `tw-typed-story-debate` 的 `debate` 有 2,935 行，主键为整数。`debate_idx` 有 2,931 行，主键为字符串。例如 `2733_1` 指向第 371 号记录，两个选项分别指向任务 2734 和 2735。
- `tw-typed-story-spaces` 的 42 张 `.npc` 和 3 张 `.trap` 共 8,339 行，均用整数主键。完整场景清单和来源见[锁定清单](../data/tw_supplements.json)。

## 秘籍与经脉

- `tw-typed-secret-book` 的 11 张二进制表共 780 行。
- `tw-typed-secret-book-exp` 单独读取 `hexm/client/data/secret_book_exp.py`，格式为 `pyc_static:columns_index_table`。整数键为 1 至 5，50 列包括 `upgrade_no` 和 `exp_1` 至 `exp_49`。
- `tw-typed-jingmai` 的 7 张二进制表共 6,797 行。`jingmai_lvup_effect` 使用字符串键，例如 `10001_0_1`。已有的 `jingmai_data` 和 `jingmai_graph` 沿用 M2 扩展表。

## 明文依据

逐项核对用户提供的 `exported_tw_data/tables_index.json` 中的 `tables[表名]`、各补充目录的 `exported_tables_manifest.json` 和对应 `tables/表名.json`。下表位置都相对 `LocalData/Patch/HD/bin_table/`。序号后的数字是索引内块号。分组对应 `data/tw/supplements/tw-typed-extra`、`tw-typed-opening` 和 `tw-typed-stuffs`。

| 分组 | 表名 | 原始位置 | 键类型 | 行数 | 列数 |
|---|---|---|---|---:|---:|
| extra | `stuff_config` | index141#56 | int | 37 | 8 |
| extra | `move_speed` | index10#12 | int | 1 | 11 |
| extra | `equip_views_keys` | index161#104 | int | 3,306 | 1 |
| extra | `equip_view_change_data` | index155#188 | int | 1,519 | 45 |
| opening | `gameplay_opening_btn_rule` | index173#118 | str | 71 | 16 |
| opening | `gameplay_opening_rule` | index86#36 | int | 125 | 16 |
| opening | `unlock_buttons` | index57#142 | str | 25 | 5 |
| opening | `unlock_buttons_data` | index68#76 | int | 25 | 5 |
| opening | `function_button_config` | index181#104 | int | 37 | 20 |
| stuffs | `stuff_mp_hp_food` | index75#24 | int | 2 | 2 |
| stuffs | `stuff_classify_config` | index142#30 | int | 8 | 6 |
| stuffs | `stuff_classify_type` | index133#128 | int | 5 | 2 |
| stuffs | `stuff_classify_subtype` | index51#180 | str | 33 | 2 |
| stuffs | `stuff_subtype_name` | index49#106 | int | 179 | 2 |
| stuffs | `stuff_button_config` | index97#120 | int | 1,806 | 21 |

`tools/export_tw_tables.py` 的 `BinTableReader` 从 `MANIFEST` 定位表，读取 `index` 和 `data` 分片。导出器的 `read_table` 在 `--backend bin` 下只使用这条路径，找不到目标就报错。即使索引同时列出脚本表，也不启用自动选择、脚本表解析、跨来源比对或索引重建。导出时固定使用 `--encoding typed`。

## 锁定内容

`data/tw_supplements.json` 只保存构建版本、编码、来源、分组及逐表校验信息。原始位置 `source_ref` 来自研究索引。二进制表的键类型、行数和列数与索引逐项核对。仅脚本表的这些信息从静态导出结果核实。组内表名、字节数及行摘要来自导出清单。按导出器 `format_table_document` 的相同规则，将 `rows` 按对象键排序并压成 UTF-8 JSON 后计算 `sha256`。另对原始表文件计算 `file_sha256`，覆盖行摘要以外的列名和来源元数据。导出时间、耗时、原始表内容和本地归档路径都不放入锁定清单。

服务端只允许已登记的固定目录提供补充表。校验分组成员、来源、表头、文件长度和摘要，拒绝替代主表、组间重名、目录重定向和未锁定的表。完整复验还会用原有加载器还原类型并核对行摘要。主包的读取方式不变。

## 如何运行

在服务端目录运行 `python3 -B scripts/prepare_tw_supplements.py --check` 可核对现有导出和研究索引，无需打开资源归档。任意一组缺失或组内文件不全都会报错。

`python3 -B scripts/prepare_tw_supplements.py --rebuild-check` 在私有临时目录重新导出全部已登记组，逐项对照锁定清单。退出时删除临时副本，不安装也不替换现有目录。

不带参数时只补整个目录不存在的组。已有目录一律先核验，内容缺失或不符时停止，保留原件。需要补的组都核对通过后，按组使用 macOS 的 `renamex_np` 和 `RENAME_EXCL` 安装。即使另一个进程刚刚创建了同名目录，也不会覆盖。

重导前先把用户提供的 `.tw_tar_index.json` 复制到临时输出目录，核对归档位置、大小和修改时间。由 `/usr/bin/sandbox-exec` 限制导出进程，只允许写临时输出目录，禁止联网，额外禁止写入研究目录和备份目录，并拒绝读取 `base.apk`。指定研究工具路径，关闭 Python 字节码缓存。缺少隔离条件或原始索引时停止。临时索引不会写进新安装的服务端表目录。

## 最初三组补充表的本机验证

本轮 `--check` 和 `--rebuild-check` 均通过。重导时 15 张表的行摘要和完整文件摘要逐项相同，输出 `installed=[]`，未替换原目录。三个临时输出目录都已删除。

`PYTHONPATH=src:. python3 -B -m unittest -v tests.unit.test_supplements` 共 13 项通过。安装测试使用现有表的私有临时副本，验证缺组补装、重复运行、要求安装时目标已存在以及最后一组核对失败。服务端实际目录只做读取和校验。安装以单个目录为原子单位，三个目录之间没有合并为一次文件系统事务。

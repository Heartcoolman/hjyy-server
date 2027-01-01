# 台服 63.1.1.79 数据

服务端直接读取项目内的 JSON。共 2,639 张不同的表、935,500 行，表文件去重后为 290,105,302 字节。

| 目录 | 表数 |
| --- | ---: |
| [基础表](tw/tables/) | 73 |
| [扩展表](tw/m2de_supplement/tables/) | 23 |
| [134 组补充表](tw/supplements/) | 2,544 |

两份 `move_speed` 逐字节相同。两处文件都保留，保证原始清单分别通过校验。运行时合并为一张表。

补充表的来源和摘要见[锁定清单](tw_supplements.json)。[货币索引](tw_wallets.json)单独校验，不计入表数。

`tables_index.json` 记录归档索引。`tw_module_index.json` 只收录补表校验所需的 `spaces.s5.fishPoint` 模块索引。判断本仓库实际包含哪些表，请看各目录的 `exported_tables_manifest.json`。

在仓库根目录执行下列命令可以复核表的行数、内容摘要、类型和版本，检查协议方法的双向索引，并对照补充表锁定清单。

```sh
uv run --locked scripts/verify_tw_tables.py --extra --m2
uv run --locked scripts/build_rpc_catalog.py --check data/rpc_names.json
uv run --locked scripts/prepare_tw_supplements.py --check
```

[读取器](../src/hjyy/services/tw_export.py)保留整数、字符串和元组主键。场景入口和朝向取自 `scene_info[74].entrance` 和 `orientation`。调试参数和服务端暂定规则在 [config](../config/)，不要写入表内。测试专用样本放在 [tests/fixtures](../tests/fixtures/)。

数据来自指定版本的离线归档。个别表含原有网址和资源路径，服务端启动和自检均无需访问这些地址。表内没有对应的画面、音乐或可安装的游戏客户端。原游戏数据和第三方内容不适用本仓库自研代码的 MIT 许可。

# Wave P9、P10、P11 联合审查

台服 `com.hjyy.clx`，构建 `63.1.1.79`。**server-only draft**。验证环境仅为本机 Python、临时 SQLite 和环回模拟客户端。没有使用既有玩家存档，没有运行安卓客户端或实体手机。

以 `c53c542` 为基线，先合入锁表分支，再依次合入八条业务分支。合并提交依次为 `354d8fc`、`37ca4b5`、`ee30977`、`7d46b67`、`11818e3`、`762e7c0`、`6139b52`、`c273e05` 和 `c7e32ff`。本报告随统一接线提交，静态差集另见[全客户端缺口审计](lv1_129_post_p11_gap_audit.md)。

## 锁表与路由

原有 907 张，74 组补充表。按最初清单新增 532 张后为 1,439 张、84 组。开发期间另获授权追加 11 组 115 张，冻结后为 **1,554 张、95 组**。其中基础表 95 张，补充表 1,459 张。以下 21 组共 647 张，与原表及彼此均无重名。前 10 组为原清单，后 11 组为开发期补充。

组目录位于 `runtime/HJYY-Dev/`。按组展开可查所有新增表。完整来源、行列数、键型和内容指纹见[锁文件](../data/tw_supplements.json)，组常量见[导出配置](../src/hjyy/services/tw_export.py)。锁文件 SHA-256 为 `59bff62891453524c245d0ee327d41b70ecea6e136127d3abf4839a48cd71d31`。

| 组 | 目录 | 类型 | 表数 | 键型及张数 | 行数 |
|---|---|---|---:|---|---:|
| `P9_EQUIP_DEEP` | `tw-typed-p9-equip-deep` | `bin_table` | 27 | int × 23、str × 4 | 3,732 |
| `P9_ZONGPAI_CAP` | `tw-typed-p9-zongpai-cap` | `bin_table` | 11 | int × 11 | 691 |
| `P9_ZONGPAI_PYC` | `tw-typed-p9-zongpai-pyc` | `pyc_static:tagged` | 13 | tuple × 13 | 16,537 |
| `P9_GUANSHAN` | `tw-typed-p9-guanshan` | `bin_table` | 3 | str × 3 | 1,548 |
| `P9_STORY_129` | `tw-typed-p9-story-129` | `bin_table` | 110 | int × 110 | 23,796 |
| `P10_SHENBING` | `tw-typed-p10-shenbing` | `bin_table` | 34 | int × 29、str × 5 | 1,038 |
| `P10_DUNGEONS_129` | `tw-typed-p10-dungeons-129` | `bin_table` | 134 | int × 134 | 3,735 |
| `P11_DMJ_PVE` | `tw-typed-p11-dmj-pve` | `bin_table` | 152 | int × 152 | 6,157 |
| `P11_DMJ_PYC` | `tw-typed-p11-dmj-pyc` | `pyc_static:tagged` | 2 | int × 1、tuple × 1 | 851 |
| `P11_PVP_GUILD` | `tw-typed-p11-pvp-guild` | `bin_table` | 46 | int × 46 | 3,971 |
| `P9_CORE_DEPENDENCIES` | `tw-typed-p9-core-dependencies` | `bin_table` | 16 | int × 16 | 11,685 |
| `P9_CORE_PYC` | `tw-typed-p9-core-pyc` | `pyc_static:tagged` | 2 | int × 1、str × 1 | 1,124 |
| `P10_CORE_DEPENDENCIES` | `tw-typed-p10-core-dependencies` | `bin_table` | 24 | int × 23、str × 1 | 5,454 |
| `P11_LOCAL_PLAY` | `tw-typed-p11-local-play` | `bin_table` | 54 | int × 54 | 867 |
| `P11_LOCAL_PYC` | `tw-typed-p11-local-pyc` | `pyc_static:tagged` | 4 | int × 1、int+tuple × 2、tuple × 1 | 46 |
| `P9_WORLD_TRIGGERS` | `tw-typed-p9-world-triggers` | `bin_table` | 2 | int × 2 | 36 |
| `P11_FORCE_VAULT` | `tw-typed-p11-force-vault` | `bin_table` | 3 | int × 2、str × 1 | 93 |
| `P9_ADVENTURE_ENTRANCES` | `tw-typed-p9-adventure-entrances` | `bin_table` | 2 | int × 2 | 14 |
| `P10_SHENBING_CORE` | `tw-typed-p10-shenbing-core` | `bin_table` | 5 | int × 5 | 12 |
| `P10_P11_ENTRANCES` | `tw-typed-p10-p11-entrances` | `bin_table` | 2 | int × 2 | 49 |
| `P9_WORLD_BUTTONS` | `tw-typed-p9-world-buttons` | `bin_table` | 1 | int × 1 | 6,922 |

<details>
<summary>按目录核对全部 647 张表</summary>

**`tw-typed-p9-equip-deep`**　`equip_chuanshi_data`、`equip_cs_target_nos`、`equip_fumo_slot`、`equip_purify_config`、`equip_purify_enhance_mode`、`equip_purify_mode`、`equip_refine_enhance_config`、`equip_refine_enhance_data`、`equip_refine_enhance_level`、`equip_skill`、`equip_skill_attr_add`、`equip_skill_store`、`mingzhui_buff`、`mingzhui_color`、`mingzhui_compose_mapping`、`mingzhui_context`、`mingzhui_level_side_reverse`、`mingzhui_link`、`mingzhui_link_buff_level`、`mingzhui_link_buff_misc`、`mingzhui_link_skill_new`、`mingzhui_misc`、`mingzhui_numeric`、`mingzhui_side_switch_cost`、`mingzhui_skill_context`、`refine_fate_stuffs`、`school_teji_exchange`

**`tw-typed-p9-zongpai-cap`**　`bingqiku`、`school_change_data`、`server_level_data`、`server_level_unlock`、`zongpai_base`、`zongpai_skill_base`、`zongpai_skill_stuff`、`zongpai_skills`、`zongpai_skills_dec`、`zongpai_switch_cost`、`zongpai_task_base`

**`tw-typed-p9-zongpai-pyc`**　`bingqiku_attr`、`zongpai_base_config`、`zongpai_buffs`、`zongpai_decipher_costs`、`zongpai_hit_points`、`zongpai_magic_fields`、`zongpai_memory_plan`、`zongpai_replace_buff`、`zongpai_replace_hp`、`zongpai_replace_mf`、`zongpai_replace_skills`、`zongpai_shenru_costs`、`zongpai_skill_dmg`

**`tw-typed-p9-guanshan`**　`equip_to_guanshan`、`second_school_enhance`、`second_school_skills`

**`tw-typed-p9-story-129`**　`branch_task_type`、`spaces.s21.dynamic_airwall`、`spaces.s21.interactPointStuff`、`spaces.s21.navipoint`、`spaces.s21.region`、`spaces.s21000.transportation_npc`、`spaces.s21001.transportation_npc`、`spaces.s21003.npc`、`spaces.s21003.transportation_npc`、`spaces.s21005.npc`、`spaces.s21005.transportation_npc`、`spaces.s21007.navipoint`、`spaces.s21007.npc`、`spaces.s21007.region`、`spaces.s21007.transportation_npc`、`spaces.s21008.navipoint`、`spaces.s21008.npc`、`spaces.s21008.region`、`spaces.s21008.transportation_npc`、`spaces.s21009.npc`、`spaces.s21009.transportation_npc`、`spaces.s21010.dynamic_airwall`、`spaces.s21010.interactPointStuff`、`spaces.s21010.navipoint`、`spaces.s21010.npc`、`spaces.s21010.region`、`spaces.s21010.transportation_npc`、`spaces.s21011.navipoint`、`spaces.s21011.npc`、`spaces.s21011.region`、`spaces.s21011.transportation_npc`、`spaces.s21011.trap`、`spaces.s21012.dynamic_airwall`、`spaces.s21012.interactPointStuff`、`spaces.s21012.navipoint`、`spaces.s21012.npc`、`spaces.s21012.region`、`spaces.s21012.transportation_npc`、`spaces.s21012.trap`、`spaces.s21013.navipoint`、`spaces.s21013.npc`、`spaces.s21013.region`、`spaces.s21013.transportation_npc`、`spaces.s21014.dynamic_airwall`、`spaces.s21014.navipoint`、`spaces.s21014.npc`、`spaces.s21014.region`、`spaces.s21014.transportation_npc`、`spaces.s21015.navipoint`、`spaces.s21015.npc`、`spaces.s21015.region`、`spaces.s21015.transportation_npc`、`spaces.s21036.npc`、`spaces.s21037.interactPointStuff`、`spaces.s21037.monster`、`spaces.s21037.navipoint`、`spaces.s21037.region`、`spaces.s21037.transportation_npc`、`spaces.s21037.trap`、`spaces.s21076.bossArea`、`spaces.s21076.navipoint`、`spaces.s21076.npc`、`spaces.s21076.region`、`spaces.s21076.trap`、`spaces.s22017.event`、`spaces.s22017.navipoint`、`spaces.s22017.npc`、`spaces.s22017.region`、`spaces.s22017.transportation_npc`、`spaces.s250002.navipoint`、`spaces.s250002.npc`、`spaces.s250002.region`、`spaces.s250002.transportation_npc`、`spaces.s260001.navipoint`、`spaces.s260001.npc`、`spaces.s260002.navipoint`、`spaces.s260002.npc`、`spaces.s260003.dynamic_airwall`、`spaces.s260003.interactPointStuff`、`spaces.s260003.monster`、`spaces.s260003.navipoint`、`spaces.s260003.npc`、`spaces.s260003.region`、`spaces.s260003.transportation_npc`、`spaces.s260003.trap`、`spaces.s260005.navipoint`、`spaces.s260005.npc`、`spaces.s260005.transportation_npc`、`spaces.s260006.navipoint`、`spaces.s260006.npc`、`spaces.s260006.transportation_npc`、`spaces.s260007.bossArea`、`spaces.s260007.interactPointStuff`、`spaces.s260007.navipoint`、`spaces.s260007.npc`、`spaces.s260007.region`、`spaces.s28.dynamic_airwall`、`spaces.s28.interactPointStuff`、`spaces.s28.navipoint`、`spaces.s28.npc`、`spaces.s28.region`、`spaces.s47.bossArea`、`spaces.s47.dialog`、`spaces.s47.interactPointStuff`、`spaces.s47.navipoint`、`spaces.s47.region`、`spaces.s5.dynamic_airwall`、`spaces.s5.interactPointStuff`、`spaces.s5.navipoint`、`spaces.s5.region`

**`tw-typed-p10-shenbing`**　`dragon_diamond_base`、`dragon_diamond_base_score`、`dragon_diamond_build_prop`、`dragon_diamond_decompose`、`dragon_diamond_enhance`、`dragon_diamond_enhance_cost`、`dragon_diamond_enhance_score`、`dragon_diamond_forge`、`dragon_diamond_forge_config`、`dragon_diamond_misc`、`dragon_diamond_refine`、`dragon_diamond_refine_same_score`、`dragon_diamond_same_limit`、`dragon_diamond_skill_prop`、`dragon_diamond_skill_up`、`dragon_diamond_xilian_score`、`dragon_diamond_xilian_sym`、`shenbing_forge_stuffs`、`shenbing_grow_config`、`shenbing_gua_weight`、`shenbing_hole_config`、`shenbing_hole_open_upgrade`、`shenbing_idx_kind2no`、`shenbing_idx_level2no`、`shenbing_lingqi_stuff`、`shenbing_misc`、`shenbing_outlook_config`、`shenbing_prob_up`、`shenbing_shop_config`、`shenbing_shop_items`、`shenbing_shop_kinds`、`shenbing_shop_parent_types`、`shenbing_stuff_cfg`、`shenbing_tujian_config`

**`tw-typed-p10-dungeons-129`**　`fuben_reward_rate_with_avatar_num`、`fuben_shops_common`、`fuben_shops_condition`、`fuben_shops_items`、`fuben_shops_items_by_type`、`fuben_shops_items_tags`、`fuben_shops_tags`、`fuben_shops_unlock_bonus`、`spaces.s2042.bossArea`、`spaces.s2042.dialog`、`spaces.s2042.dynamic_airwall`、`spaces.s2042.event`、`spaces.s2042.monster`、`spaces.s2042.navipoint`、`spaces.s2042.npc`、`spaces.s2042.quest`、`spaces.s2042.save_point`、`spaces.s2042.trap`、`spaces.s2060.bossArea`、`spaces.s2060.dialog`、`spaces.s2060.dynamic_airwall`、`spaces.s2060.event`、`spaces.s2060.interactPointStuff`、`spaces.s2060.monster`、`spaces.s2060.navipoint`、`spaces.s2060.npc`、`spaces.s2060.quest`、`spaces.s2060.trap`、`spaces.s2070.bossArea`、`spaces.s2070.dialog`、`spaces.s2070.dynamic_airwall`、`spaces.s2070.event`、`spaces.s2070.interactPointStuff`、`spaces.s2070.monster`、`spaces.s2070.navipoint`、`spaces.s2070.npc`、`spaces.s2070.quest`、`spaces.s2070.save_point`、`spaces.s2070.trap`、`spaces.s2081.bossArea`、`spaces.s2081.dialog`、`spaces.s2081.dynamic_airwall`、`spaces.s2081.event`、`spaces.s2081.interactPointStuff`、`spaces.s2081.monster`、`spaces.s2081.navipoint`、`spaces.s2081.npc`、`spaces.s2081.quest`、`spaces.s2081.region`、`spaces.s2081.trap`、`spaces.s2082.bossArea`、`spaces.s2082.dialog`、`spaces.s2082.dynamic_airwall`、`spaces.s2082.event`、`spaces.s2082.interactPointStuff`、`spaces.s2082.monster`、`spaces.s2082.navipoint`、`spaces.s2082.npc`、`spaces.s2082.quest`、`spaces.s2082.region`、`spaces.s2082.save_point`、`spaces.s2082.trap`、`spaces.s2084.bossArea`、`spaces.s2084.dialog`、`spaces.s2084.dynamic_airwall`、`spaces.s2084.event`、`spaces.s2084.interactPointStuff`、`spaces.s2084.monster`、`spaces.s2084.navipoint`、`spaces.s2084.npc`、`spaces.s2084.quest`、`spaces.s2084.region`、`spaces.s2084.save_point`、`spaces.s2084.trap`、`spaces.s2085.bossArea`、`spaces.s2085.dialog`、`spaces.s2085.dynamic_airwall`、`spaces.s2085.event`、`spaces.s2085.interactPointStuff`、`spaces.s2085.monster`、`spaces.s2085.navipoint`、`spaces.s2085.npc`、`spaces.s2085.quest`、`spaces.s2085.trap`、`spaces.s2090.bossArea`、`spaces.s2090.dialog`、`spaces.s2090.dynamic_airwall`、`spaces.s2090.event`、`spaces.s2090.monster`、`spaces.s2090.navipoint`、`spaces.s2090.npc`、`spaces.s2090.quest`、`spaces.s2090.trap`、`spaces.s2091.bossArea`、`spaces.s2091.dialog`、`spaces.s2091.dynamic_airwall`、`spaces.s2091.event`、`spaces.s2091.monster`、`spaces.s2091.navipoint`、`spaces.s2091.npc`、`spaces.s2091.quest`、`spaces.s2091.trap`、`spaces.s2092.bossArea`、`spaces.s2092.dialog`、`spaces.s2092.dynamic_airwall`、`spaces.s2092.event`、`spaces.s2092.monster`、`spaces.s2092.navipoint`、`spaces.s2092.npc`、`spaces.s2092.quest`、`spaces.s2092.save_point`、`spaces.s2092.trap`、`spaces.s2126.bossArea`、`spaces.s2126.dialog`、`spaces.s2126.dynamic_airwall`、`spaces.s2126.event`、`spaces.s2126.monster`、`spaces.s2126.navipoint`、`spaces.s2126.npc`、`spaces.s2126.quest`、`spaces.s2126.region`、`spaces.s2126.save_point`、`spaces.s2126.trap`、`spaces.s2127.bossArea`、`spaces.s2127.dialog`、`spaces.s2127.dynamic_airwall`、`spaces.s2127.event`、`spaces.s2127.interactPointStuff`、`spaces.s2127.monster`、`spaces.s2127.navipoint`、`spaces.s2127.npc`、`spaces.s2127.quest`、`spaces.s2127.save_point`、`spaces.s2127.trap`

**`tw-typed-p11-dmj-pve`**　`dmj_single_duanwei`、`dmj_single_level`、`dmj_single_level_rule`、`dmj_single_param`、`dmj_single_ps_reset_cost`、`dmj_single_ps_skill`、`dmj_single_school_wanfa`、`dmj_single_skillbuff_to_skill`、`dmj_single_skillcd_to_skill`、`dmj_single_space`、`dmj_single_week_reward`、`dmj_week_reward`、`guild_fuben_data`、`guild_fuben_time`、`guild_guest_fuben`、`guild_guest_fuben_rank_reward`、`guild_guest_fuben_reward`、`spaces.s2044.bossArea`、`spaces.s2044.dialog`、`spaces.s2044.dynamic_airwall`、`spaces.s2044.event`、`spaces.s2044.monster`、`spaces.s2044.navipoint`、`spaces.s2044.npc`、`spaces.s2044.quest`、`spaces.s2044.trap`、`spaces.s2071.bossArea`、`spaces.s2071.dialog`、`spaces.s2071.dynamic_airwall`、`spaces.s2071.event`、`spaces.s2071.monster`、`spaces.s2071.navipoint`、`spaces.s2071.npc`、`spaces.s2071.quest`、`spaces.s2071.trap`、`spaces.s2083.bossArea`、`spaces.s2083.dialog`、`spaces.s2083.dynamic_airwall`、`spaces.s2083.event`、`spaces.s2083.interactPointStuff`、`spaces.s2083.monster`、`spaces.s2083.navipoint`、`spaces.s2083.npc`、`spaces.s2083.quest`、`spaces.s2083.region`、`spaces.s2083.trap`、`spaces.s9000.bossArea`、`spaces.s9000.dynamic_airwall`、`spaces.s9000.navipoint`、`spaces.s9001.bossArea`、`spaces.s9001.dynamic_airwall`、`spaces.s9001.navipoint`、`spaces.s9002.bossArea`、`spaces.s9002.dynamic_airwall`、`spaces.s9002.navipoint`、`spaces.s9003.bossArea`、`spaces.s9003.dynamic_airwall`、`spaces.s9003.navipoint`、`spaces.s9004.bossArea`、`spaces.s9004.dynamic_airwall`、`spaces.s9004.navipoint`、`spaces.s9005.bossArea`、`spaces.s9005.dynamic_airwall`、`spaces.s9005.navipoint`、`spaces.s9006.bossArea`、`spaces.s9006.dynamic_airwall`、`spaces.s9006.navipoint`、`spaces.s9007.bossArea`、`spaces.s9007.dynamic_airwall`、`spaces.s9007.navipoint`、`spaces.s9008.bossArea`、`spaces.s9008.dynamic_airwall`、`spaces.s9008.navipoint`、`spaces.s9009.bossArea`、`spaces.s9009.dynamic_airwall`、`spaces.s9009.navipoint`、`spaces.s9010.bossArea`、`spaces.s9010.dynamic_airwall`、`spaces.s9010.navipoint`、`spaces.s9012.bossArea`、`spaces.s9012.dialog`、`spaces.s9012.dynamic_airwall`、`spaces.s9012.event`、`spaces.s9012.navipoint`、`spaces.s9012.quest`、`spaces.s9012.region`、`spaces.s9012.trap`、`spaces.s9013.bossArea`、`spaces.s9013.dialog`、`spaces.s9013.dynamic_airwall`、`spaces.s9013.interactPointStuff`、`spaces.s9013.navipoint`、`spaces.s9013.quest`、`spaces.s9013.region`、`spaces.s9013.trap`、`spaces.s9020.bossArea`、`spaces.s9020.dynamic_airwall`、`spaces.s9020.navipoint`、`spaces.s9020.region`、`spaces.s902024.bossArea`、`spaces.s902024.dialog`、`spaces.s902024.dynamic_airwall`、`spaces.s902024.event`、`spaces.s902024.navipoint`、`spaces.s902024.quest`、`spaces.s902024.region`、`spaces.s902024.trap`、`spaces.s9021.bossArea`、`spaces.s9021.dynamic_airwall`、`spaces.s9021.navipoint`、`spaces.s9021.region`、`spaces.s9022.bossArea`、`spaces.s9022.dynamic_airwall`、`spaces.s9022.navipoint`、`spaces.s9022.region`、`spaces.s9023.bossArea`、`spaces.s9023.dynamic_airwall`、`spaces.s9023.navipoint`、`spaces.s9023.region`、`spaces.s9024.bossArea`、`spaces.s9024.dynamic_airwall`、`spaces.s9024.navipoint`、`spaces.s9024.region`、`spaces.s9025.bossArea`、`spaces.s9025.dynamic_airwall`、`spaces.s9025.navipoint`、`spaces.s9025.region`、`spaces.s9026.bossArea`、`spaces.s9026.dynamic_airwall`、`spaces.s9026.navipoint`、`spaces.s9026.region`、`spaces.s9027.bossArea`、`spaces.s9027.dynamic_airwall`、`spaces.s9027.navipoint`、`spaces.s9027.region`、`spaces.s9028.bossArea`、`spaces.s9028.dynamic_airwall`、`spaces.s9028.navipoint`、`spaces.s9028.region`、`spaces.s9029.bossArea`、`spaces.s9029.dynamic_airwall`、`spaces.s9029.navipoint`、`spaces.s9029.region`、`spaces.s9030.bossArea`、`spaces.s9030.dynamic_airwall`、`spaces.s9030.navipoint`、`spaces.s9030.region`、`trial_env`、`trial_level`、`trial_monster_model`、`trial_param`、`trial_space`

**`tw-typed-p11-dmj-pyc`**　`dmj_singel_param`、`dmj_single_ps_train`

**`tw-typed-p11-pvp-guild`**　`battle_grounds_config`、`battlefield`、`battlefield_boss`、`battlefield_buffs`、`battlefield_effects`、`battlefield_level_map`、`battlefield_map`、`battlefield_new`、`battlefield_new_boss`、`battlefield_new_buffs`、`battlefield_new_effects`、`battlefield_new_space`、`battlefield_score`、`battlefield_space`、`chiji_bag_config`、`chiji_season`、`chiji_season_level`、`fair_lunjian`、`fair_lunjian_stage`、`fair_lunjian_sub_stage`、`fair_lunjian_teji`、`fair_lunjian_teji_effect`、`guild_declare_war`、`guild_declare_war_cost_ratio`、`guild_force_battle_base`、`spaces.s35.dialog`、`spaces.s35.interactPointStuff`、`spaces.s35.monster`、`spaces.s35.navipoint`、`spaces.s35.npc`、`spaces.s35.region`、`spaces.s35.trap`、`spaces.s4001.dynamic_airwall`、`spaces.s4001.interactPointStuff`、`spaces.s4001.navipoint`、`spaces.s4006.interactPointStuff`、`spaces.s4006.monster`、`spaces.s4006.navipoint`、`spaces.s4006.npc`、`spaces.s4006.region`、`spaces.s4007.dynamic_airwall`、`spaces.s4007.navipoint`、`spaces.s9.transportation_npc`、`treasure_cave`、`treasure_hunting`、`treasure_hunting_text`

**`tw-typed-p9-core-dependencies`**　`adventure_idx`、`collection_npcs`、`grow_data_yinzhang`、`npc_emails`、`npc_favor`、`npc_favor_setting`、`npc_mail_collection`、`npcs_template`、`sub_school_makeup`、`world_common_basic_info`、`world_common_function_info`、`world_common_npc`、`world_common_player`、`world_common_process_info`、`world_common_status_info`、`world_common_trigger_info`

**`tw-typed-p9-core-pyc`**　`adventure_branch_tasks`、`world_common_new_trigger_info`

**`tw-typed-p10-core-dependencies`**　`action_infos`、`boats`、`components`、`fall_config`、`public_boat_data`、`saddle_items`、`shoot`、`shopping_cart_conf`、`shopping_cart_rebate`、`shopping_cart_sales`、`space_to_boat_index`、`spaces.s2051.interactPointStuff`、`spaces.s2051.monster`、`spaces.s2051.npc`、`spaces.s2052.monster`、`spaces.s2052.npc`、`spaces.s2053.monster`、`spaces.s2053.npc`、`spaces.s2054.monster`、`spaces.s2054.npc`、`spaces.s2055.monster`、`spaces.s2055.npc`、`subspace_options`、`weather_info`

**`tw-typed-p11-local-play`**　`arena`、`battle_grounds_landing`、`battle_team_config`、`chiji_season_level_param`、`chiji_season_param`、`dummy_npcs`、`guild_force_battle_rewards`、`guild_force_battle_stronghold_position`、`guild_force_battle_treasure`、`leitai`、`match_param`、`qiecuo_config`、`safe_area`、`safe_area_config`、`school_pvp`、`spaces.s10004.dialog`、`spaces.s10004.dynamic_airwall`、`spaces.s10004.event`、`spaces.s10004.interactAreaStuff`、`spaces.s10004.monster`、`spaces.s10004.navipoint`、`spaces.s10004.quest`、`spaces.s10004.region`、`spaces.s1070.monster`、`spaces.s11000.dialog`、`spaces.s11000.event`、`spaces.s11000.monster`、`spaces.s11000.navipoint`、`spaces.s11000.overmap_point`、`spaces.s11000.quest`、`spaces.s11000.region`、`spaces.s11000.trap`、`spaces.s24001.navipoint`、`spaces.s4001.collection_stuffs`、`spaces.s4006.interactAreaStuff`、`spaces.s4007.collection_stuffs`、`spaces.s810.monster`、`spaces.s811.monster`、`spaces.s812.monster`、`spaces.s813.monster`、`spaces.s814.monster`、`spaces.s815.monster`、`spaces.s816.monster`、`spaces.s817.monster`、`spaces.s818.monster`、`spaces.s819.monster`、`special_follow`、`zhulu_damage_conf`、`zhulu_pingfen`、`zhulu_position`、`zhulu_reborn_param`、`zhulu_soldier_line`、`zhulu_time`、`zhulu_warcraft`

**`tw-typed-p11-local-pyc`**　`dummy_stat_spaces`、`fair_lunjian_diamond`、`fair_lunjian_equip`、`zhulu_buffs_value`

**`tw-typed-p9-world-triggers`**　`npc_extra_email`、`spaces.s7.region`

**`tw-typed-p11-force-vault`**　`baoku_data`、`guild_force_battle_interact`、`guild_force_battle_secret_treasure`

**`tw-typed-p9-adventure-entrances`**　`spaces.s12.trap`、`spaces.s30.trap`

**`tw-typed-p10-shenbing-core`**　`longshouyu_npc_shop`、`longshouyu_npc_shop_misc`、`longshouyu_skill_change`、`longshouyu_skill_decompos`、`school_change_dragon_diamond_cost`

**`tw-typed-p10-p11-entrances`**　`common_plays`、`longshouyu_npc_shop_item`

**`tw-typed-p9-world-buttons`**　`goto_btn_config`

</details>

### 新增 live C2S 全清单

对照 `c53c542`，629 条原路由保留原模块和签名。新增 **311 条**，合计 **940 条**，分布在 88 个成员模块中。下列按注册模块列名，原路由改接处理器不重复计数。校验过名称、索引、目录方向、已观察参数个数和注册签名。重复路由 0，签名不匹配 0，新增 `rpc_names.json` 缺失 0。基线已有 28 条经单独审阅的间接调用，仍按原例外核对。

**`imp_p9_equip_deep`**（21 条）　`rpc_change_equip_teji`、`rpc_equip_attr_teji_exchange`、`rpc_equip_attr_teji_take_off`、`rpc_equip_mingzhui_switch_side_in_place`、`rpc_equip_mingzhui_take_off`、`rpc_equip_mingzhui_take_on`、`rpc_equip_mingzhui_unlock_slot`、`rpc_equip_mingzhui_upgrade_in_place`、`rpc_fumo_slot_equip`、`rpc_mingzhui_decompose`、`rpc_mingzhui_decompose_to_peace`、`rpc_mingzhui_quick_compose`、`rpc_mingzhui_stuff_decompose`、`rpc_mingzhui_switch_side`、`rpc_mingzhui_upgrade`、`rpc_mingzhui_view_take_off`、`rpc_mingzhui_view_take_on`、`rpc_purify_enhance_equip`、`rpc_purify_equip`、`rpc_refine_enhance_equip`、`rpc_unlock_teji_slot`。

**`imp_p9_zongpai`**（13 条）　`fetch_change_school_task`、`rpc_bqk_canwu`、`rpc_bqk_open_pinjian`、`rpc_bqk_unlock_jianpu`、`rpc_bqk_unlock_point`、`rpc_bqk_wujian`、`rpc_change_school_by_stuff`、`rpc_zongpai_skill_decipher`、`rpc_zongpai_skill_shenru`、`rpc_zongpai_skill_shenru_select`、`rpc_zongpai_upgrade_step`、`try_to_get_zongpai_task`、`zongpai_xiulian_switch`。

**`imp_p9_guanshan`**（8 条）　`rpc_equip_swap_guanshan_neiwai`、`second_school_choose_school_type`、`second_school_donate`、`second_school_enhance_second_school`、`second_school_fetch_join_task`、`second_school_fetch_quit_task`、`second_school_fetch_solo_task`、`second_school_unlock_second_school`。

**`imp_tasks`**（9 条）　`finish_task_access_interface`、`finish_task_poetry`、`finish_task_task_photo`、`finish_task_token`、`rpc_task_activity_do_motion`、`rpc_task_finish_interact_npc`、`task_finish_avatar_interactive`、`task_try_finish_player_type`、`task_try_finish_task_fashion`。

**`imp_p9_branch_quest`**（2 条）　`task_fetch_yiwen`、`task_get_yiwen_finish_reward`。

**`imp_p9_jianghu`**（16 条）　`adventure_finish`、`npc_collections_find`、`npc_mail_send`、`rpc_add_npc_favor_mail`、`rpc_bigjianghu_button_click`、`rpc_bigjianghu_chat_with_npc`、`rpc_bigjianghu_enter_region_in_space`、`rpc_bigjianghu_leave_region_in_space`、`rpc_bigjianghu_leave_space`、`rpc_bigjianghu_play_expression`、`rpc_del_npc_favor_mail`、`rpc_npc_collect`、`rpc_npc_give_prefer_stuff`、`rpc_npc_give_stuff`、`rpc_npc_give_stuff_to_No`、`rpc_npc_open_collect_ui`。

**`imp_p9_preferences`**（3 条）　`face_info_load_other`、`player_setting_get_server_info`、`rpc_gameplay_xiulian_record`。

**`imp_p10_shenbing`**（26 条）　`rpc_change_dragon_diamond_teji`、`rpc_dragon_diamond_build`、`rpc_dragon_diamond_decompose_skill`、`rpc_dragon_diamond_dianhua`、`rpc_dragon_diamond_enhance`、`rpc_dragon_diamond_free_treasure_box`、`rpc_dragon_diamond_inherit_enhance`、`rpc_dragon_diamond_inherit_skill`、`rpc_dragon_diamond_skill_collection_up`、`rpc_dragon_diamond_sym`、`rpc_dragon_diamond_trans_skill_level`、`rpc_shenbing_build`、`rpc_shenbing_buy_gift`、`rpc_shenbing_engrave`、`rpc_shenbing_enhance`、`rpc_shenbing_enhance_revert`、`rpc_shenbing_fetch_free_gift`、`rpc_shenbing_inherit_slots`、`rpc_shenbing_open_slot`、`rpc_shenbing_skill_switch`、`rpc_shenbing_take_off_diamond`、`rpc_shenbing_take_on_diamond`、`rpc_shenbing_unlock_slot_salog`、`rpc_shenbing_view_apply`、`rpc_take_off_shenbing`、`shenbing_sale_try_buy`。

**`imp_instance`**（5 条）　`apply_quit_space`、`instance_rm_save_point`、`rpc_instance_set_team_reward_mode`、`space_wanfa_yesu_get_house_status`、`space_wanfa_yesu_try_enter_house`。

**`imp_p10_fuben_shop`**（3 条）　`fuben_shop_get_fuben_token_reward`、`rpc_fuben_shop_attention_item`、`rpc_fuben_shop_try_refresh`。

**`imp_p10_inventory`**（11 条）　`bank_clear_up`、`bank_expand_capacity`、`bank_fetch`、`bank_store`、`bank_store_all`、`bank_unlock`、`rpc_shopping_cart_settle_stuffs`、`rpc_use_multi_stuffs`、`temp_bag_clear_bag`、`temp_bag_discard`、`temp_bag_fetch`。

**`imp_p10_scene`**（46 条）　`_interactcom_boat_get_entrance_fee`、`chat_send_ai_event`、`combat_enter_shoot`、`combat_leave_shoot`、`couple_ride_team_stop_from_client`、`emotion_begin`、`emotion_end`、`fall_begin_recover`、`fall_confirm_sit_request`、`fall_interrupt_help`、`fall_interrupt_recover`、`fall_offer_help`、`fall_offer_money`、`fall_report_distance`、`fall_request_other_sit`、`fall_set_forbid_disabled`、`interactcom_boat_invite`、`interactcom_boat_reply_invitation`、`navigate_out_of_stuck`、`rpc_cancel_couple_ride`、`rpc_check_change_move_speed`、`rpc_couple_ride_change_pos`、`rpc_couple_ride_invite_other`、`rpc_couple_ride_kick_follower`、`rpc_couple_ride_leave_riding`、`rpc_couple_ride_reply_invitation`、`rpc_couple_ride_try_stop_ride`、`rpc_emotion_to`、`rpc_interactcom_all_stop_id`、`rpc_interactcom_boat_confirm_attach`、`rpc_interactcom_boat_detach_client`、`rpc_interactcom_boat_exchange_pos`、`rpc_interactcom_boat_exchange_pos_accept`、`rpc_interactcom_boat_kick_all`、`rpc_interactcom_boat_occupy_seat`、`rpc_interactcom_boat_release_seat`、`rpc_interactcom_boat_seats_info`、`rpc_interactcom_boat_try_attach`、`rpc_interactcom_get_boat_state`、`rpc_interactcom_occupy_seats_info`、`rpc_interactcom_sit_down`、`rpc_interactcom_sit_down_by_no`、`rpc_monster_swim_change`、`rpc_shoot_interrupt`、`sync_anim`、`weather_get_server_open`。

**`imp_p11_dmj_pve`**（22 条）　`aggro_get_boss_first_hit_info`、`rpc_add_guild_fuben_join_no`、`rpc_dmj_set_resume_reward_num`、`rpc_dmj_single_failed`、`rpc_dmj_single_level`、`rpc_dmj_single_set_resume_reward_num`、`rpc_dmj_single_update_state`、`rpc_dmj_skill_level_up`、`rpc_dmj_skill_reset`、`rpc_get_cur_dmj_rank_index`、`rpc_giveup_choose_level`、`rpc_guild_guest_fuben_get_damage_info`、`rpc_guild_open_fuben`、`rpc_start_choose_level_by_leader`、`rpc_start_guild_fuben`、`rpc_trial_giveup`、`rpc_trial_select_level`、`rpc_trial_single_enter_space`、`rpc_trial_single_giveup`、`trial_single_change_duanwei`、`trial_single_decide_duanwei`、`trial_single_query_me_rank`。

**`imp_p11_pvp_guild`**（72 条）　`battle_team_create`、`battle_team_deal_invite`、`battle_team_invite`、`battle_team_kick`、`battlefield_collect_buff`、`battlefield_collect_lose_fire`、`battlefield_collect_start`、`battlefield_fire_fire`、`battlefield_get_battle_state`、`battlefield_leave_space`、`battlefield_match`、`battlefield_moba_get_weekly_combine_reward`、`battlefield_moba_match`、`battlefield_moba_remove_match`、`battlefield_new_collect_buff`、`battlefield_new_collect_start`、`battlefield_new_get_battle_state`、`battlefield_new_leave_space`、`battlefield_new_match`、`battlefield_new_remove_match`、`battlefield_remove_match`、`change_battle_team_leader`、`chiji_leave_feiting`、`chiji_leave_space`、`chiji_remove_first_season_level`、`chiji_set_flag`、`chiji_unset_flag`、`common_play_do_event`、`fair_lunjian_collect_teji`、`fair_lunjian_match`、`fair_lunjian_remove_match`、`fair_lunjian_reward`、`get_battlefield_moba_ping_fen`、`get_battlefiled_moba_statistics`、`guild_battle_interrupt_build_flag`、`guild_force_battle_build_flag`、`leave_battle_team`、`match_match`、`match_remove_match`、`revive_in_battlefield`、`revive_in_battlefield_moba`、`rpc_abandon_chiji_stuff`、`rpc_battlefield_moba_get_titles`、`rpc_check_cross_pvp_rank`、`rpc_equip_backup_chiji_stuff`、`rpc_equip_chiji_stuff`、`rpc_guild_declare_war_in_single_space`、`rpc_guild_declare_war_to_other_guild`、`rpc_guild_dispatch_baoku_reward_to_mem`、`rpc_guild_enter_force_battle_space`、`rpc_guild_force_battle_get_stronghold_info`、`rpc_guild_force_battle_info`、`rpc_guild_force_battle_leave`、`rpc_guild_receive_baoku_reward`、`rpc_pick_up_all_chiji_stuff`、`rpc_pick_up_chiji_stuff`、`rpc_switch_backup_chiji_equip`、`rpc_take_off_backup_chiji_equip`、`rpc_take_off_chiji_equip`、`rpc_treasure_cave_frisk`、`rpc_treasure_cave_leave`、`rpc_treasure_cave_sacrifice`、`rpc_treasure_cave_use_stuff`、`rpc_use_chiji_stuff`、`school_pvp_get_select_schools`、`treasure_exit_space`、`treasure_location_check`、`treasure_mining_continue`、`treasure_mining_prepare_check`、`treasure_mining_start`、`treasure_stop_navigation`、`treasure_vote_vote`。

**`imp_p11_team`**（31 条）　`arena_battle_end`、`damage_stat_clear_team`、`damage_stat_hide_self`、`damage_stat_set_sync_flag`、`pvp_state_set_alliance_protection`、`pvp_state_set_fightback_monster`、`pvp_state_set_fightback_player`、`pvp_state_set_guild_protection`、`pvp_state_set_pvp_mode`、`pvp_state_set_team_fightback_monster`、`pvp_state_set_team_fightback_player`、`pvp_state_set_team_protection`、`qiecuo_invite`、`qiecuo_reply`、`rpc_dummy_stat_refresh_rank`、`rpc_dummy_stat_start`、`rpc_dummy_stat_stop_manual`、`team_apply_merge`、`team_check_leader_in_safe_area`、`team_deal_invite_merge`、`team_deal_merge_apply`、`team_deal_recall`、`team_follow`、`team_invite_merge`、`team_recall`、`team_recall_all`、`team_set_advance_conf`、`team_set_target_and_level`、`team_set_to_leader`、`team_stop_all_follow_state`、`team_stop_follow`。

**`imp_p11_contacts`**（23 条）　`chat_group_dismiss`、`group_chat_confirm_invite`、`group_chat_create_group`、`group_chat_get_group_info`、`group_chat_get_latest_history`、`group_chat_invite_someone`、`group_chat_kick_someone`、`group_chat_leave_group`、`group_chat_set_member_extra`、`group_chat_set_name`、`group_chat_sync_last_read_seq`、`group_chat_transfer_group`、`rpc_chat_voice_switch`、`rpc_friend_remove_top_id`、`rpc_friend_set_top_id`、`rpc_jieyuan_enter_dead`、`rpc_special_follow_cancel_follow`、`rpc_special_follow_cancel_forbid_follow_me`、`rpc_special_follow_follow_someone`、`rpc_special_follow_forbid_follow_me`、`rpc_special_follow_set_do_not_disturb`、`rpc_special_follow_set_public_status`、`rpc_special_follow_set_remark`。

### 历史 22 种缺失请求

**P9**　`face_info_load_other`、`rpc_npc_collect`、`rpc_gameplay_xiulian_record`、`rpc_emotion_to`、`rpc_task_activity_do_motion`、`emotion_end`、`player_setting_get_server_info`。

**P10**　`rpc_monster_swim_change`、`rpc_check_change_move_speed`、`rpc_shopping_cart_settle_stuffs`、`combat_enter_shoot`、`sync_anim`、`combat_leave_shoot`、`rpc_shoot_interrupt`、`apply_quit_space`、`rpc_use_multi_stuffs`。

**P11**　`rpc_chat_voice_switch`、`rpc_jieyuan_enter_dead`、`rpc_check_cross_pvp_rank`、`school_pvp_get_select_schools`、`team_check_leader_in_safe_area`。

其中 21 种可分发。跨服榜只返回离线不可用和提示，侠缘死亡通知在未死亡或没有可核实关系时拒绝，不据此复活。`homeworld_get_tourist_site_with_tag` 仍按宅邸停工处理。这三种不计为完整玩法。

## 接线与字节码依据

[属性组合](../src/hjyy/sync/p9p11.py) 合并装备、任务、队伍和原有龙栖石子字段。登录时只为缺少的字段补默认值。校验覆盖 158 个目录根。竞技场、战队和天气的初始值随登录快照下发，已有周记录由原子结算处理。自动化使用独立临时库验证了旧档重复恢复、接线顺序和重登。

### P9　装备、成长、门派和任务

- `equip_studio_service.py:352/356`、`equip_jinglian_new.py:563/611` 和 `avatar/equips.py:818` 对应 100 级精炼和逐级成本。`mingzhui_select.py:401/405`、`mingzhui_compound_main.py:173/300` 和 `Equips:1321–1418` 区分孔位、正反面和组合。`equip_refine_enhance_float.py:135–252`、`equip_skill_exchange_float.py:238`、`equip_chuanshi.py:262` 用于洗练、特技兑换和传世转换。
- 服务端等级上限最高 129，保留可配置的较低封印与封顶经验。实测 Python 升级触发 10、90 级成就，星阵 138、139、140 检查 88、89、129 级边界。低阶宗派支持入门、切换和解读。`school_change_service.py:127–154` 核对转门派准入。`skill_fuzhiye_common.py:14–115`、`jungong_donate_tips.py:85/119/253/267` 核对关山正式任务与捐献，切换同步技能和装备，排除技能占位值 `-1`。
- 任务覆盖章号 8–13、57–59。按前置关系处理独立入口 90054 和终点 90122，验证 92123 的两个互斥选择。`task_service.py:1529` 与 `avatar/tasks.py:90` 核对界面确认，另验扣款、拍照、换装、动作和交互。`yiwen_service.py:53/112/162/173` 区分逸闻章节与任务编号，验证完成奖励只领一次。
- 大江湖按实际条件判断触发和冷却，覆盖已验证的范围、动作、NPC 好感赠礼、来信和部分奇遇。冻结范围截止 `goto_btn_config`。887 行触发配置可读，不代表所有后续事件都能执行。活跃只认实际完成的玩法，检查跨日、周上限和补领，十门派样本中，原组合按四个等级段分别为 55、60、90、60 分。加入编号 7、33、37、274 的有效完成记录后，测试覆盖的 60、61、108、109、129 级均能领到 100 档。19、29、30 级样本仍未达到 100 档。未下调门槛。这是[计分规则测试](../tests/unit/test_p9b_progression_events.py)，不代表每档均已真机实测。

### P10　神机万象、正式副本和物品

- 109 级起检查神兵、龙栖石、开孔继承、装备、退还和商店。按 `imp_shenbing.py` 与 `equip_artifact` 的调用形状接入，原 `dragon_diamond_stuffs_data` 保留旧物品。核验个人物品仓库、临时背包、购物车、多摞消耗及满包补发。银库与物品仓库独立。`avatar/bank.py:97` 和 `avatar/stuffs.py:490/932` 没有声明 `count`，`avatar/temp_bag.py:44` 有此字段。
- 原有 2040、2041、2050 加入 2042、2060、2070、2090、2091、2092、2085 及团本 2081、2082、2084、2126、2127。按场景 `event` 和 `save_point` 核验新增事件 7、8、25、26、41、42、54、55、59、210。2050 需要查房、选房和完成事件，未知事件不放行。逐本检查事件、首领与结算，十人场景检查移交、复活、掉线回本与掷点。
- `fuben_shop.py:377/443/574` 给出商品与解锁额度。九行 160 级商品拒绝购买。验证退场、脱困、救助、游泳、骑乘、天气、座位、乘船与射击相关处理，射击同步不会直接授权伤害。

### P11　秘境、竞技、帮派和共享记录

- `npc_func.open_dmj:887`、`imp_team.py:63–72`、`damijing_single_entrance.py:193/297–338` 和 `trial_single_consts.py:121` 对应组队选层、投票、单人段位及层号。两类秘境均按最低 109 级检查，场景参数 160 不是准入等级。周奖使用实际奖励编号，与展示邮件编号分开。帮派试炼支持 2044、2071、2083，拒绝 2105。金陵平盗场景为 11000。`bandit_boss_service.py:24–97`、`imp_bandit_boss.py:9` 和 `imp_combat.py:33` 证实四个请求与一个下行事件，`bandit_boss_do_event` 只作 S2C。
- `fair_lunjian_service.py:186–196`、`BattleFieldService:813`、`BattleFieldNewService:827`、`BattleMobaService:594` 对应登剑阁、公平论剑和雁门关。验证单挑、六人分队、据点、击杀、复活、生死剑冢缩圈和临时物品。七星秘宝按投票与挖掘进入洞窟。`guild_declare_battle_launch.py:346/348`、`guild_force_handler.py:29/122`、`avatar/guild.py:4453/4551` 对应宣战费用、据点和帮派金库奖励。
- 接入自动匹配、跟随、召回、安全区、切磋保护、战斗统计、木桩、本地榜单和好友设置。师徒招募通过实际注册表分发验证。检查红榜扣费和持久化、世界首领、行商、结义招募的重登或恢复路径。

## SERVER_DRAFT_POLICY 与未验范围

- 装备随机抽取、关山属性区间转换、神兵品质与词条权重采用本地策略。只向已有公式提供有依据的输入。紫微、人物志、兵器库、神兵在 `growth.source_totals` 中独立列示。尚未证实其对应的攻击或修为公式变量，不把这些汇总直接叠加到面板。
- 附魔槽开放项 148 与道具 324002 均需 160 级。宗派升阶要求 160 级技能及转生条件。兵器库 120 级入口仍需家园与设施条件，缺少条件时拒绝。星阵 137 要求 140 级，经验换潜能要求 160 级和转生。保留这些限制，未开放后期、练习副本、15/20 人本及停工内容。
- 焚玺有 47 条任务引用未在 `rewards`、`rewards_switch` 或 `rewards_old` 中找到的奖励 350112。仅结算独立声明的字段并记录缺口。尚未证实的任务触发、随机事件、奖励组合和客户端演出仍需复核。
- 旧副本 2040/2041 的孤立事件桥接、私有房间定位、天气周期、词缀与计时、本机匹配等待和缩编、积分及历史战窗按本地开服配置处理。结算防重不保证所有进行中的房间在进程重启后原地恢复。未连接外部匹配、支付或跨服服务。


## 自动化验收与复测

以下数字来自同一次完整运行。`scripts/run_e2e.py --all` 一次发现三个测试目录。各列互斥，合计数不再叠加定向复测。

| 单元 | 集成 | 端到端与模拟客户端自检 | 合计 | 失败 | 错误 | 用时 |
|---:|---:|---:|---:|---:|---:|---:|
| 1,850 | 124 | 252 | 2,226 | 0 | 0 | 574.779 秒 |

- `PYTHONPATH=src python3 -B scripts/prepare_tw_supplements.py --check` 通过。共 331,011 行、109,590,461 字节，无重建、无安装。日志 `runtime/HJYY-Dev/checks/wave-p9-p11/final-lock.log`。21 组新增目录均为 APFS 文件副本，668 个文件逐一匹配基线 SHA-256，无软链接。
- `PYTHONPATH=src python3 -B scripts/run_e2e.py --all` 通过。完整日志 `runtime/HJYY-Dev/checks/wave-p9-p11/final-e2e-3.log`，SHA-256 为 `009b7f5a56cb8d9839ac232dd359c395bcea3605c371ee0bbf13840ce5108cbe`。
- 注册表差异与签名见本地 `runtime/HJYY-Dev/checks/wave-p9-p11/routes.json`。以上日志留在本机运行目录。

复测修正了登录后重复提交、空队伍统计写入、仓库误发计数、旧测试模拟器对异步通知及原始角色编号的处理。等级、场景、成就和天气断言使用当前锁表。原有 252 项端到端检查数量未变。新增[跨模块集成测试](../tests/integration/test_wave_p9_p10_p11.py)共 29 项，包含真实环回会话和独立存档。

## 下一次真机验收清单

1. 使用独立副本，分别核对旧角色和新号登录、129 级封顶、转门派与关山往返、装备词条及星阵门槛。
2. 复走焚玺两种选择、独立子线和天下逸闻，核对动画、交互、未配置奖励提示及重登。
3. 检查神兵界面、临时背包、仓库、满包补发、2050 选房、十人分队与团灭复活、掉线回本及掷点。
4. 复测大小秘境跨周、帮派试炼、金陵平盗、三类战场、剑冢、七星、帮派宣战与夺宝，逐项比对本地持久化和客户端显示。

本地看板使用同名的 `.board.log` 副本。逐项核验名称唯一、每项以 `ok` 结束且总数等于原始日志的 `Ran` 与 `OK` 后，合并跨行描述和结果，移除计时及诊断提示。原始验收日志保持不变。

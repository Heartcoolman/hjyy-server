"""Archived TW 63.1.1.79 exclusions. No gameplay or storage code, server-only draft.

The literal allowlist is the P11 static scan's five exclusion sets, grouped
by exact call arity. The four 200-level face-deal calls are additional
(face_deal_info[1].char_level/sever_level, HD/bin_table/index210#38).
No prefix patterns: e.g. shared bag and chat calls must stay live. Every
entry was checked against the complete call scan, including alternate forms.
The registry removes live owners again when composing a reload snapshot.
"""
from types import MappingProxyType

from hjyy.config import ROOT
from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.protocol.rpc_index import calculate_rpc_index


# text_msg[168038], HD/bin_table/index110#0. imp_notice:15–18
# rpc_notice_pop(Int msg_no, List args) calls gui_service.pop_err_msg.
# skill_create_handler:476, zhenfa_data_handle:937, canbing_page_base:32,
# equip_cuifeng:624. common/errcode.ERR_LACK_LEVEL, text_msg[112006].
CAP_CATEGORY = '等级上限'
LEVEL = 112006
HOME_FROZEN = True  # SERVER_DRAFT_POLICY: same switch as the armory gate.
HOME_CATEGORY = '宅邸、家园及装修'
CLOSED = 168038  # 功能暂时关闭，请少侠耐心等待。
_GROUPS = (
    ('宅邸、家园及装修', 0, """
        band_task_end_play band_task_start_play big_home_get_all_auction_max_price
        big_home_get_lottery_register_info big_home_lottery_unregister big_home_pay_auction_house
        big_home_pay_lottery_estate big_home_recycle_house big_home_sale_consult
        home2022_couple_merge_ground home2022_friend_remove_request
        homeworld_flaunt_get_daily_reward homeworld_flaunt_refresh_visit_list
        homeworld_get_auction_state homeworld_get_next_auction_info homeworld_get_reservation_party
        homeworld_model_unlock_one_slot homeworld_pet_refresh_progress
        homeworld_recall_all_in_current_home homeworld_steal_succeed homeworld_toy_interactive_end
        hw_contest_renew_enroll hw_contest_request_send_vote_reward hw_party_get_box_all
        hw_xiayuan_cancel_dismiss_contract hw_xiayuan_request_dismiss_contract_single
        hw_xiayuan_request_other_gadget_count hw_xiayuan_request_share_house
        koi_breed_cancel_prepare koi_breed_close koi_breed_open koi_breed_prepare
        rpc_estate_shop_get_all rpc_get_special_npc_info
        rpc_guild_home_world_apply_enter_home_world_space rpc_home2022_estate_move_house
        rpc_home_delegate_get_buchang_reward rpc_homeworld_fish_expand_fish_capacity
        rpc_homeworld_fish_get_praise_count rpc_homeworld_garbage_fetch_all_items
        rpc_homeworld_theme_DJ_sit_down rpc_homeworld_theme_DJ_stand_up rpc_homeworld_theme_drink
        rpc_homeworld_theme_drink_give_up rpc_pinjian_try_leave_space
        rpc_recieve_model_weekly_reward send_reward_in_koi_lucky_activity
    """),
    ('宅邸、家园及装修', 1, """
        _homeworld_apply_saved_model big_home_get_auction_prices big_home_lottery_register
        big_home_lottery_team_register big_home_register_auction_info big_home_sell_auction_house
        big_home_unregister_auction_info get_famous_npc_info home2022_friend_set_score_rule
        home2022_get_estate_space_infos home2022_get_master_space_info home2022_leave_space_region
        homeworld_apply_model homeworld_cancel_npc_task homeworld_censer_plug
        homeworld_change_editor homeworld_community_levelup homeworld_confirm_invitation
        homeworld_convert_gadget_to_stuff homeworld_del_items_batch homeworld_dismantle_item
        homeworld_dismiss_npc homeworld_fish_fetch homeworld_fish_set_bling homeworld_fish_start_ai
        homeworld_fish_stop_ai homeworld_flaunt_add_welcome_gift
        homeworld_flaunt_get_welcome_gift_check homeworld_force_del_items_batch
        homeworld_free_pet_add_baby homeworld_free_pet_fetch_baby homeworld_free_pet_free_baby
        homeworld_get_can_reserve_public_party_ids homeworld_get_estate_brief
        homeworld_get_estate_brief_by_index homeworld_get_estate_brief_by_no
        homeworld_get_estate_house_info homeworld_get_estate_info homeworld_get_estate_info_by_no
        homeworld_get_hosting_public_party_ids homeworld_get_other_home_info
        homeworld_get_public_party_info homeworld_get_top_bids homeworld_get_tourist_site_with_tag
        homeworld_giveup_invitation homeworld_hefu_conflict_choose_result homeworld_invite_npc
        homeworld_make_npc_unplaced homeworld_modify_huasha_batch homeworld_move_item_batch
        homeworld_pet_fetch_baby homeworld_pet_fetch_mount homeworld_pet_free_baby
        homeworld_repair_item homeworld_repair_items_batch homeworld_set_barren
        homeworld_set_ground_brush homeworld_set_primary homeworld_set_season_switch
        homeworld_set_water_region homeworld_take_item homeworld_theme_control_panel_permission_sync
        homeworld_theme_control_panel_sync_light_data homeworld_theme_get_gadget_setting_data
        homeworld_try_cancel_party homeworld_try_change_guest_val homeworld_try_end_hosting_party
        homeworld_try_explore_party_box homeworld_try_set_share_val homeworld_unlock_ground_brusher
        homeworld_unlock_ground_brusher_batch homeworld_wall_paint_delete
        hw_4_contest_get_random_decorates hw_contest_change_desc hw_contest_enough_time_in_home
        hw_contest_request_recv_vote_reward hw_party_box_batch_change hw_xiayuan_ack_share_house
        hw_xiayuan_cancel_forbid_enter hw_xiayuan_send_contract_confirm_tonggao
        hwt_activity_cancel_collection hwt_activity_collect hwt_agree_an_activity_invitation
        hwt_try_join_an_activity interact_com_read_red_dot_notification koi_breed_select_stuff
        koi_breed_single_or_double koi_invite_breed npcshop_estate_refresh pet_npc_set_can_destroy
        rpc_dream_request_doodle rpc_get_dj_station_channel_token
        rpc_guild_home_world_cancel_produce_resource rpc_guild_home_world_speed_up_create_building
        rpc_guild_home_world_speed_up_produce_resource rpc_guild_home_world_try_recycle_building
        rpc_guild_home_world_try_upgrade_building rpc_harvest_all_farm_products
        rpc_home2022_attrs_clean rpc_home2022_estate_get_owners_info
        rpc_homeworld_avatar_watch_visitors rpc_homeworld_buy_plan_lack_gadget
        rpc_homeworld_decorate_apply_bought_plan rpc_homeworld_decorate_apply_own_plan
        rpc_homeworld_decorate_get_bought_plan_brush_ids rpc_homeworld_decorate_remove_bought_plan
        rpc_homeworld_fish_destroy_fish rpc_homeworld_fish_feed_all_fish
        rpc_homeworld_fish_free_fish rpc_homeworld_fish_sell_fish
        rpc_homeworld_garbage_fetch_one_item rpc_homeworld_level_up
        rpc_homeworld_model_house_get_fuying_value rpc_homeworld_model_house_get_gift_record
        rpc_homeworld_model_house_get_ranking rpc_homeworld_model_house_hit_hot_dot
        rpc_homeworld_play_piano rpc_homeworld_theme_DJ_music_delete
        rpc_homeworld_theme_bar_line_up_exit rpc_homeworld_theme_broadcast_dj_operation
        rpc_homeworld_theme_wine_buy rpc_hwt_arena_new_action_over rpc_hwt_arena_new_damage
        rpc_hwt_arena_new_join rpc_hwt_arena_new_leave rpc_hwt_daka rpc_hwt_delete_new_message_red
        rpc_hwt_dj_music_playlist_add rpc_hwt_get_collection_invitation rpc_hwt_try_cancel_activity
        rpc_hwt_try_reserve_activity rpc_interactcom_farm_corral_op_batch
        rpc_interactcom_farm_land_op_batch rpc_lbs_accept_friend rpc_lbs_refuse_friend_application
        rpc_lbs_remove_friend rpc_pay_for_hwt_activity rpc_select_mengjing
        rpc_workshop_produce_accelerate set_badge_choice try_get_farm_ground_main_info
        try_get_finished_ordersn_history wall_painting_rename world_koi_npc_interact
    """),
    ('宅邸、家园及装修', 2, """
        big_home_auction_offer_price breed_select_koi home2022_change_estate_name
        home2022_change_estate_welcome_str home2022_enter_space_region
        home2022_friend_accept_request homeworld_add_free_pet_food homeworld_bag_buy_gadget
        homeworld_buy_model homeworld_censer_burn homeworld_censer_compose_formula
        homeworld_change_estate_banner homeworld_change_estate_name homeworld_change_gadget
        homeworld_change_home_name homeworld_check_item homeworld_del_item
        homeworld_enter_community_house_preview homeworld_enter_community_space
        homeworld_get_estate_info_with_hostnum homeworld_lock_estate homeworld_model_modify_name
        homeworld_modify_huasha homeworld_pay_rent homeworld_pet_add_baby homeworld_pet_add_mount
        homeworld_recall_gadget_request homeworld_remove_friend_to_home
        homeworld_remove_self_from_friends homeworld_set_footprint
        homeworld_set_gadget_id_effects_visible homeworld_set_gadget_no_effects_visible
        homeworld_swap_space homeworld_theme_control_panel_gadget_set
        homeworld_theme_control_panel_permission_add_player
        homeworld_theme_control_panel_permission_remove_player
        homeworld_theme_control_panel_permission_set homeworld_toy_interactive_begin
        homeworld_transfer_house_to_system homeworld_try_cancel_reserve_party
        homeworld_try_delay_hosting_party homeworld_try_hold_party homeworld_try_modify_party
        homeworld_try_reservation_party homeworld_wall_paint_unlock hw_4_contest_get_range_decorates
        hw_4_contest_get_rank hw_4_contest_get_vote_num hw_change_hosting_party_kv
        hw_party_box_fetch_all hw_xiayuan_contract_ack_signature hw_xiayuan_contract_send_signature
        koi_reply_breed_invite rpc_apply_enter_cs_rp_activity_space rpc_estate_shop_buy
        rpc_estate_shop_refresh rpc_guild_home_world_change_resource
        rpc_guild_home_world_try_create_wasteland rpc_harvest_farm_production
        rpc_home2022_estate_check_in rpc_homeland_accept_qiuqian rpc_homeland_adjust_qiuqian
        rpc_homeland_push_qiuqian_add rpc_homeworld_bank_temp_bag_to_homeworld_bank
        rpc_homeworld_copy_yuepu rpc_homeworld_event_fetch rpc_homeworld_fish_change_name
        rpc_homeworld_fish_get_db_data rpc_homeworld_play_instrument_state_change
        rpc_homeworld_theme_DJ_music_upload_to_uwsgi rpc_homeworld_theme_bar_line_up_join
        rpc_hwt_activity_announcement_set rpc_hwt_activity_vote_one_vote rpc_hwt_add_tag
        rpc_hwt_billboard_occupy rpc_hwt_dj_music_exchange_index rpc_hwt_dj_music_playlist_remove
        rpc_hwt_pay_for_home rpc_hwt_update rpc_interactcom_farm_preset
        rpc_interactcom_farm_preset_batch rpc_pinjian_try_enter_space rpc_workshop_unlock_box
        try_finish_ordersn try_kick_out_ordersn wall_paint_comment wall_painting_edit
    """),
    ('宅邸、家园及装修', 3, """
        avatar_dianzan_homeworld_fish collection_progress_set_home_bgm common_vote_join_vote
        common_vote_publish_vote home2022_friend_add_friend_to_home home2022_union_accept_invitation
        home2022_union_send_invitation homeland_delete_dye_plan homeland_save_dye_plan
        homeworld_add_friend_to_home homeworld_censer_compose_free homeworld_change_estate_badge
        homeworld_feed_npc homeworld_fetch_avatars homeworld_fish_add_food
        homeworld_fish_move_position homeworld_get_all_party_info homeworld_kick_someone
        homeworld_move_home_between_estates homeworld_move_npc_position homeworld_pet_add_food
        homeworld_save_self_model homeworld_submit_items_to_npc homeworld_transfer_house_to_sell
        homeworld_use_thief_item hw_4_contest_enroll hw_contest_cast_vote hw_contest_enroll
        hw_xiayuan_confirm_contract hw_xiayuan_forbid_other_enter
        message_board_add_home_announcement message_board_get_home_msg message_board_like_home
        rpc_guild_home_world_start_offline_work rpc_guild_home_world_try_move_building
        rpc_guild_home_world_try_rebuild_building rpc_homeland_control_qiuqian
        rpc_homeworld_bank_clear_up_bag rpc_homeworld_bank_expand_capacity
        rpc_homeworld_bank_fetch_items rpc_homeworld_bank_unexpand_capacity rpc_homeworld_save_yuepu
        rpc_hwt_activity_topic_set rpc_hwt_billboard_change_player_state
        rpc_hwt_dj_music_change_name rpc_hwt_home_showed rpc_interactcom_farm_produce
        rpc_lbs_apply_friend rpc_pinjian_try_add_exp_by_money rpc_pinjian_try_answer
    """),
    ('宅邸、家园及装修', 4, """
        big_home_make_appoint homeworld_enter_space homeworld_fish_arrange
        homeworld_get_classify_public_party_info homeworld_npc_xiuli_task_add_money
        homeworld_set_access_right homeworld_set_wall_paint hongbao_request_bw_home_estate_send
        hw_4_contest_vote message_board_add_home_message rpc_dashang
        rpc_guild_home_world_produce_resource rpc_guild_home_world_try_create_building
        rpc_homeworld_bank_fetch_one_item rpc_homeworld_bank_move_all_to_garbage
        rpc_homeworld_bank_move_item_to_garbage rpc_homeworld_bank_store_all_item
        rpc_homeworld_bank_store_one_item rpc_homeworld_decorate_buy_plan
        rpc_homeworld_theme_DJ_update_music rpc_hwt_activity_vote_start
        rpc_pinjian_try_create_pinjian_space
    """),
    ('宅邸、家园及装修', 5, """
        homeland_adjust_dye_plan homeland_use_dye_plan homeworld_assign_npc_task
        homeworld_auction_bid homeworld_npc_butler_task_add_money homeworld_place_npc_at_home
        rpc_homeworld_decorate_dashang_plan rpc_hwt_billboard_place
    """),
    ('宅邸、家园及装修', 6, """
        message_board_update_home_msg npc_tanqin_finish_one
    """),
    ('宅邸、家园及装修', 8, """
        homeworld_move_item homeworld_use_owner_stuff_to_add
    """),
    ('宅邸、家园及装修', 9, """
        homeworld_use_stuff_to_add homeworld_use_stuff_to_add_batch
    """),
    ('侠缘休闲', 0, """
        action_state_stop_action jieyuan_pray_do_search rpc_ask_member_to_rent_xy_space
        rpc_couple_jump_try_enter_p4 rpc_couple_member_to_jump_falling rpc_couple_ready_end
        rpc_xy_double_instance_npc_dialog_over rpc_xy_double_instance_tree_dialog
        rpc_xy_double_instance_trigger_adventure rpc_xy_parade_detach_vehicle
        rpc_xy_parade_get_parade_datetime rpc_xy_party_clear_notified_receive_gift
    """),
    ('侠缘休闲', 1, """
        jieyuan_fake_decouple_confirm jieyuan_pray_do_pray jieyuan_pray_remove_task
        rpc_answer_leader_to_rent_xy_space rpc_couple_jump_p3_waiting_accept
        rpc_couple_jump_report_anim_parameters rpc_couple_jump_report_pos
        rpc_couple_jump_report_stage rpc_couple_jump_stop_jump
        rpc_interactcom_collect_one_interactcom rpc_rent_xy_party_space
        rpc_xy_double_instance_has_jade_pendant rpc_xy_double_instance_remove_jade_pendant
        rpc_xy_double_instance_reply_adventure rpc_xy_double_instance_switch_forbidden
        rpc_xy_parade_create_box rpc_xy_parade_get_current_parade rpc_xy_parade_mount_vehicle
        rpc_xy_party_buy_gadget rpc_xy_party_receive_gift rpc_xy_party_use_title_stuff
        rpc_xy_tour_enter_public_space rpc_xy_tour_pre_entering_space rpc_xy_tour_start_to_vote
        rpc_xy_tour_unlock_space_forever rpc_xy_tour_vote
    """),
    ('侠缘休闲', 2, """
        jiayuan_pray_drop_pid
        rpc_couple_jump_start_jump rpc_do_invite_couple_sitdown rpc_xy_double_instance_push_gate
        rpc_xy_double_instance_reunion rpc_xy_party_get_title_stuff rpc_xy_party_put_title_stuff
        rpc_xy_party_send_invitations rpc_xy_tour_buy_ticket rpc_xy_tour_use_experience_coupon
    """),
    ('侠缘休闲', 3, """
        jieyuan_pray_real_name_confirm rpc_interactcom_fire_all_fireworks rpc_xy_parade_book_parade
        rpc_xy_parade_rebook_parade rpc_xy_party_recall_title_stuff
        rpc_xy_party_update_invitation_msg rpc_xy_party_update_title_stuff rpc_xy_party_use_gift
        rpc_xy_party_write_invitation_msg rpc_xy_party_write_title_stuff
    """),
    ('侠缘休闲', 5, """
        rpc_interactcom_set_diy_flower
    """),
    ('乐坊及乐器', 0, """
        band_abort_road_show band_composition_cancel band_composition_finish band_create_team
        band_exit_watch_road_show band_finish_road_show band_invite band_quit
        rpc_band_get_week_reward rpc_band_level_up rpc_get_band_task_reward_flag
    """),
    ('乐坊及乐器', 1, """
        band_begin_road_show band_composition_change_record_state band_composition_make_song_publish
        band_demise_leader band_invite_other_player band_invite_vote_reply band_join_road_show
        band_kick_player band_modify_team_name band_rm_manager band_set_badge band_set_manager
        band_task_get_task_by_no band_unset_badge band_use_badge band_vote_reply
        band_watch_road_show rpc_band_del_fans_title rpc_band_get_fans_title rpc_band_set_fans_title
        rpc_dashang_band_send_gift
    """),
    ('乐坊及乐器', 2, """
        band_enter_music_mode rpc_band_equip_fans_title
    """),
    ('宠物', 0, """
        destroy_pet_npc destroy_realpet expand_realpet_capacity realpet_battle_cancel
        realpet_battle_cancel_prepare realpet_battle_challenge realpet_battle_close
        realpet_battle_fail realpet_battle_prepare realpet_breed_cancel_prepare realpet_breed_close
        realpet_breed_open realpet_breed_prepare rpc_pet_start_ai rpc_pet_stop_ai
    """),
    ('宠物', 1, """
        create_pet_npc create_pet_npc_with_ts free_realpet pet_combat_skill_button_click
        pet_switch_mate realpet_battle_accept_challenge realpet_battle_accept_invite
        realpet_battle_refuse_invite realpet_battle_select realpet_breed_select_pet
        realpet_breed_select_stuff realpet_invite_breed summon_realpet
        treasure_single_start_pet_mine treasure_single_summon_pet
    """),
    ('宠物', 2, """
        change_realpet_chenwei change_realpet_name pet_interaction_end pet_interaction_end_by_mate
        pet_interaction_pause pet_interaction_pause_by_mate realpet_battle_invite
        realpet_reply_breed_invite set_pet_name
    """),
    ('宠物', 3, """
        pet_add_exp_use_stuff pet_favor_add_favor_use_stuff pet_interaction_begin
        pet_interaction_begin_by_mate pet_mood_add_mood_use_stuff pet_satisfy_add_satisfy_use_stuff
        pet_send_ai_event
    """),
    ('停工休闲玩法', 0, """
        flute_add_chuixue_buff flute_remove_chuixue_buff mahjong_get_one_new_tile
        pageant_final_cancel_prepared pageant_final_prepared pageant_final_reward_box
        pageant_get_space_no pageant_pass_init pageant_qte_add
        pagent_final_fireworkds_reward_receive reversi_get_chessboard reversi_publish_invite_msg
        rpc_cock_fight_giveup rpc_cock_fight_over rpc_fetch_bear_from_npc
        rpc_get_tavern_channel_token rpc_guild_hotpot_obtain_foods rpc_hide_seek_abandon
        rpc_hide_seek_leave_space rpc_hide_seek_start_match rpc_hide_seek_stop_match
        rpc_hide_seek_use_sneer rpc_pageant_recommend rpc_pageant_reward rpc_pageant_score
        rpc_pinjiu_leave_desk rpc_pinjiu_punish rpc_start_pinjiu rpc_take_back_cock
        rpc_take_out_cock rpc_tavern_leave_space rpc_tea_house_add_task
        rpc_werewolf_game_start_battle rpc_winter_hotpot_obtain_foods
        rpc_world_guild_money_tree_lottery tavern_battle_pause_repair tavern_battle_repair
        tavern_battle_spitting tavern_battle_stop_help tavern_battle_stop_laugh whorehouse_open_ui
    """),
    ('停工休闲玩法', 1, """
        mahjong_do_event mahjong_move_tile pageant_answer pageant_final_change
        pageant_pass_dress_on_off pageant_pass_reward pageant_qte_effect pageant_spacetator_in_space
        pageant_wait_and_hit_buff reversi_enter_npc_space reversi_give_in rpc_bear_match_drink
        rpc_bear_match_start_game rpc_doujiu_leave_desk rpc_fetch_bear_from_npc_for_doujiu
        rpc_fruit_ninja_end rpc_fruit_ninja_game_start rpc_fruit_ninja_start
        rpc_get_bear_after_commit_story rpc_guild_hotpot_add_food rpc_guild_hotpot_began
        rpc_guild_hotpot_cancel_ready rpc_guild_hotpot_fan rpc_guild_hotpot_leave_table
        rpc_guild_hotpot_place_seasoning rpc_guild_hotpot_ready rpc_guild_hotpot_take_back_seasoning
        rpc_guild_hotpot_take_food rpc_guild_money_tree_get_lottery_reward
        rpc_guild_money_tree_modify_context rpc_guild_open_money_tree rpc_invite_cock_fight
        rpc_invite_join_desk rpc_join_bear_match rpc_lagnrensha_guanzhan_history rpc_pageant_upload
        rpc_pinjiu_desk_sit_down rpc_pinjiu_drink rpc_pinjiu_kick rpc_pinjiu_roll
        rpc_player_use_pinjiu_desk rpc_provide_pinjiu_stuff rpc_request_enter_whorehouse
        rpc_request_join_desk rpc_rm_bear_for_story rpc_send_cock_fight_invite
        rpc_werewolf_game_kick_room rpc_werewolf_game_modify_room
        rpc_werewolf_game_sync_room_by_room_id rpc_winter_hotpot_add_food
        rpc_winter_hotpot_cancel_ready rpc_winter_hotpot_fan rpc_winter_hotpot_kick_off
        rpc_winter_hotpot_leave_table rpc_winter_hotpot_place_seasoning rpc_winter_hotpot_ready
        rpc_winter_hotpot_take_back_seasoning rpc_winter_hotpot_take_food
        rpc_youxue_check_can_answer tavern_battle_choose_enter_jianyu tavern_battle_choose_faction
        tavern_battle_choose_faction_midway tavern_battle_choose_work tavern_battle_help_repair
        tavern_battle_laugh_repair
    """),
    ('停工休闲玩法', 2, """
        chat_dec_tavern_personal_unread_num chat_get_tavern_personal_chat_history pageant_pass_done
        pageant_pass_fetch_task reversi_apply_move reversi_notify_invite_game rpc_add_adore_value
        rpc_answer_question_in_whorehouse rpc_bear_set_points rpc_guild_money_tree_lottery
        rpc_mahjong_share_mahjong rpc_pageant_vote rpc_player_start_bear_match
        rpc_process_invite_join_desk rpc_process_request_join_desk rpc_provide_bear_match_stuff
        rpc_response_cock_fight rpc_set_champion_name rpc_set_doujiu_auto rpc_whorehouse_action_end
        rpc_youxue_answer_quest tavern_set_jinyan
    """),
    ('停工休闲玩法', 3, """
        pageant_final_borrow pageant_final_help pageant_pass_borrow pageant_pass_challenge
        rpc_answer_question_in_whorehouse_festival rpc_bet_bear_match rpc_doujiu_invite_sb
        rpc_mahjong_exchange_npc_mahjong rpc_match_bear_process rpc_send_skill_info
        rpc_tea_house_try_answer rpc_werewolf_game_create_room rpc_werewolf_game_enter_room
    """),
    ('停工休闲玩法', 4, """
        pageant_final_fireworkds pageant_final_lend reversi_apply_join_game
        rpc_doujiu_process_invite
    """),
    ('停工休闲玩法', 5, """
        pageant_final_vote pageant_pass_lend
    """),
    (CAP_CATEGORY, 0, 'canbing_open_menu'),
    (CAP_CATEGORY, 1, 'rpc_created_skill_by_seg rpc_formation_activate'),
    (CAP_CATEGORY, 2, 'rpc_equip_cuifeng'),
    ('面对面交易', 5, """
        rpc_cancel_face_deal rpc_launch_face_deal rpc_receive_face_deal rpc_reject_face_deal
    """),
)

# Caller-specific shapes from homeland_contract:66 and treasure_single:390.
# The other three overloads are all positional. Do not accept arbitrary kwargs.
_ALTERNATES = {
    'homeworld_apply_model': ((3, ()),),
    'homeworld_enter_space': ((5, ()),),
    'reversi_publish_invite_msg': ((1, ()),),
    'homeworld_change_home_name': ((2, ('flag',)),),
}


def _declarations():
    result = {}
    for category, count, names in _GROUPS:
        for name in names.split():
            if name in result:
                raise ValueError(f'Duplicate frozen RPC {name}')
            keys = ('pos',) if name == 'treasure_single_summon_pet' else ()
            result[name] = category, ((count, keys), *_ALTERNATES.get(name, ()))
    return MappingProxyType(result)


DECLARATIONS = _declarations()


def eligible(installed=None, *, active=(), catalog=None):
    """Constrain declarations to the local diagnostic names and verified calls."""
    if installed is None:
        installed = load_rpc_names(ROOT / 'data/rpc_names.json')
    for name, (category, shapes) in DECLARATIONS.items():
        if not HOME_FROZEN and category == HOME_CATEGORY:
            continue
        if name in active or installed.get(calculate_rpc_index(name)) != name:
            continue
        if catalog is not None:
            row = catalog.get(name)
            if row is None or 'C2S' not in row.directions:
                continue
            if {(n, len(keys)) for n, keys in shapes} != set(row.sampled_arities):
                raise ValueError(f'Changed frozen RPC signature {name}')
        yield name, shapes


# imp_xy_party:11 and xy_party_consts:9–10,17–22. xy_party_service:431–440
# uses error events 7/8 to reset the invitation's wait flag and 18/19 to
# refresh title controls. The error branch itself displays the translated tip.
_PARTY = {
    'rpc_xy_party_write_invitation_msg': 7, 'rpc_xy_party_update_invitation_msg': 8,
    'rpc_xy_party_write_title_stuff': 15, 'rpc_xy_party_update_title_stuff': 16,
    'rpc_xy_party_put_title_stuff': 17, 'rpc_xy_party_recall_title_stuff': 18,
    'rpc_xy_party_get_title_stuff': 19, 'rpc_xy_party_use_title_stuff': 20,
}
# face_deal_consts:9–12, imp_face_deal:10, face_to_face_deal:269–277,291–299.
_FACE = {f'rpc_{verb}_face_deal': f'e_rpc_try_{verb}_a_face_deal'
         for verb in ('launch', 'cancel', 'receive', 'reject')}


def received_deal_failure():
    # face_deal_confirm_page:214 and face_deal_consts:13. The buyer
    # listens for the query result separately from the receive operation.
    return 'rpc_face_deal_back', dict(event='e_rpc_try_fetch_received_face_deal',
                                      errcode=CLOSED, is_other=False)


# imp_homeworld_bank:13–72 and imp_interactcom_farm:59–71. Error events carry
# no successful inventory, prices, tokens, house instances or transaction ids.
_REFRESH = frozenset("""
    rpc_homeworld_bank_clear_up_bag rpc_homeworld_bank_fetch_items
    rpc_homeworld_bank_fetch_one_item rpc_homeworld_bank_move_all_to_garbage
    rpc_homeworld_bank_move_item_to_garbage rpc_homeworld_bank_store_one_item
    rpc_homeworld_bank_temp_bag_to_homeworld_bank rpc_homeworld_garbage_fetch_one_item
    rpc_interactcom_farm_produce rpc_harvest_farm_production
    rpc_workshop_produce_accelerate rpc_workshop_unlock_box
""".split())
# imp_interactcom_farm:83–114, homeland_bank_service:186–208, imp_homeworld:47.
_SHOW_ERROR = frozenset("""
    rpc_interactcom_farm_preset rpc_interactcom_farm_preset_batch
    rpc_interactcom_farm_land_op_batch rpc_interactcom_farm_corral_op_batch
    rpc_homeworld_bank_expand_capacity rpc_homeworld_bank_unexpand_capacity
""".split())


async def reject(session, name, args):
    """A single terminal response path. Log method and category only."""
    if session.state != 'IN_GAME':
        return
    category, _ = DECLARATIONS[name]
    session.log('world', event='frozen_feature_rejected', category_name=category,
                rpc_name=name, reason='level_cap' if name in _FACE or category == CAP_CATEGORY else 'frozen')
    if category == CAP_CATEGORY:
        # zhenfa_data_handle:937 sends the integer formation number.
        # imp_formation:34–50 uses E_OP_ACTIVATE for the terminal error.
        if name == 'rpc_formation_activate' and type(args[0]) is int:
            return await session.reply('rpc_formation_operation_back', 5, 121706, {})
        return await session.reply('rpc_notice_pop', LEVEL, [])
    if name in _PARTY:
        return await session.reply('rpc_xy_party_operation_callback', _PARTY[name], CLOSED, {})
    if name == 'rpc_xy_double_instance_reply_adventure':
        # imp_xy_tour:19–25, xy_double_instance_consts:15 and
        # couple_dungeon_service:56–63 call notify_reject even in the wait panel.
        return await session.reply('rpc_xy_double_instance_do_event',
                                   dict(event='e_other_reply_adventure', e_c=CLOSED, data={}))
    if name in _FACE:
        return await session.reply('rpc_face_deal_back',
                                   dict(event=_FACE[name], errcode=CLOSED, is_other=False))
    if name in _SHOW_ERROR:
        data = {}
        if name == 'rpc_homeworld_bank_unexpand_capacity' and type(args[2]) in (str, bytes, int):
            data['gadget_id'] = args[2]  # homeland_bank_service:184,204–208
        return await session.reply(name + '_back', CLOSED, data)
    if name in ('rpc_hide_seek_start_match', 'rpc_homeworld_level_up'):
        # hide_seek_service:76–77 and imp_homeworld:47 display the message.
        return await session.reply(name + '_back', CLOSED)
    if name == 'rpc_estate_shop_refresh':
        return await session.reply(name, CLOSED, [])  # imp_estate_shop:36–37
    if name == 'rpc_estate_shop_buy':
        # imp_estate_shop:49–60 checks the length BEFORE testing err.
        # homeland_service:4515 supplies the two original selectors.
        if all(type(v) in (int, str, bytes) for v in args):
            return await session.reply(name, CLOSED, list(args))
    elif name == 'rpc_estate_shop_get_all':
        # imp_estate_shop:23 unpacks even a failure. No listings are created.
        await session.reply(name, CLOSED, [[], 0])
    elif name == 'rpc_homeworld_garbage_fetch_all_items':
        await session.reply(name, CLOSED)  # imp_homeworld_bank:67–70
    elif name in _REFRESH:
        await session.reply(name + '_back', CLOSED, {})
    await session.reply('rpc_notice_pop', CLOSED, [])

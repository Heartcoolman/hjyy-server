# 台服安卓 63.1.1.79 个人方案保存

离线安卓实测范围见文末。手机日志 checks/phone-play/repair/before-unknown_rpc.jsonl 和 rpc_catalog_full.json 确认 rpc_makeup_save_face_plan(dict,int) 及 numerical_plan_set_attr(int,dict)。日志没有保存实参内容。

- face2/face_makeup_page.py:131–147、cloth_new/cloth_face_makeup_page.py:165–181 首次填缺少的免费槽。hotface_coefficient[1]（HD index150#72）free_makeup 为 2。仅允许本人 base.face_info 的原始 V2 字节和 face_util.py:46–55、294–314、351–358 解析出的 face、hair，禁止更换已有面容。avatar/appearance.py:28 声明 makeup_plan 为持久化私有映射。登录时它与创角预览同属一个 appearance，首次增量也只能改子字段。
- imp_face_info.py:89–105 按 rpc_makeup_event_back 的 err、event、data 分发。text_msg 的 136028、136032、136033 分别用于面容数据读取、非妆容部位变化、旧版本错误。FaceService.require_face_info:152–159 另外通过 storage.filter_by_range 读取 face_info_plan。_on_buy_succ:249–252 派发 E_FACE_PLAN，face_part_right.py:71–72 再次查询，cloth_face_makeup_page.py:153–155 即使 with_refresh=False 也会重新补空槽。完全相同的重复包不再触发变更事件，以免空查询结果反复触发保存。此处没有 HTTP 读取、改妆或付费扩容，未验证界面重读。
- bag_new/plan_set.py:102–145、173–181、199–220、253–270、321–338、1325–1330 使用默认 1、整份保存及装备或奉天玉局部保存。numerical_plan_switch[1]（HD index14#70）plan_maxnum 为 3，2、3 需预先解锁。装备字典按本人已穿戴的实例 ID 保存 refine_plan=0、teji_no 取自 passive_skill（缺省 -1）。
- avatar/numerical_plan.py:21–37 区分方案内容和 current_plan_no。只保存已开放加点和已有秘笈方案，不切换或穿戴。缺少阵法、人物志、宝石和奉天玉依据时拒绝非空引用。numerical_plan_consts.py:18、22–36 和 imp_numerical_plan.py:18–22 确认 rpc_numerical_plan_back('e_numerical_set_plan', err, {}) 及 181217–181228 的错误类别。
- 安卓 steps-play/errors.log 复现第一次保存时 replay.check 拒绝缺失父字段。创建消息已合并 appearance，存档此前无该私有根。重放仅给本人首次增量补上已发送的父字典，仍校验路径、操作和最终内容，不能覆盖创角预览。
- 独立安卓 verified 限默认方案一首次保存（plans.png）和衣柜试装妆容页初始化。face-replay-before.log 和 face-replay-after.log 覆盖父字典问题。face-saved.png 与 plans-play/protocol.jsonl 记录两次新写、四次重复未写，未再断线。不含切换、解锁或外部存储重读。

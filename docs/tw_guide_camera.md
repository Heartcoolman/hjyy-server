# 玄沙舵首次视角与摇杆（台服 63.1.1.79，server-only draft）

- `guider_service.py:59–71` 把账号本地 camera_mode 非空视为第 72 段已完成。`guider_manager.py:261–271,304–306,565–567` 用这份列表检查前置。第 72 段仅含步骤 154，打开 CAMERA_SETTING_FIRST。第 1 段仅含步骤 1，依赖 72，两段最高都是 2 级。
- `guider_service.py:169–172` 按角色检查 is_guider_choose。`guider_choose.py:26–51` 右侧萌新保存选择后直接打开视角框。`file_access.py:174–204,238–246` 与 `sqlitedict_access.py:62–80` 将角色选项按角色编号保存。已设过视角的账号新建角色仍可能同时打开摇杆教学和视角框。
- `camera_setting_first.py:69–98,119–125` 要先选左侧 2.5D 或右侧 3D 再确定。背景遮罩默认吞触摸（`gui_controller.py:1563–1578`）。`guider_dialog.py:469–483` 强制教学又吞掉允许区域以外的触摸。`isle-joy-a.png` 记录两个界面重叠。服务器无法直接关闭本地弹窗。
- 复测时用同一角色正常重登，保留已选萌新的本地设置。若只显示摇杆，按住左下方向上滑，等约一秒。`guider_area[12]` 左半屏下 40% 和 `camera_misc[1]` 左 30% 下半屏相交，1280×720 可从 (160,575) 滑到 (280,480)。`player_joystick.py:148–204` 发送 E_INPUT_WALK，`guider_dialog.py:45,276–288,958–964` 响应并按第 1 步 sleep_time 等待。
- `guider_manager.py:727–740,774–789` 先报告 guide_start(段号) 与 guide_process_step(段号,步骤号,1)，结束时先 guide_finish(段号) 再报告步骤结束。`imp_guide.py:11` 的 guide_finish_back 仍只在本人完成记录提交后发送。
- 本服不能读取 camera_mode。本地兼容只限自动序章、场景 74、本人正在追踪的初始任务 15229、没有任何 72 记录。开始请求只记会话意图，收到第 1 段第 1 步开始才保存未完成的摇杆记录，真实结束请求才能写完成。永不代填 72 或任务目标。其余前置保持原样。
- 协议日志 guide_transition 只记录表中可核对的段号、前置、所属步骤、阶段和处理结果，不输出输入原文、任务实例号或本地偏好。首轮 05:48:28 日志只有 prerequisite、not_started，不能据此倒推当时的具体请求参数。

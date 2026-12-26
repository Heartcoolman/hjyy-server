"""Opt-in template for an isolated TW 63.1.1.79 test copy only.

No client imports, clock edits, on-disk changes or installation on import.
Bindings come from the test harness. See docs/p12_festival_client_hook_spec.md.
This module deliberately uses the client's Python 2 compatible syntax.
"""


def install(util, manager_module, manager, festival_service, sale_service,
            read_windows, now_int, timestamp_to_datetime, current_entrance):
    """Return (on_windows_changed, uninstall). Bind instances on the test copy."""
    patches = []

    def bind(target, name, wrapper):
        local = name in vars(target)
        original = getattr(target, name)
        replacement = wrapper(original)
        setattr(target, name, replacement)
        patches.append((target, name, original, replacement, local))

    def changed():
        # FestivalActivityManager:237 builds this lazily. It may have already
        # discarded a 2018 entry before the first GM notification arrived.
        manager._festival_config_cache.clear()

    def undo():
        while patches:
            obj, name, old, new, local = patches.pop()
            if getattr(obj, name) is new:
                if local:
                    setattr(obj, name, old)
                else:
                    delattr(obj, name)
        changed()

    def enabled():
        current = now_int()
        for festival, slot in (read_windows() or {}).items():
            # Ignore unrelated, named members of ActivityOpenInfo.
            if not hasattr(slot, 'get') or not slot.get('active_modes'):
                continue
            start = slot.get('start_ts')
            end = slot.get('end_ts')
            until = slot.get('exchange_until')
            phase = slot.get('phase')
            if isinstance(phase, bytes):
                phase = phase.decode('ascii')
            if start is None or end is None or until is None:
                continue
            if phase == 'running' and start <= current < end:
                yield festival, slot, end
            elif phase == 'exchange_only' and end <= current < until:
                yield festival, slot, until

    def date_tuple(stamp):
        value = timestamp_to_datetime(stamp)
        return (value.year, value.month, value.day, value.hour, value.minute, value.second)

    def whole(original):
        def get_whole_festival_time(festival_id):
            for festival, slot, stop in enabled():
                if festival_id == festival:
                    return date_tuple(slot['start_ts']), date_tuple(stop)
            return original(festival_id)
        return get_whole_festival_time

    def opened(original):
        def check_activity_opened(mode_id):
            if any(mode_id in slot['active_modes'] for _, slot, _ in enabled()):
                return True, 'doing'
            return original(mode_id)
        return check_activity_opened

    def in_time(original):
        def check_activity_in_time(mode_id, *args, **kwargs):
            if any(mode_id in slot['active_modes'] for _, slot, _ in enabled()):
                return True
            return original(mode_id, *args, **kwargs)
        return check_activity_in_time

    def entrance(original):
        def check_is_entrance_open(*args, **kwargs):
            # The expression carries only num_list. 1008 and 1009 even share
            # the same list. Use the rendering context, not a host-list guess.
            active = current_entrance()
            if active is not None and any(n == active for n, _, _ in enabled()):
                return True
            return original(*args, **kwargs)
        return check_is_entrance_open

    def remain(original):
        def _sale_stuff_remain_time(stuff_info):
            for _, slot, stop in enabled():
                if stuff_info.get('data_index') in slot.get('shops', ()):
                    return max(0, stop - now_int())
            return original(stuff_info)
        return _sale_stuff_remain_time

    try:
        # Keep aliases imported by value in the manager module in sync.
        for name, adapter in (('get_whole_festival_time', whole),
                              ('check_activity_opened', opened)):
            imported = getattr(manager_module, name, None) is getattr(util, name)
            bind(util, name, adapter)
            if manager_module is not util and imported:
                bind(manager_module, name, adapter)
        bind(manager, 'check_activity_in_time', in_time)
        bind(festival_service, 'check_is_entrance_open', entrance)
        bind(sale_service, '_sale_stuff_remain_time', remain)
        changed()
    except Exception:
        undo()
        raise
    return changed, undo

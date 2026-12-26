import json


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate local identity field')
        result[key] = value
    return result


def _matches(value, expected: str) -> bool:
    if isinstance(value, bytes):
        try:
            value = value.decode('utf-8')
        except UnicodeDecodeError:
            return False
    return value == expected


def local_uid(auth, stats, server_id, config) -> str | None:
    """Only interpret the synthetic uid in an allowlisted local test envelope."""
    if not isinstance(auth, dict) or not isinstance(stats, dict):
        return None
    if type(server_id) is not int or server_id != config.server_id:
        return None
    raw = auth.get('authjson')
    if not isinstance(raw, (bytes, str)) or len(raw) > 4096:
        return None
    try:
        data = json.loads(raw, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    secondary = auth.get('37wanpc', {})
    if not isinstance(secondary, dict):
        return None
    # The simulator sends one uid. The local Android build sends a JSON
    # sdkuid and a separate property dictionary with byte string values.
    if 'sdkuid' in data or secondary:
        uid = data.get('sdkuid')
        if not isinstance(uid, str) or 'uid' in data:
            return None
        if not (_matches(secondary.get('channel'), 'dev_local') and
                _matches(secondary.get('uid'), uid)):
            return None
    else:
        uid = data.get('uid')
    return uid if isinstance(uid, str) and uid in config.users else None

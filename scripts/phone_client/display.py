# -*- coding: utf-8 -*-
# Loaded by the existing local development client (Python 2.7).
# Operate at the last display step. Leave login data, input fields and tables alone.
import json as _zh_json
import re as _zh_re


def _zh_converter(mapping):
    phrases = {key: value for key, value in mapping.items() if len(key) > 1}
    chars = {ord(key): value for key, value in mapping.items() if len(key) == 1}
    ordered = sorted(phrases, key=lambda key: (-len(key), key))
    pattern = _zh_re.compile(u'|'.join(map(_zh_re.escape, ordered))) if ordered else None

    def convert(value):
        is_bytes = isinstance(value, bytes)
        if not (is_bytes or isinstance(value, type(u''))):
            return value
        try:
            text = value.decode('utf-8') if is_bytes else value
            if not text or text.isdigit() or not any(ord(c) > 127 for c in text):
                return value
            if pattern:
                text = pattern.sub(lambda match: phrases[match.group(0)], text)
            text = text.translate(chars)
            return text.encode('utf-8') if is_bytes else text
        except UnicodeError:
            return value
    return convert


def _zh_display(cls, convert):
    old = cls.text

    def write(self, value):
        return old.fset(self, convert(value))

    cls.text = old.setter(write)
    init = cls.__init__

    def load(self, *args, **kwargs):
        init(self, *args, **kwargs)
        try:
            original = old.fget(self)
            localized = convert(original)
            if localized != original:
                old.fset(self, localized)
        except (TypeError, AttributeError, RuntimeError):
            pass
    cls.__init__ = load


def _zh_install(base):
    from hexm.client.gui.controller.login.gonggao import Gonggao
    from hexm.client.gui.general.text import GText
    from hexm.client.gui.general.button import GButton
    from hexm.client.gui.general.richtext2 import RichText

    # TW gonggao.py:129/134 would fetch an online notice. Local play has none.
    def local_notice(self, event, url):
        G.global_timerm.add_timer(0.2, lambda: self.close())
    Gonggao.get_content = local_notice

    with open(os.path.join(base, 'dev_scripts', 'simplified.json'), 'rb') as stream:
        convert = _zh_converter(_zh_json.loads(stream.read().decode('utf-8')))
    # TW general/text.py:100, general/button.py:525 and richtext2.py:568.
    # cocos.py:284/334 also instantiate labels from a layout without a GText.
    from hexm.client.gui import cocos
    import ccui

    def translate_layout(root):
        nodes = [root]
        while nodes:
            node = nodes.pop()
            try:
                if isinstance(node, ccui.Text):
                    before = node.getString()
                    after = convert(before)
                    if after != before:
                        node.setString(after)
                elif isinstance(node, ccui.Button):
                    before = node.getTitleText()
                    after = convert(before)
                    if after != before:
                        node.setTitleText(after)
                elif node is not None:
                    nodes.extend(node.getChildren())
            except (AttributeError, TypeError, RuntimeError):
                continue

    widget, anim = cocos.load_widget, cocos.load_anim_31

    def load_widget(res):
        node = widget(res)
        translate_layout(node)
        return node

    def load_anim_31(res):
        pair = anim(res)
        if pair:
            translate_layout(pair[0])
        return pair
    cocos.load_widget = load_widget
    cocos.load_anim_31 = load_anim_31
    _zh_display(GText, convert)
    _zh_display(GButton, convert)
    append = RichText._append_text

    def append_text(self, text):
        return append(self, convert(text))
    RichText._append_text = append_text
    _dev_lg_log(base, 'simplified display ready')


if '_dev_lg_find_base' in globals():
    try:
        _zh_install(_dev_lg_find_base())
    except Exception:
        import traceback
        _dev_lg_log(_dev_lg_find_base(), traceback.format_exc())

"""Create a separate Simplified Chinese overlay for the TW development client."""
import argparse
import json
from pathlib import Path


def dictionary(directory):
    result = {}
    for name in ('TWVariantsRev', 'TWVariantsRevPhrases', 'TSCharacters', 'TSPhrases'):
        for row in (directory / (name + '.txt')).read_text().splitlines():
            if not row or row.startswith('#'):
                continue
            key, options = row.split('\t')
            result[key] = options.split()[0]
    result.update({'伺服器': '服务器', '網路': '网络', '登入': '登录', '帳號': '账号',
                   '設定': '设置', '連線': '连接', '連接埠': '端口', '訊息': '消息',
                   '滑鼠': '鼠标', '介面': '界面', '載入': '加载', '點選': '点击',
                   '選單': '菜单', '視窗': '窗口', '儲值': '充值', '預設': '默认',
                   '點擊': '点击', '螢幕': '屏幕', '圖示': '图标', '綁定': '绑定'})
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('login', type=Path)
    parser.add_argument('tables', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    original = args.login.read_bytes()
    if b'_zh_install' in original or b'ChannelLoginSASDK._login = _dev_login' not in original:
        parser.error('Expected an unmodified local development login script')
    mapping = dictionary(args.tables)
    (args.out / 'simplified.json').write_text(json.dumps(mapping, ensure_ascii=False))
    with (args.out / 'login_sdk_sa.py').open('xb') as stream:
        stream.write(original + b'\n' + Path(__file__).with_name('display.py').read_bytes())
    print(len(mapping), 'display mappings')

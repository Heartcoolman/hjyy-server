"""Loopback-only asyncio HTTP/1.1 server for the Web GM panel."""
import asyncio
from functools import partial
import json
from pathlib import Path
import socket
import traceback
from urllib.parse import parse_qs, urlsplit

from .security import CSRF_HEADER, GmAuth


WEB_DIR = Path(__file__).resolve().parent / 'web'
MAX_HEADER_BYTES = 16 * 1024
MAX_BODY_BYTES = 256 * 1024
REQUEST_TIMEOUT = 15.0
CLOSE_TIMEOUT = 2.0
READ_METHODS = ('GET', 'HEAD')
API_METHODS = {
    '/api/login': ('POST',),
    '/api/action': ('POST',),
    '/api/command': ('POST',),
    '/api/festivals': (*READ_METHODS, 'POST'),
}

STATIC_FILES = {
    '/app.js': ('app.js', 'application/javascript; charset=utf-8'),
    '/style.css': ('style.css', 'text/css; charset=utf-8'),
}
FAVICON_SVG = (
    b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 40 40'>"
    b"<rect width='40' height='40' rx='10' fill='#15675f'/>"
    b"<path d='m5 29 11-18 6 11 5-7 8 14-8-8-5 5-5-8z' fill='#f3fbf5'/>"
    b"<circle cx='29' cy='10' r='3' fill='#f4cf8d'/></svg>"
)
HTML_CSP = (
    "default-src 'self'; style-src 'self'; script-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
    "form-action 'none'; object-src 'none'; frame-ancestors 'none'"
)
STATUS_TEXT = {
    200: 'OK',
    302: 'Found',
    400: 'Bad Request',
    401: 'Unauthorized',
    403: 'Forbidden',
    404: 'Not Found',
    405: 'Method Not Allowed',
    409: 'Conflict',
    413: 'Payload Too Large',
    500: 'Internal Server Error',
}


def _json_bytes(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf8')


def _q(params: dict[str, list[str]], key: str, default: str = '') -> str:
    vals = params.get(key)
    return vals[0] if vals else default


def _q_int(params: dict[str, list[str]], key: str, default: int) -> int:
    raw = _q(params, key)
    if not raw:
        return default
    return int(raw)


def _q_opt_int(params: dict[str, list[str]], key: str) -> int | None:
    raw = _q(params, key)
    return int(raw) if raw else None


class GmServer:
    def __init__(self, service, *, port: int = 19080, auth: GmAuth | None = None):
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError('GM 端口必须为 0..65535')
        self.service = service
        self.requested_port = port
        self.auth = auth if auth is not None else GmAuth()
        self.port = port
        self._server: asyncio.AbstractServer | None = None
        self._tasks: set[asyncio.Task] = set()

    @property
    def base_url(self) -> str:
        return f'http://127.0.0.1:{self.port}/'

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.port}/?token={self.auth.launch_token}'

    async def start(self) -> 'GmServer':
        self._server = await asyncio.start_server(
            self._accept, '127.0.0.1', self.requested_port, family=socket.AF_INET)
        self.port = self._server.sockets[0].getsockname()[1]
        self.auth.port = self.port
        self.service.set_gm_endpoint('127.0.0.1', self.port)
        return self

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            tasks = list(self._tasks)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            try:
                async with asyncio.timeout(CLOSE_TIMEOUT):
                    await self._server.wait_closed()
            except TimeoutError:
                self._server.abort_clients()
            self._server = None

    async def __aenter__(self) -> 'GmServer':
        return await self.start()

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info('peername')
        if not peer or peer[0] != '127.0.0.1':
            writer.close()
            return
        task = asyncio.create_task(self._handle(reader, writer), name='gm-http')
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send(self, writer: asyncio.StreamWriter, status: int, body: bytes,
                    content_type: str, extra_headers: list[tuple[str, str]] | None = None,
                    *, head_only=False) -> None:
        reason = STATUS_TEXT.get(status, 'Error')
        lines = [
            f'HTTP/1.1 {status} {reason}',
            f'Content-Type: {content_type}',
            f'Content-Length: {len(body)}',
            'Connection: close',
            'X-Content-Type-Options: nosniff',
            'Referrer-Policy: no-referrer',
        ]
        if extra_headers:
            for k, v in extra_headers:
                lines.append(f'{k}: {v}')
        head = ('\r\n'.join(lines) + '\r\n\r\n').encode('latin1')
        writer.write(head if head_only else head + body)
        await writer.drain()

    async def _send_json(self, writer, status: int, payload,
                         extra_headers: list[tuple[str, str]] | None = None, *, head_only=False) -> None:
        headers = [('Cache-Control', 'no-store')]
        if extra_headers:
            headers.extend(extra_headers)
        await self._send(writer, status, _json_bytes(payload),
                         'application/json; charset=utf-8', headers, head_only=head_only)

    async def _read_request(self, reader: asyncio.StreamReader):
        raw = await reader.readuntil(b'\r\n\r\n')
        if len(raw) > MAX_HEADER_BYTES:
            return None, 'headers_too_large'
        text = raw[:-4].decode('latin1')
        lines = text.split('\r\n')
        if not lines:
            return None, 'bad_request'
        parts = lines[0].split(' ')
        if len(parts) != 3 or not parts[2].startswith('HTTP/1.'):
            return None, 'bad_request'
        method, target, _ = parts
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ':' not in line:
                return None, 'bad_request'
            k, v = line.split(':', 1)
            key = k.strip().lower()
            headers[key] = v.strip()
        if method == 'HEAD' or method not in API_METHODS.get(urlsplit(target).path, READ_METHODS):
            return (method, target, headers, b''), None
        if 'transfer-encoding' in headers:
            return None, 'bad_request'
        body = b''
        if 'content-length' in headers:
            try:
                length = int(headers['content-length'])
            except ValueError:
                return None, 'bad_request'
            if length < 0 or length > MAX_BODY_BYTES:
                return None, 'payload_too_large'
            if length:
                body = await reader.readexactly(length)
        return (method, target, headers, body), None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        method = None
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                parsed, err = await self._read_request(reader)
                if err == 'payload_too_large':
                    await self._send_json(writer, 413, {'ok': False, 'error': '请求体过大'})
                    return
                if err or parsed is None:
                    await self._send_json(writer, 400, {'ok': False, 'error': '无效 HTTP 请求'})
                    return
                method, target, headers, body = parsed
                await self._dispatch(writer, method, target, headers, body)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, TimeoutError):
            pass
        except Exception:
            traceback.print_exc()
            try:
                async with asyncio.timeout(REQUEST_TIMEOUT):
                    await self._send_json(writer, 500, {'ok': False, 'error': '服务端内部错误'},
                                          head_only=method == 'HEAD')
            except Exception:
                pass
        finally:
            try:
                writer.close()
                async with asyncio.timeout(CLOSE_TIMEOUT):
                    await writer.wait_closed()
            except (TimeoutError, ConnectionError):
                writer.transport.abort()
            except asyncio.CancelledError:
                writer.transport.abort()
                raise

    async def _dispatch(self, writer, method: str, target: str, headers: dict[str, str], body: bytes) -> None:
        head_only = method == 'HEAD'
        reply = partial(self._send_json, writer, head_only=head_only)
        if not self.auth.check_host(headers):
            await reply(403, {'ok': False, 'error': '仅允许 127.0.0.1 或 localhost 访问'})
            return
        split = urlsplit(target)
        path = split.path
        allowed = API_METHODS.get(path, READ_METHODS)
        if method not in allowed:
            await reply(405, {'ok': False, 'error': '不支持的方法'}, [('Allow', ', '.join(allowed))])
            return
        params = parse_qs(split.query, keep_blank_values=False)

        if path == '/favicon.svg':
            await self._send(writer, 200, FAVICON_SVG,
                             'image/svg+xml', [('Cache-Control', 'no-cache')], head_only=head_only)
            return

        if path in STATIC_FILES:
            filename, ctype = STATIC_FILES[path]
            content = (WEB_DIR / filename).read_bytes()
            await self._send(writer, 200, content,
                             ctype, [('Cache-Control', 'no-store')], head_only=head_only)
            return

        if path == '/':
            tok = _q(params, 'token')
            if tok and not head_only:
                if not self.auth.check_launch_token(tok):
                    await reply(401, {'ok': False, 'error': '访问令牌无效，请使用服务端启动输出的链接打开'})
                    return
                session = self.auth.issue_session()
                await self._send(writer, 302, b'', 'text/plain; charset=utf-8', [
                    ('Location', '/'),
                    ('Set-Cookie', self.auth.session_cookie_header(session)),
                    ('Cache-Control', 'no-store'),
                ])
                return
            html = (WEB_DIR / 'index.html').read_bytes()
            await self._send(writer, 200, html,
                             'text/html; charset=utf-8', [
                                 ('Content-Security-Policy', HTML_CSP),
                                 ('Cache-Control', 'no-store'),
                             ], head_only=head_only)
            return

        if not path.startswith('/api/'):
            await reply(404, {'ok': False, 'error': '未找到路径'})
            return

        # API routes require auth. Token login exchange allows browser without URL token.
        if path == '/api/login':
            if not self.auth.check_origin(headers):
                await reply(403, {'ok': False, 'error': '非法来源'})
                return
            try:
                doc = json.loads(body.decode('utf8')) if body else {}
            except Exception:
                await reply(400, {'ok': False, 'error': 'JSON 格式错误'})
                return
            tok = doc.get('token') if isinstance(doc, dict) else None
            if not self.auth.check_launch_token(tok):
                await reply(401, {'ok': False, 'error': '令牌无效'})
                return
            session = self.auth.issue_session()
            await reply(200, {'ok': True, 'csrf': session.csrf_token},
                        [('Set-Cookie', self.auth.session_cookie_header(session))])
            return

        mutating = method == 'POST'
        ok, session = self.auth.authenticate(headers, mutating=mutating)
        if not ok:
            if mutating and not self.auth.check_origin(headers):
                await reply(403, {'ok': False, 'error': '非法 Origin'})
                return
            status = 403 if mutating and session is not None else 401
            msg = '缺少或无效 CSRF 校验' if status == 403 else '未登录，请通过启动链接 ?token=... 或输入令牌访问'
            await reply(status, {'ok': False, 'error': msg})
            return

        # Dispatch from the same decision that selected Origin and CSRF checks.
        if mutating:
            return await self._dispatch_post(writer, path, body)
        if path == '/api/session':
            await reply(200, {
                'ok': True,
                'csrf': session.csrf_token if session else None,
                'csrf_header': CSRF_HEADER,
                'live': self.service.live,
                'mode': self.service.mode,
            })
            return

        await self._handle_get(reply, path, params)

    async def _dispatch_post(self, writer, path: str, body: bytes) -> None:
        try:
            payload = json.loads(body.decode('utf8')) if body else {}
        except Exception:
            await self._send_json(writer, 400, {'ok': False, 'error': '请求 JSON 无法解析'})
            return
        if type(payload) is not dict:
            await self._send_json(writer, 400, {'ok': False, 'error': '请求体必须是 JSON 对象'})
            return
        await self._handle_post(writer, path, payload)

    async def _handle_get(self, reply, path: str, params: dict[str, list[str]]) -> None:
        svc = self.service
        try:
            if path == '/api/overview':
                data = await svc.overview()
            elif path == '/api/festivals':
                data = await svc.festivals(matrix=_q(params, 'matrix') == '1',
                                           shop=_q_opt_int(params, 'shop'))
            elif path == '/api/players':
                data = await svc.players()
            elif path == '/api/player/dump':
                guid = _q_int(params, 'guid', 0)
                if svc.live and (error := svc.selection_error(guid or None)):
                    await reply(409, error)
                    return
                data = await svc.player_dump(guid or None)
            elif path == '/api/scene':
                scene_id = _q_opt_int(params, 'scene_id')
                data = await svc.scene_state(scene_id)
            elif path == '/api/scene/npcs':
                scene_id = _q_int(params, 'scene_id', svc.default_scene_id())
                data = await svc.scene_npcs(
                    scene_id, _q(params, 'q'),
                    offset=_q_int(params, 'offset', 0),
                    limit=_q_int(params, 'limit', 40),
                    only_spawnable=_q(params, 'spawnable') in ('1', 'true'),
                )
            elif path == '/api/scene/monsters':
                scene_id = _q_int(params, 'scene_id', svc.default_scene_id())
                data = await svc.scene_monsters(
                    scene_id, _q(params, 'q'),
                    offset=_q_int(params, 'offset', 0),
                    limit=_q_int(params, 'limit', 40),
                )
            elif path == '/api/db':
                data = await svc.db_overview(_q(params, 'db') or None)
            elif path == '/api/db/avatar':
                pid_hex = _q(params, 'id')
                data = await svc.db_avatar_detail(pid_hex, _q(params, 'db') or None)
                if data is None:
                    await reply(404, {'ok': False, 'error': '未找到角色存档'})
                    return
            elif path == '/api/catalog/categories':
                data = await svc.catalog_categories()
            elif path == '/api/catalog/search':
                data = await svc.catalog_search(
                    _q(params, 'category', 'stuff_items'),
                    _q(params, 'q'),
                    offset=_q_int(params, 'offset', 0),
                    limit=_q_int(params, 'limit', 30),
                )
            elif path == '/api/catalog/detail':
                data = await svc.catalog_detail(_q(params, 'category'), _q(params, 'key'))
            elif path == '/api/audit':
                data = {'items': svc.audit.recent(_q_int(params, 'limit', 100)),
                        'path': str(svc.audit.path) if svc.audit.path else None}
            else:
                await reply(404, {'ok': False, 'error': '未知接口'})
                return
            await reply(200, {'ok': True, 'data': data})
        except PermissionError as exc:
            await reply(403, {'ok': False, 'error': str(exc)})
        except RuntimeError as exc:
            await reply(409, {'ok': False, 'error': str(exc)})
        except KeyError as exc:
            await reply(404, {'ok': False, 'error': f'未找到记录: {exc}'})
        except FileNotFoundError as exc:
            await reply(404, {'ok': False, 'error': str(exc)})
        except ValueError as exc:
            await reply(400, {'ok': False, 'error': str(exc)})

    async def _handle_post(self, writer, path: str, payload: dict) -> None:
        svc = self.service
        try:
            if path == '/api/festivals':
                res = await svc.festival_action(payload)
                await self._send_json(writer, 200 if res.get('ok') else 400, res)
                return
            if path == '/api/action':
                res = await svc.run_action(payload)
                status = 200 if res.get('ok') else 400
                await self._send_json(writer, status, res)
                return
            if path == '/api/command':
                line = payload.get('line', '')
                res = await svc.run_command(line, guid=payload.get('guid'),
                                            char_id_hex=payload.get('char_id_hex'))
                status = 200 if res.get('ok') else 400
                await self._send_json(writer, status, res)
                return
            await self._send_json(writer, 404, {'ok': False, 'error': '未知写入接口'})
        except RuntimeError as exc:
            await self._send_json(writer, 409, {'ok': False, 'error': str(exc)})
        except ValueError as exc:
            await self._send_json(writer, 400, {'ok': False, 'error': str(exc)})

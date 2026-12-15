#!/usr/bin/env python3
"""Loopback OpenAI-compatible xAI proxy with dual-store OAuth sync & proactive refresh.

Reads and bidirectionally syncs xAI OAuth tokens between OpenCode's auth store
(~/.local/share/opencode/auth.json) and Grok CLI's auth store (~/.grok/auth.json),
and proactively refreshes before expiry so DSH / OpenCode / Grok CLI never step on
each other's rotating refresh tokens or require a manual session handshake.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CLIENT_ID = 'b1a00492-073a-47ea-816f-4c329264a828'
ISSUER = 'https://auth.x.ai'
GROK_AUTH_KEY = f'{ISSUER}::{CLIENT_ID}'
TOKEN_URL = 'https://auth.x.ai/oauth2/token'
API_URL = 'https://api.x.ai/v1'
MAX_BODY = 24 * 1024 * 1024
EXPIRY_BUFFER_MS = 120_000
PROACTIVE_LEAD_MS = 25 * 60 * 1000
KEEPALIVE_INTERVAL_SEC = 15 * 60

class LoginRequired(RuntimeError):
    pass

class AccessLimited(RuntimeError):
    pass


def _parse_iso_ms(value) -> int:
    if not isinstance(value, str) or not value.strip():
        return 0
    try:
        dt = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return 0


def _format_iso_utc(ms: int) -> str:
    return datetime.fromtimestamp(max(0, ms) / 1000.0, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.xai-auth-', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            json.dump(data, output, indent=2)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


class OAuthStore:
    def __init__(self, filename=None, token_url=TOKEN_URL, opener=urllib.request.urlopen, grok_filename=None):
        if filename is None:
            self.filename = Path.home() / '.local/share/opencode/auth.json'
            self.grok_filename = Path(grok_filename) if grok_filename is not None else (Path.home() / '.grok/auth.json')
        else:
            self.filename = Path(filename)
            self.grok_filename = Path(grok_filename) if grok_filename is not None else None
        self.token_url, self.opener = token_url, opener

    def _read_opencode_raw(self):
        try:
            value = json.loads(self.filename.read_text(encoding='utf-8'))
            if isinstance(value, dict):
                return value
        except (OSError, ValueError):
            pass
        return None

    def _read_grok_raw(self):
        if self.grok_filename is None:
            return None
        try:
            value = json.loads(self.grok_filename.read_text(encoding='utf-8'))
            if isinstance(value, dict):
                return value
        except (OSError, ValueError):
            pass
        return None

    def _read_candidates(self):
        """Return list of (source, access, refresh, expires_ms) sorted newest-expiry first."""
        out = []
        oc = self._read_opencode_raw()
        if isinstance(oc, dict) and isinstance(oc.get('xai'), dict):
            item = oc['xai']
            access = item.get('access') or ''
            refresh = item.get('refresh') or ''
            expires = int(item.get('expires') or 0)
            if access or refresh:
                out.append(('opencode', access, refresh, expires))
        gk = self._read_grok_raw()
        if isinstance(gk, dict) and isinstance(gk.get(GROK_AUTH_KEY), dict):
            item = gk[GROK_AUTH_KEY]
            access = item.get('key') or ''
            refresh = item.get('refresh_token') or ''
            expires = _parse_iso_ms(item.get('expires_at'))
            if access or refresh:
                out.append(('grok', access, refresh, expires))
        out.sort(key=lambda row: row[3], reverse=True)
        return out

    def read(self):
        oc = self._read_opencode_raw()
        if isinstance(oc, dict) and isinstance(oc.get('xai'), dict):
            return oc
        raise LoginRequired('xAI 登录态不可用，请在 OpenCode 或 Grok CLI 中重新登录 xAI。') from None

    def status(self):
        candidates = self._read_candidates()
        if not candidates:
            return {'configured': False, 'refreshRequired': True}
        src, access, refresh, expires = candidates[0]
        now_ms = int(time.time() * 1000)
        return {
            'configured': bool(access and refresh),
            'refreshRequired': expires <= now_ms + EXPIRY_BUFFER_MS,
            'source': src,
            'expiresInSec': max(0, int((expires - now_ms) / 1000)),
        }

    def _sync_stores(self, access: str, refresh: str, expires_ms: int) -> None:
        # 1. Update OpenCode auth.json (preserving all other providers)
        oc = self._read_opencode_raw()
        if oc is None:
            oc = {}
        xai_entry = oc.get('xai') if isinstance(oc.get('xai'), dict) else {}
        if (xai_entry.get('access') != access or xai_entry.get('refresh') != refresh
                or int(xai_entry.get('expires') or 0) != expires_ms):
            xai_entry.setdefault('type', 'oauth')
            xai_entry.update(access=access, refresh=refresh, expires=expires_ms)
            oc['xai'] = xai_entry
            _atomic_write_json(self.filename, oc)

        # 2. Update Grok CLI auth.json if present & already initialized with GROK_AUTH_KEY
        if self.grok_filename is not None:
            gk = self._read_grok_raw()
            if isinstance(gk, dict) and isinstance(gk.get(GROK_AUTH_KEY), dict):
                g_entry = gk[GROK_AUTH_KEY]
                iso_exp = _format_iso_utc(expires_ms)
                if (g_entry.get('key') != access or g_entry.get('refresh_token') != refresh
                        or g_entry.get('expires_at') != iso_exp):
                    g_entry['key'] = access
                    g_entry['refresh_token'] = refresh
                    g_entry['expires_at'] = iso_exp
                    _atomic_write_json(self.grok_filename, gk)

    def token(self, rejected=None, min_ttl_ms=EXPIRY_BUFFER_MS):
        self.filename.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.filename.with_name('.xai-adapter-refresh.lock')
        with open(lock_path, 'a+', opener=lambda p, f: os.open(p, f, 0o600)) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            candidates = self._read_candidates()
            if not candidates:
                raise LoginRequired('xAI 登录态不可用，请在 OpenCode 或 Grok CLI 中重新登录 xAI。')
            now_ms = int(time.time() * 1000)
            # 1. Reuse any fresh valid access token from either store (and sync the stale peer).
            for src, access, refresh, expires in candidates:
                if access and expires > now_ms + min_ttl_ms and (rejected is None or access != rejected):
                    if refresh:
                        try:
                            self._sync_stores(access, refresh, expires)
                        except OSError:
                            pass
                    return access

            # 2. Try refreshing using each unique refresh_token (newest store first).
            refresh_tokens = []
            for _src, _access, refresh, _expires in candidates:
                if refresh and refresh not in refresh_tokens:
                    refresh_tokens.append(refresh)
            if not refresh_tokens:
                raise LoginRequired('xAI 刷新凭证不可用，请在 OpenCode 或 Grok CLI 中重新登录 xAI。')

            tokens = None
            used_refresh = None
            for rt in refresh_tokens:
                form = urllib.parse.urlencode({
                    'grant_type': 'refresh_token',
                    'refresh_token': rt,
                    'client_id': CLIENT_ID,
                }).encode()
                request = urllib.request.Request(
                    self.token_url,
                    data=form,
                    headers={
                        'Content-Type': 'application/x-www-form-urlencoded',
                        'Accept': 'application/json',
                        'User-Agent': 'opencode/1.0',
                    },
                )
                try:
                    with self.opener(request, timeout=30) as response:
                        parsed = json.load(response)
                    if not isinstance(parsed.get('access_token'), str) or not parsed['access_token']:
                        raise ValueError()
                    expiry = int(parsed.get('expires_in', 3600))
                    if expiry <= 0:
                        raise ValueError()
                    tokens = parsed
                    used_refresh = rt
                    break
                except (OSError, ValueError, TypeError):
                    continue

            if tokens is None:
                raise LoginRequired('xAI 登录态刷新失败，请检查网络或在 OpenCode / Grok CLI 中重新登录。') from None

            # Preserve a newer concurrent login written meanwhile.
            latest_candidates = self._read_candidates()
            if latest_candidates and all(r != used_refresh for _, _, r, _ in latest_candidates):
                for _src, access, _r, expires in latest_candidates:
                    if access and expires > int(time.time() * 1000) + EXPIRY_BUFFER_MS:
                        return access
                raise LoginRequired('xAI 登录态同时发生变更，请重试当前请求。')

            new_access = tokens['access_token']
            new_refresh = tokens.get('refresh_token') or used_refresh
            new_expires = int(time.time() * 1000) + int(tokens.get('expires_in', 3600)) * 1000
            self._sync_stores(new_access, new_refresh, new_expires)
            return new_access


class Backend:
    def __init__(self, store=None, api_url=API_URL, opener=urllib.request.urlopen, timeout=1800):
        self.store, self.api_url, self.opener, self.timeout = store or OAuthStore(), api_url.rstrip('/'), opener, timeout

    def request(self, route, body=None):
        token = self.store.token()
        for attempt in range(2):
            request = urllib.request.Request(
                self.api_url + route,
                data=body,
                headers={
                    'Authorization': 'Bearer ' + token,
                    'Content-Type': 'application/json',
                    'Accept': 'text/event-stream, application/json',
                },
            )
            try:
                return self.opener(request, timeout=self.timeout)
            except urllib.error.HTTPError as error:
                # Inspect only to classify; never expose the vendor response body.
                detail = error.read(16384).decode(errors='ignore').lower()
                error.close()
                if error.code == 401 and attempt == 0:
                    token = self.store.token(rejected=token)
                    continue
                if error.code == 403 and any(word in detail for word in ('subscription', 'quota', 'limit')):
                    raise AccessLimited('xAI 服务端限制了当前订阅访问或额度，请检查 SuperGrok 订阅状态与限额；无需重复登录。') from None
                if error.code in (401, 403):
                    raise LoginRequired('xAI 登录或权限失效，请在 OpenCode / Grok CLI 中重新登录并检查模型权限。') from None
                raise RuntimeError('xAI 服务返回 HTTP ' + str(error.code) + '，未自动重发生成请求。') from None
        raise LoginRequired('xAI 登录态不可用。')


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *args): pass
    def reply(self, status, value):
        data = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def authorized(self):
        return self.headers.get('Authorization') == 'Bearer ' + self.server.local_key
    def do_GET(self):
        if self.path == '/health':
            return self.reply(200, {'status': 'ok', 'backend': 'xai-opencode-oauth', 'login': self.server.backend.store.status()})
        if not self.authorized():
            return self.reply(401, {'error': {'message': '本地适配器凭证无效', 'type': 'authentication_error'}})
        if self.path != '/v1/models':
            return self.reply(404, {'error': {'message': '接口不存在'}})
        self.proxy('/models')
    def do_POST(self):
        if not self.authorized():
            return self.reply(401, {'error': {'message': '本地适配器凭证无效', 'type': 'authentication_error'}})
        if self.path != '/v1/chat/completions':
            return self.reply(404, {'error': {'message': '接口不存在'}})
        try:
            n = int(self.headers.get('Content-Length', '0'))
            if not 0 < n <= MAX_BODY:
                raise ValueError()
            raw = self.rfile.read(n)
            body = json.loads(raw)
            if (not isinstance(body, dict) or not isinstance(body.get('messages'), list)
                    or not body['messages'] or not isinstance(body.get('model'), str)
                    or not body['model'].startswith('grok-')):
                raise ValueError()
        except (ValueError, TypeError):
            return self.reply(400, {'error': {'message': '请求格式或模型无效'}})
        self.proxy('/chat/completions', raw)
    def proxy(self, route, raw=None):
        try:
            upstream = self.server.backend.request(route, raw)
        except AccessLimited as error:
            return self.reply(403, {'error': {'message': str(error), 'type': 'permission_error', 'code': 'subscription_limited'}})
        except LoginRequired as error:
            return self.reply(401, {'error': {'message': str(error), 'type': 'authentication_error', 'code': 'login_required'}})
        except (OSError, RuntimeError):
            return self.reply(502, {'error': {'message': 'xAI 请求未完成，请检查服务与网络；未自动重发生成请求。', 'type': 'upstream_error'}})
        try:
            self.send_response(200)
            self.send_header('Content-Type', upstream.headers.get('Content-Type', 'application/json'))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
            while True:
                data = upstream.read1(65536) if hasattr(upstream, 'read1') else upstream.read(65536)
                if not data:
                    break
                self.wfile.write(data)
                self.wfile.flush()
        except (OSError, TimeoutError):
            self.close_connection = True
        finally:
            upstream.close()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, address, backend=None, local_key='xai-local'):
        super().__init__(address, Handler)
        self.backend = backend or Backend()
        self.local_key = local_key


def _keepalive_loop(store: OAuthStore, stop_event: threading.Event, interval: int = KEEPALIVE_INTERVAL_SEC) -> None:
    if stop_event.wait(2):
        return
    while not stop_event.is_set():
        try:
            st = store.status()
            if st.get('configured'):
                store.token(min_ttl_ms=PROACTIVE_LEAD_MS)
        except Exception:
            pass
        if stop_event.wait(interval):
            break


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8769)
    parser.add_argument('--timeout', type=int, default=1800)
    args = parser.parse_args()
    backend = Backend(timeout=args.timeout)
    server = Server(('127.0.0.1', args.port), backend)
    stop_event = threading.Event()
    keeper = threading.Thread(target=_keepalive_loop, args=(backend.store, stop_event), daemon=True)
    keeper.start()
    print('xAI 本地适配器已启动，监听 127.0.0.1:' + str(args.port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()


if __name__ == '__main__':
    main()

import base64, fcntl, hmac, json, os, secrets, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from tempfile import NamedTemporaryFile
from manager import Manager, MAX_KEY, MAX_EXE, MAX_XML

def main():
    os.umask(0o077)
    lock = open('/state/manager.lock', 'a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    password_path = Path('/state/admin-password')
    if not password_path.exists():
        if password_path.is_symlink(): raise RuntimeError('invalid admin-password path')
        # Optional first-boot credential supplied by the administrator in YAML.
        # An existing credential always wins; never reset it on redeploy.
        initial = os.environ.get('INITIAL_ADMIN_PASSWORD') or secrets.token_urlsafe(24)
        if not 5 <= len(initial) <= 128 or not initial.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in initial):
            raise RuntimeError('INITIAL_ADMIN_PASSWORD must be 5–128 printable ASCII characters without spaces')
        fd = os.open(password_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as out:
            out.write(initial+'\n'); out.flush(); os.fsync(out.fileno())
    if password_path.is_symlink() or not password_path.is_file():
        raise RuntimeError('invalid admin-password path')
    password = password_path.read_text().strip()
    if len(password) < 5: raise RuntimeError('admin-password must contain at least 5 characters')
    expected = ('Basic '+base64.b64encode(('admin:'+password).encode()).decode()).encode()
    auth_lock = threading.Lock()
    csrf = secrets.token_urlsafe(32)
    manager = Manager('/state','/mirror','/vendor')
    threading.Thread(target=manager.scheduler, daemon=True).start()
    page = Path(__file__).with_name('index.html').read_text().replace('__CSRF__', csrf).encode()
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(15)
        def log_message(self, fmt, *args): pass
        def reply(self, status, data, kind='application/json; charset=utf-8'):
            if not isinstance(data, bytes): data = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status); self.send_header('Content-Type', kind); self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('X-Frame-Options','DENY'); self.send_header('Referrer-Policy','no-referrer'); self.end_headers(); self.wfile.write(data)
        def auth(self):
            if hmac.compare_digest(self.headers.get('Authorization','').encode(), expected): return True
            self.send_response(401); self.send_header('WWW-Authenticate','Basic realm="Mirror Manager"'); self.send_header('Content-Length','0'); self.end_headers(); return False
        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/healthz': return self.reply(200, {'ok': True})
            if not self.auth(): return
            if path == '/': self.reply(200,page,'text/html; charset=utf-8')
            elif path == '/api/status': self.reply(200, manager.snapshot())
            elif path == '/api/history': self.reply(200, manager.history())
            else: self.reply(404,{'error':'Not found'})
        def do_POST(self):
            nonlocal expected
            if not self.auth(): return
            if not hmac.compare_digest(self.headers.get('X-CSRF-Token',''), csrf): return self.reply(403,{'error':'Reload the page'})
            try:
                size=int(self.headers.get('Content-Length','0'))
                if self.path == '/api/engine':
                    exe_size = int(self.headers.get('X-Exe-Size','0'))
                    if self.headers.get('Content-Type') != 'application/octet-stream' or not 64 <= exe_size <= MAX_EXE or not 1 <= size-exe_size <= MAX_XML:
                        raise ValueError('Выберите оригинальные EXE и XML допустимого размера')
                    data = self.rfile.read(size)
                    if len(data) != size: raise ValueError('Загрузка прервана')
                    manager.upload_engine(data[:exe_size], data[exe_size:])
                    return self.reply(200, manager.snapshot())
                if self.path == '/api/license':
                    if self.headers.get('Content-Type') != 'application/octet-stream' or not 1 <= size <= MAX_KEY:
                        raise ValueError('Файл ключа должен быть размером до 1 МБ')
                    data = self.rfile.read(size)
                    if len(data) != size: raise ValueError('Загрузка прервана')
                    manager.upload_key(self.headers.get('X-Key-Name'), data)
                    return self.reply(200, manager.snapshot())
                if not 0 <= size <= 4096: raise ValueError('Invalid request length')
                body=json.loads(self.rfile.read(size) or b'{}')
                if self.path == '/api/password':
                    new = body.get('password')
                    if not isinstance(new, str) or not 5 <= len(new) <= 128 or not new.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in new):
                        raise ValueError('Пароль: 5–128 печатных ASCII-символов без пробелов')
                    with auth_lock:
                        if not self.auth(): return
                        temp = None
                        try:
                            with NamedTemporaryFile(mode='w', dir='/state', prefix='.password-', delete=False) as out:
                                temp = Path(out.name)
                                out.write(new+'\n'); out.flush(); os.fsync(out.fileno())
                            os.replace(temp, '/state/admin-password')
                        finally:
                            if temp is not None: temp.unlink(missing_ok=True)
                        expected = ('Basic '+base64.b64encode(('admin:'+new).encode()).decode()).encode()
                    return self.reply(200, {'ok': True})
                if self.path == '/api/update':
                    if not manager.start(body.get('enable_after_success', False)): return self.reply(409,{'error':'Обновление уже выполняется'})
                elif self.path == '/api/rollback': manager.rollback()
                elif self.path == '/api/config': manager.configure(body['enabled'],body['interval'],body.get('timeout',60))
                else: return self.reply(404,{'error':'Not found'})
                self.reply(200, manager.snapshot())
            except (ValueError, KeyError, TypeError) as e: self.reply(400,{'error':str(e)})
            except OSError: self.reply(500,{'error':'Ошибка хранилища; проверьте права и свободное место'})
    from distribution import mirror_handler
    mirror_server = ThreadingHTTPServer(('0.0.0.0',8096),mirror_handler(manager))
    threading.Thread(target=mirror_server.serve_forever, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0',8095),Handler).serve_forever()

if __name__ == '__main__': main()

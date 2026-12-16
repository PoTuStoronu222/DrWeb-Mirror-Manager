import base64, fcntl, hmac, json, secrets, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from manager import Manager

def main():
    lock = open('/state/manager.lock', 'a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    password = Path('/state/admin-password').read_text().strip()
    if len(password) < 20: raise RuntimeError('admin-password must contain at least 20 characters')
    expected = ('Basic '+base64.b64encode(('admin:'+password).encode()).decode()).encode()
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
            if not self.auth(): return
            if self.path == '/': self.reply(200,page,'text/html; charset=utf-8')
            elif self.path == '/api/status': self.reply(200, manager.snapshot())
            else: self.reply(404,{'error':'Not found'})
        def do_POST(self):
            if not self.auth(): return
            if not hmac.compare_digest(self.headers.get('X-CSRF-Token',''), csrf): return self.reply(403,{'error':'Reload the page'})
            try:
                size=int(self.headers.get('Content-Length','0'))
                if not 0 <= size <= 4096: raise ValueError('Invalid request length')
                body=json.loads(self.rfile.read(size) or b'{}')
                if self.path == '/api/update':
                    if not manager.start(): return self.reply(409,{'error':'Обновление уже выполняется'})
                elif self.path == '/api/config': manager.configure(body['enabled'],body['interval'])
                else: return self.reply(404,{'error':'Not found'})
                self.reply(200, manager.snapshot())
            except (ValueError, KeyError, TypeError) as e: self.reply(400,{'error':str(e)})
    ThreadingHTTPServer(('0.0.0.0',8095),Handler).serve_forever()

if __name__ == '__main__': main()

"""Read-only experimental HTTP distribution, never serves state or vendor."""
import os, shutil, stat
from http.server import BaseHTTPRequestHandler
from urllib.parse import unquote, urlsplit

def mirror_handler(manager):
    class MirrorHandler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(30)
        def log_message(self, fmt, *args): pass
        def do_HEAD(self): self.serve(False)
        def do_GET(self): self.serve(True)
        def serve(self, body):
            try:
                path = unquote(urlsplit(self.path).path, errors='strict')
                if not path.startswith('/base/'): return self.send_error(404)
                parts = path[len('/base/'):].split('/')
                if any(not p or p.startswith('.') or '\\' in p or ':' in p or '\x00' in p or p.lower().endswith('.key') for p in parts):
                    return self.send_error(404)
                with manager.lock:
                    root = manager.current()
                    if root is None: return self.send_error(503)
                    file = root.joinpath(*parts)
                    if any(root.joinpath(*parts[:i]).is_symlink() for i in range(1,len(parts)+1)): return self.send_error(404)
                    if not file.resolve(strict=True).is_relative_to(root): return self.send_error(404)
                    if not file.is_file(): return self.send_error(404)
                    handle = file.open('rb')
                with handle:
                    info = os.fstat(handle.fileno())
                    if not stat.S_ISREG(info.st_mode): return self.send_error(404)
                    self.send_response(200)
                    self.send_header('Content-Type','application/octet-stream')
                    self.send_header('Content-Length',str(info.st_size))
                    self.send_header('Last-Modified',self.date_time_string(info.st_mtime))
                    self.send_header('Cache-Control','no-cache')
                    self.send_header('X-Content-Type-Options','nosniff')
                    self.end_headers()
                    if body: shutil.copyfileobj(handle,self.wfile,1024*1024)
            except (FileNotFoundError, UnicodeError, ValueError, RuntimeError, PermissionError): self.send_error(404)
            except (BrokenPipeError, ConnectionResetError, TimeoutError): pass
    return MirrorHandler

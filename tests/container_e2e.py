"""CI only. Exercise the real HTTP API, Wine, mounts and replacement with synthetic inputs."""
import base64, json, os, re, subprocess, time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

BASE='http://127.0.0.1:18095'
MIRROR='http://127.0.0.1:18096'
auth='Basic '+base64.b64encode(('admin:'+os.environ['SMOKE_PASSWORD']).encode()).decode()
csrf=None
def request(path, data=None, headers=None, status=200, base=BASE, authenticated=True):
    h={'Authorization':auth} if authenticated else {}
    if csrf and data is not None: h['X-CSRF-Token']=csrf
    h.update(headers or {})
    req=Request(base+path,data=data,headers=h)
    try:
        with urlopen(req, timeout=15) as r:
            assert r.status==status,(r.status,status,path)
            return r.read()
    except HTTPError as e:
        assert e.code==status,(e.code,status,path)
        return e.read()
def obj(path, data=None):
    return json.loads(request(path,None if data is None else json.dumps(data).encode(),{'Content-Type':'application/json'}))
def connect():
    global csrf
    for _ in range(60):
        try:
            page=request('/').decode()
            csrf=re.search(r"token='([^']+)'",page).group(1)
            return
        except (OSError,ValueError): time.sleep(1)
    raise RuntimeError('container unavailable')
def key(value):
    return json.loads(request('/api/license',value,{'Content-Type':'application/octet-stream','X-Key-Name':'agent.key'}))
def run(expected):
    obj('/api/update',{})
    for _ in range(120):
        s=obj('/api/status')
        if not s['running']:
            assert s['code']==expected,s
            return s
        time.sleep(1)
    raise RuntimeError('updater timeout')
def file(expected):
    assert request('/base/fixture.vdb',base=MIRROR,authenticated=False)==expected
connect()
assert b'Dr.Web Mirror Manager' in request('/?utm_source=chatgpt.com')
s=obj('/api/status')
assert not s['ready'] and not s['published'],s
request('/api/status',status=401,authenticated=False)
request('/base/fixture.vdb',base=MIRROR,authenticated=False,status=503)
exe=Path('fixture.exe').read_bytes()
s=json.loads(request('/api/engine',exe+b'<zones/>',{'Content-Type':'application/octet-stream','X-Exe-Size':str(len(exe))}))
assert s['engine_ready'] and not s['ready'],s
assert key(b'fixture-first')['ready']
s=run(0)
assert s['result']=='ok' and s['files']==1 and s['license_status']=='accepted',s
file(b'fixture-first')
subprocess.run(['docker','exec','smoke','test','-d','/mirror/base'],check=True)
subprocess.run(['docker','exec','smoke','test','!','-L','/mirror/base'],check=True)
key(b'fixture-second'); run(0); file(b'fixture-second')
key(b'fixture-fail'); s=run(9); assert s['result']=='error',s
file(b'fixture-second')
key(b'fixture-block'); s=run(12); assert not s['enabled'] and s['license_status']=='rejected',s
file(b'fixture-second')
key(b'fixture-nochange'); s=run(8); assert s['result']=='ok' and s['license_status']=='unchecked',s
file(b'fixture-second')
s=obj('/api/rollback',{}); assert s['result']=='rollback' and not s['enabled'],s
file(b'fixture-first')
request('/base/%2e%2e/state/admin-password',base=MIRROR,authenticated=False,status=404)
request('/base/agent.key',base=MIRROR,authenticated=False,status=404)
request('/api/license',b'x',{'Content-Type':'application/octet-stream','X-Key-Name':'../agent.key'},status=400)
assert len(obj('/api/history'))>=5
key(b'fixture-final'); run(0); file(b'fixture-final')
obj('/api/config',{'enabled':True,'interval':30,'timeout':60})
before=obj('/api/status')
subprocess.run(['docker','restart','smoke'],check=True,stdout=subprocess.DEVNULL)
connect()
after=obj('/api/status')
assert after['ready'] and after['published'] and after['enabled'] and after['next_run']==before['next_run'],after
file(b'fixture-final')
old_auth=auth
new_password='fixture-new-password-2026'
assert obj('/api/password',{'password':new_password})['ok']
request('/api/status',status=401)
auth='Basic '+base64.b64encode(('admin:'+new_password).encode()).decode()
assert obj('/api/status')['ready']
subprocess.run(['docker','restart','smoke'],check=True,stdout=subprocess.DEVNULL)
connect()
assert obj('/api/status')['ready']
print('E2E OK: empty install, upload EXE/XML/key, Wine updater, publication, failure, blocked key, no changes, rollback, private paths, restart persistence')

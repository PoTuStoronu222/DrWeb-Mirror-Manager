"""Dr.Web mirror manager: isolated generations, one updater at a time."""
import json, os, re, shutil, signal, subprocess, threading, time, uuid
from pathlib import Path
from datetime import datetime, timezone

def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def save(path, data):
    temp = path.with_suffix('.tmp')
    with temp.open('w') as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush(); os.fsync(f.fileno())
    os.replace(temp, path)

class Manager:
    def __init__(self, state, mirror, vendor, runner=None):
        self.state, self.mirror, self.vendor = map(Path, (state, mirror, vendor))
        self.state.mkdir(parents=True, exist_ok=True)
        self.mirror.mkdir(parents=True, exist_ok=True)
        self.generations = self.mirror / 'generations'
        self.generations.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.running = False
        self.runner = runner or self.run_vendor
        self.config = {'enabled': False, 'interval': 60}
        self.config.update(self.read('config.json'))
        self.status = {'result': 'never', 'last_success': None, 'last_attempt': None, 'code': None, 'message': 'Ещё не запускалось', 'duration': None}
        self.status.update(self.read('status.json'))
        if self.status['result'] == 'running':
            self.status.update(result='error', message='Предыдущий запуск прерван; проверьте опубликованное зеркало.')
            save(self.state/'status.json', self.status)
        self.next_run = time.time() + self.config['interval']*60

    def read(self, name):
        p = self.state/name
        return json.loads(p.read_text()) if p.exists() else {}

    def key_files(self):
        return [p for p in self.vendor.iterdir()
                if re.fullmatch(r'(?:drweb32|agent|SL[0-9]+)\.key', p.name, re.I)
                and p.is_file() and not p.is_symlink()] if self.vendor.is_dir() else []

    def ready(self):
        try:
            return len(self.key_files()) == 1 and all(
                (self.vendor / n).is_file() and not (self.vendor / n).is_symlink()
                for n in ('drwupsrv.exe', 'drwzones.xml'))
        except OSError:
            return False

    def current(self):
        p = self.mirror/'current'
        if not p.is_symlink():
            if p.exists(): raise RuntimeError('current must be a managed symlink')
            return None
        target = p.resolve(strict=True)
        if target.parent != self.generations.resolve() or not target.is_dir() or target.name.startswith('.'): raise RuntimeError('invalid current target')
        return target

    def snapshot(self):
        with self.lock:
            return {**self.status, **self.config, 'running': self.running, 'ready': self.ready(), 'next_run': datetime.fromtimestamp(self.next_run, timezone.utc).isoformat(timespec='seconds') if self.config['enabled'] else None, 'published': (self.mirror/'current').is_symlink()}

    def configure(self, enabled, interval):
        if type(enabled) is not bool or type(interval) is not int or not 15 <= interval <= 1440: raise ValueError('Интервал: 15–1440 минут')
        with self.lock:
            self.config = {'enabled': enabled, 'interval': interval}
            save(self.state/'config.json', self.config)
            self.next_run = time.time() + interval*60

    def start(self):
        with self.lock:
            if self.running: return False
            if not self.ready(): raise ValueError('Нужны drwupsrv.exe, drwzones.xml и ровно один действующий ключ в vendor')
            self.status.update(result='running', message='Выполняется обновление', last_attempt=now(), code=None, duration=None)
            save(self.state/'status.json', self.status)
            self.running = True
            threading.Thread(target=self.update, daemon=True).start()
            return True

    def scheduler(self):
        while True:
            time.sleep(2)
            with self.lock:
                if self.config['enabled'] and not self.running and time.time() >= self.next_run:
                    self.next_run = time.time() + self.config['interval']*60
                    try: self.start()
                    except ValueError: pass

    def command(self, stage, run_dir):
        def win(p): return 'Z:' + str(p.absolute()).replace('/', '\\')
        return ['xvfb-run','-a','wine',win(self.vendor/'drwupsrv.exe'),'-c','download','-s','90', '--zones='+win(self.vendor/'drwzones.xml'),'-r',win(stage),'--key-dir='+win(self.vendor),'--data-dir='+win(run_dir/'data'),'-l','--log-dir='+win(run_dir/'logs'),'--verbosity','info']

    def run_vendor(self, stage, run_dir):
        env = dict(os.environ, WINEPREFIX=str(self.state/'wine'), WINEDEBUG='-all', HOME=str(self.state/'home'), WINEARCH='win64')
        (self.state/'home').mkdir(exist_ok=True)
        (run_dir/'data').mkdir(); (run_dir/'logs').mkdir()
        with (run_dir/'console.log').open('wb') as f:
            process = subprocess.Popen(self.command(stage, run_dir), env=env, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                return process.wait(timeout=3600)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL); process.wait()
                return -100
            finally:
                try: subprocess.run(['wineserver','-k'], env=env, timeout=15, stdout=f, stderr=f)
                except (OSError, subprocess.TimeoutExpired): pass

    def validate(self, stage):
        count = 0
        for root, dirs, files in os.walk(stage, followlinks=False):
            for name in dirs + files:
                p = Path(root)/name
                if p.is_symlink() or not (p.is_dir() or p.is_file()): raise RuntimeError('unsupported file in mirror')
                if p.is_file():
                    if p.suffix.lower() == '.key': raise RuntimeError('key file in mirror')
                    if p.stat().st_size: count += 1
        if not count: raise RuntimeError('empty mirror')
        return count

    def update(self):
        start = time.monotonic()
        ident = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:8]
        stage = self.generations/('.'+ident)
        final = self.generations/ident
        run_dir = self.state/'runs'/ident
        code = None; result = 'error'; message = 'Ошибка выполнения; см. закрытый журнал на сервере.'; success = None
        try:
            run_dir.mkdir(parents=True); stage.mkdir()
            old = self.current()
            if old:
                subprocess.run(['cp','-a','--reflink=auto',str(old)+'/.',str(stage)], check=True)
            code = self.runner(stage, run_dir)
            if code == 0:
                count = self.validate(stage)
                stage.rename(final)
                link = self.mirror/('.current-'+ident)
                link.symlink_to(Path('generations')/ident)
                os.replace(link, self.mirror/'current')
                result, message, success = 'ok', f'Загрузчик завершился без ошибок. Файлов: {count}.', now()
                try:
                    for p in self.generations.iterdir():
                        if p not in (final, old) and re.fullmatch(r'\d{8}T\d{6}-[0-9a-f]{8}', p.name) and p.is_dir() and not p.is_symlink():
                            shutil.rmtree(p)
                except OSError as exc:
                    try: (run_dir/'retention-warning.log').write_text(repr(exc))
                    except OSError: pass
            elif code in (12, 13):
                reason = 'лицензия заблокирована' if code == 12 else 'лицензия не указана'
                message = f'Dr.Web: {reason} ({code}). Расписание выключено.'
                with self.lock:
                    self.config['enabled'] = False; save(self.state/'config.json', self.config)
            elif code == -100: message = 'Превышено время выполнения (60 мин).'
            else:
                reasons = {4: 'Неверные параметры', 6: 'Требуется повторный запуск',
                           7: 'Обновление уже выполняется', 8: 'Компоненты уже обновлены',
                           9: 'Ошибка соединения с сервером', 10: 'Нет данных о ревизии',
                           11: 'Пустой список зон', 16: 'Нет информации о лицензии'}
                message = f'Dr.Web: {reasons.get(code, "Неизвестный результат")} ({code}). Рабочее зеркало не изменено.'
        except Exception as exc:
            if run_dir.is_dir():
                try: (run_dir/'manager-error.log').write_text(repr(exc))
                except OSError: pass
        finally:
            if stage.exists(): shutil.rmtree(stage, ignore_errors=True)
            try:
                runs = sorted((p for p in (self.state/'runs').iterdir() if re.fullmatch(r'\d{8}T\d{6}-[0-9a-f]{8}',p.name) and p.is_dir() and not p.is_symlink()), reverse=True)
                for p in runs[10:]: shutil.rmtree(p)
            except OSError: pass
            with self.lock:
                self.status.update(result=result, message=message, code=code, duration=round(time.monotonic()-start))
                if success: self.status['last_success'] = success
                self.running = False
                self.next_run = time.time() + self.config['interval']*60
                save(self.state/'status.json', self.status)

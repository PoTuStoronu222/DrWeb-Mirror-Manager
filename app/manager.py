"""Dr.Web mirror manager: isolated generations, one updater at a time."""
import json, os, re, shutil, signal, subprocess, threading, time, uuid

KEY_NAME = re.compile(r'(?:drweb32|agent|SL[0-9]{1,30})\.key', re.I)
GEN_NAME = re.compile(r'\d{8}T\d{6}-[0-9a-f]{8}')
MAX_KEY = 1024 * 1024
MAX_EXE = 32 * 1024 * 1024
MAX_XML = 2 * 1024 * 1024
RESERVE = 512 * 1024 * 1024
from pathlib import Path
from datetime import datetime, timezone
from exporter import ExportDestination

def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def save(path, data):
    temp = path.with_suffix('.tmp')
    with temp.open('w') as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush(); os.fsync(f.fileno())
    os.replace(temp, path)

class Manager:
    def __init__(self, state, mirror, vendor, runner=None, export_root=None):
        self.state, self.mirror, self.vendor = map(Path, (state, mirror, vendor))
        self.state.mkdir(parents=True, exist_ok=True)
        self.mirror.mkdir(parents=True, exist_ok=True)
        self.generations = self.mirror / 'generations'
        self.generations.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.running = False
        self.runner = runner or self.run_vendor
        self.exporter = ExportDestination(export_root)
        self.export_state = {'enabled': False, 'result': 'never', 'message': 'Не подключено', 'generation': None, 'last_success': None}
        self.export_state.update(self.read('export.json'))
        if self.export_state['result'] == 'running':
            self.export_state.update(result='error', message='Публикация прервана; повторите копирование')
            save(self.state/'export.json', self.export_state)
        self.licenses = self.state/'license'
        self.licenses.mkdir(mode=0o700, exist_ok=True)
        self.engines = self.state/'engine'
        self.engines.mkdir(mode=0o700, exist_ok=True)
        self.config = {'enabled': False, 'interval': 30, 'timeout': 60}
        self.config.update(self.read('config.json'))
        self.status = {'result': 'never', 'last_success': None, 'last_attempt': None, 'code': None, 'message': 'Ещё не запускалось', 'duration': None}
        self.status.update(self.read('status.json'))
        if self.status['result'] == 'running':
            self.status.update(result='error', message='Предыдущий запуск прерван; проверьте опубликованное зеркало.')
            save(self.state/'status.json', self.status)
        self.next_run = self.config.get('next_run', time.time() + self.config['interval']*60)
        self.stats = self.measure(self.current())
        for path in self.generations.iterdir():
            if path.name.startswith('.') and GEN_NAME.fullmatch(path.name[1:]) and path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
        for path in self.mirror.glob('.current-*'):
            if path.is_symlink() and GEN_NAME.fullmatch(path.name[9:]): path.unlink()

    def schedule_next(self):
        self.next_run = time.time() + self.config['interval']*60
        self.config['next_run'] = self.next_run
        save(self.state/'config.json', self.config)

    def read(self, name):
        p = self.state/name
        return json.loads(p.read_text()) if p.exists() else {}

    def engine_directory(self):
        active = self.engines/'current'
        if active.is_symlink():
            target = active.resolve(strict=True)
            if target.parent != self.engines.resolve() or not re.fullmatch(r'[0-9a-f]{32}', target.name) or not target.is_dir():
                raise RuntimeError('invalid engine directory')
            return target
        if active.exists(): raise RuntimeError('invalid engine pointer')
        return self.vendor

    def engine_ready(self):
        try:
            root = self.engine_directory()
            return all((root/n).is_file() and not (root/n).is_symlink() for n in ('drwupsrv.exe','drwzones.xml'))
        except (OSError, RuntimeError): return False

    def upload_engine(self, exe, xml):
        # Format checks only. The administrator must verify the official Authenticode signature on Windows.
        import struct
        import xml.etree.ElementTree as ET
        if not 64 <= len(exe) <= MAX_EXE or exe[:2] != b'MZ':
            raise ValueError('Нужен оригинальный drwupsrv.exe x64 (до 32 МиБ)')
        off = struct.unpack_from('<I', exe, 60)[0]
        if off + 6 > len(exe) or exe[off:off+4] != b'PE\x00\x00' or exe[off+4:off+6] != b'd\x86':
            raise ValueError('Загрузчик должен быть Windows x64')
        if not 1 <= len(xml) <= MAX_XML:
            raise ValueError('Нужен drwzones.xml до 2 МиБ')
        try: ET.fromstring(xml)
        except ET.ParseError: raise ValueError('Некорректный XML') from None
        with self.lock:
            if self.running: raise ValueError('Дождитесь окончания обновления')
            ident = uuid.uuid4().hex
            target = self.engines/ident
            pointer = self.engines/('.current-'+ident)
            target.mkdir(mode=0o700)
            try:
                for name, data in (('drwupsrv.exe', exe), ('drwzones.xml', xml)):
                    fd = os.open(target/name, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
                    with os.fdopen(fd, 'wb') as out:
                        out.write(data); out.flush(); os.fsync(out.fileno())
                self.config['enabled'] = False
                self.schedule_next()
                self.status['license_status'] = 'unchecked'
                save(self.state/'status.json', self.status)
                pointer.symlink_to(ident)
                os.replace(pointer, self.engines/'current')
            except Exception:
                pointer.unlink(missing_ok=True)
                shutil.rmtree(target, ignore_errors=True)
                raise
            self.status.update(license_status='unchecked', message='Файлы Dr.Web сохранены. Выполните проверочное обновление.')
            save(self.state/'status.json', self.status)
            for path in self.engines.iterdir():
                if path != target and re.fullmatch(r'[0-9a-f]{32}', path.name) and path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path, ignore_errors=True)

    def export_settings(self, enabled):
        if type(enabled) is not bool: raise ValueError('Некорректный выбор хранилища')
        with self.lock:
            if self.running: raise ValueError('Дождитесь окончания операции')
            if enabled:
                self.exporter.check(initialize=True)
            self.export_state['enabled'] = enabled
            save(self.state/'export.json', self.export_state)

    def publish_export(self):
        # Called only by the active worker, while other mutations are blocked.
        try:
            source = self.current()
            if source is None: raise ValueError('Сначала скачайте базы')
            self.validate(source)
            self.export_state.update(result='running', message='Копирование баз во внешнюю папку')
            save(self.state/'export.json', self.export_state)
            self.exporter.publish(source, self.measure(source)['bytes'])
            self.export_state.update(result='ok', message='Внешняя копия опубликована', generation=source.name, last_success=now())
        except (OSError, ValueError, RuntimeError) as exc:
            self.export_state.update(result='error', message=str(exc) if isinstance(exc, ValueError) else 'Не удалось опубликовать копию; проверьте права и место')
        finally:
            save(self.state/'export.json', self.export_state)

    def start_export(self):
        with self.lock:
            if self.running: raise ValueError('Дождитесь окончания операции')
            if not self.export_state['enabled']: raise ValueError('Сначала выберите внешнюю папку')
            if not self.current(): raise ValueError('Сначала скачайте базы')
            self.running = True
            def worker():
                try: self.publish_export()
                finally:
                    with self.lock: self.running = False
            threading.Thread(target=worker, daemon=True).start()

    def previous(self):
        current = self.current()
        name = self.read('previous.json').get('name')
        if not current or not isinstance(name, str) or not GEN_NAME.fullmatch(name): return None
        candidate = self.generations/name
        return candidate if candidate != current and candidate.is_dir() and not candidate.is_symlink() else None

    def rollback(self):
        with self.lock:
            if self.running: raise ValueError('Дождитесь окончания обновления')
            previous = self.previous()
            if previous is None: raise ValueError('Нет предыдущего поколения')
            self.validate(previous)
            stats = self.measure(previous)
            self.config['enabled'] = False
            self.schedule_next()
            link = self.mirror/('.current-'+previous.name)
            link.unlink(missing_ok=True)
            link.symlink_to(Path('generations')/previous.name)
            save(self.state/'previous.json', {'name': self.current().name})
            os.replace(link, self.mirror/'current')
            self.stats = stats
            self.status.update(result='rollback', message='Восстановлено другое сохранённое поколение. Расписание выключено.', code=None, last_success=None)
            save(self.state/'status.json', self.status)
            if self.export_state['enabled']:
                self.start_export()

    def key_directory(self):
        active = self.licenses/'current'
        if active.is_symlink():
            target = active.resolve(strict=True)
            if target.parent != self.licenses.resolve() or not re.fullmatch(r'[0-9a-f]{32}', target.name) or not target.is_dir():
                raise RuntimeError('invalid license directory')
            return target
        if active.exists(): raise RuntimeError('invalid license pointer')
        return self.vendor

    def key_files(self):
        directory = self.key_directory()
        return [p for p in directory.iterdir()
                if KEY_NAME.fullmatch(p.name) and p.is_file() and not p.is_symlink()] if directory.is_dir() else []

    def upload_key(self, name, data):
        if not isinstance(name, str) or not KEY_NAME.fullmatch(name) or not 1 <= len(data) <= MAX_KEY:
            raise ValueError('Нужен файл drweb32.key, agent.key или SL<номер>.key до 1 МБ')
        with self.lock:
            if self.running: raise ValueError('Дождитесь окончания обновления')
            ident = uuid.uuid4().hex
            target = self.licenses/ident
            pointer = self.licenses/('.current-'+ident)
            target.mkdir(mode=0o700)
            try:
                fd = os.open(target/name, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
                with os.fdopen(fd, 'wb') as out:
                    out.write(data); out.flush(); os.fsync(out.fileno())
                self.config['enabled'] = False
                self.schedule_next()
                self.status['license_status'] = 'unchecked'
                save(self.state/'status.json', self.status)
                pointer.symlink_to(ident)
                os.replace(pointer, self.licenses/'current')
            except Exception:
                pointer.unlink(missing_ok=True)
                shutil.rmtree(target, ignore_errors=True)
                raise
            self.status['license_status'] = 'unchecked'
            self.status['message'] = 'Новый ключ сохранён. Запустите обновление для проверки.'
            self.config['enabled'] = False
            self.schedule_next()
            save(self.state/'status.json', self.status)
            for path in self.licenses.iterdir():
                if path != target and re.fullmatch(r'[0-9a-f]{32}', path.name) and path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path, ignore_errors=True)

    @staticmethod
    def measure(root):
        if root is None: return {'files': 0, 'bytes': 0}
        count = size = 0
        for directory, _, names in os.walk(root, followlinks=False):
            for name in names:
                path = Path(directory)/name
                if path.is_file() and not path.is_symlink():
                    count += 1; size += path.stat().st_size
        return {'files': count, 'bytes': size}

    def history(self):
        records = []
        root = self.state/'runs'
        if root.is_dir():
            for path in sorted(root.iterdir(), reverse=True):
                if not GEN_NAME.fullmatch(path.name) or path.is_symlink(): continue
                try: records.append(json.loads((path/'summary.json').read_text()))
                except (OSError, ValueError): continue
                if len(records) >= 10: break
        return records

    def ready(self):
        try:
            return len(self.key_files()) == 1 and self.engine_ready()
        except (OSError, RuntimeError):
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
            try: key_present = len(self.key_files()) == 1
            except (OSError, RuntimeError): key_present = False
            return {**self.status, **self.config, **self.stats, 'free_bytes': shutil.disk_usage(self.mirror).free,
                    'export': {**self.export_state, 'available': self.exporter.available(), 'current': bool(self.current() and self.export_state['generation']==self.current().name)},
                    'engine_ready': self.engine_ready(), 'rollback_available': self.previous() is not None, 'license_present': key_present, 'license_status': self.status.get('license_status', 'unchecked') if key_present else 'missing',
                    'running': self.running, 'ready': self.ready(), 'next_run': datetime.fromtimestamp(self.next_run, timezone.utc).isoformat(timespec='seconds') if self.config['enabled'] else None, 'published': (self.mirror/'current').is_symlink()}

    def configure(self, enabled, interval, timeout=60):
        if type(enabled) is not bool or type(interval) is not int or not 15 <= interval <= 1440: raise ValueError('Интервал: 15–1440 минут')
        if type(timeout) is not int or not 5 <= timeout <= 240: raise ValueError('Тайм-аут: 5–240 минут')
        with self.lock:
            if self.running: raise ValueError('Дождитесь окончания обновления')
            self.config = {'enabled': enabled, 'interval': interval, 'timeout': timeout}
            self.schedule_next()

    def start(self):
        with self.lock:
            if self.running: return False
            if not self.ready(): raise ValueError('Загрузите оригинальные файлы Dr.Web и один действующий ключ')
            if shutil.disk_usage(self.mirror).free < self.stats['bytes'] + RESERVE: raise ValueError('Недостаточно места для временного зеркала')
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
                    self.schedule_next()
                    try: self.start()
                    except ValueError as exc:
                        self.status.update(result='error', message=str(exc), last_attempt=now(), code=None)
                        save(self.state/'status.json', self.status)

    def command(self, stage, run_dir):
        def win(p): return 'Z:' + str(p.absolute()).replace('/', '\\')
        return ['xvfb-run','-a','wine',win(self.engine_directory()/'drwupsrv.exe'),'-c','download','-s','90', '--zones='+win(self.engine_directory()/'drwzones.xml'),'-r',win(stage),'--key-dir='+win(self.key_directory()),'--data-dir='+win(run_dir/'data'),'-l','--log-dir='+win(run_dir/'logs'),'--verbosity','info','--rotate','3,10m']

    def run_vendor(self, stage, run_dir):
        env = dict(os.environ, WINEPREFIX=str(self.state/'wine'), WINEDEBUG='-all', HOME=str(self.state/'home'), WINEARCH='win64')
        (self.state/'home').mkdir(exist_ok=True)
        (run_dir/'data').mkdir(); (run_dir/'logs').mkdir()
        with (run_dir/'console.log').open('wb') as f:
            process = subprocess.Popen(self.command(stage, run_dir), env=env, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                return process.wait(timeout=self.config['timeout']*60)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL); process.wait()
                return -100
            finally:
                try:
                    subprocess.run(['wineserver','-k'], env=env, timeout=15, stdout=f, stderr=f)
                    subprocess.run(['wineserver','-w'], env=env, timeout=15, stdout=f, stderr=f)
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
            if code == 6:
                # Official return code requests a restart. Retry at most once.
                retry_dir = run_dir/'retry'
                retry_dir.mkdir()
                code = self.runner(stage, retry_dir)
            if code == 8 and old:
                self.validate(old)
                result, message, success = 'ok', 'Обновления не требуются; зеркало не изменено.', now()
            elif code == 0:
                count = self.validate(stage)
                stats = self.measure(stage)
                stage.rename(final)
                link = self.mirror/('.current-'+ident)
                link.symlink_to(Path('generations')/ident)
                with self.lock:
                    save(self.state/'previous.json', {'name': old.name if old else None})
                    os.replace(link, self.mirror/'current')
                    self.stats = stats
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
            elif code == -100: message = 'Превышен заданный тайм-аут выполнения.'
            else:
                reasons = {4: 'Неверные параметры', 6: 'Требуется повторный запуск',
                           7: 'Обновление уже выполняется', 8: 'Компоненты уже обновлены',
                           9: 'Ошибка соединения с сервером', 10: 'Нет данных о ревизии',
                           11: 'Пустой список зон', 16: 'Нет информации о лицензии'}
                message = f'Dr.Web: {reasons.get(code, "Неизвестный результат")} ({code}). Рабочее зеркало не изменено.'
            if success and self.export_state['enabled']:
                try: self.publish_export()
                except OSError: pass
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
                if success:
                    self.status['last_success'] = success
                    if code == 0: self.status['license_status'] = 'accepted'
                elif code in (12, 13): self.status['license_status'] = 'rejected'
                self.running = False
                self.schedule_next()
                save(self.state/'status.json', self.status)
                if run_dir.is_dir():
                    save(run_dir/'summary.json', {'time': now(), 'result': result, 'code': code, 'message': message, 'duration': self.status['duration']})

"""Dr.Web mirror manager: isolated generations, one updater at a time."""
import json, os, re, shutil, signal, stat, subprocess, threading, time, uuid

KEY_NAME = re.compile(r'(?:drweb32|agent|SL[0-9]{1,30})\.key', re.I)
GEN_NAME = re.compile(r'\d{8}T\d{6}-[0-9a-f]{8}')
MAX_KEY = 1024 * 1024
MAX_EXE = 32 * 1024 * 1024
MAX_XML = 2 * 1024 * 1024
RESERVE = 512 * 1024 * 1024
from pathlib import Path
from datetime import datetime, timezone
from storage import MirrorStorage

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
        self.storage = MirrorStorage(self.mirror, self.state)
        self.generations = self.storage.generations
        self.lock = threading.RLock()
        self.running = False
        self.progress_lock = threading.Lock()
        self.phase = None
        self.started = None
        self.enable_after_success = False
        self.stage = None
        self.progress_sample = None
        self.progress_sample_at = 0
        self.runner = runner or self.run_vendor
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
        if self.current() is None and self.status.get('last_success'):
            self.status.update(result='never', last_success=None, code=None, message='Выбрано пустое хранилище; запустите обновление.')
            self.config['enabled'] = False
            self.schedule_next()
            save(self.state/'status.json', self.status)
        for path in self.generations.iterdir():
            if path.name.startswith('.') and GEN_NAME.fullmatch(path.name[1:]) and path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)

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

    def previous(self):
        return self.storage.previous()

    def rollback(self):
        with self.lock:
            if self.running: raise ValueError('Дождитесь окончания обновления')
            previous = self.previous()
            if previous is None: raise ValueError('Нет предыдущего поколения')
            self.validate(previous)
            stats = self.measure(previous)
            self.config['enabled'] = False
            self.schedule_next()
            self.storage.publish(previous)
            self.stats = stats
            self.status.update(result='rollback', message='Восстановлено другое сохранённое поколение. Расписание выключено.', code=None, last_success=None)
            save(self.state/'status.json', self.status)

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
        return self.storage.current()

    def set_phase(self, phase):
        with self.lock:
            self.phase = phase

    def live_progress(self):
        # Sample only while running, at most once per five seconds, outside the manager lock.
        with self.lock:
            stage = self.stage if self.running else None
        if stage is not None and self.progress_lock.acquire(blocking=False):
            try:
                with self.lock:
                    due = self.stage == stage and time.monotonic() - self.progress_sample_at >= 5
                if due:
                    try: sample = self.measure(stage)
                    except OSError: sample = None  # The updater may rename files during enumeration.
                    with self.lock:
                        if self.stage == stage and self.running:
                            self.progress_sample = sample
                            self.progress_sample_at = time.monotonic()
            finally: self.progress_lock.release()
        with self.lock:
            if not self.running: return None
            return {'phase': self.phase, 'elapsed': int(time.monotonic()-self.started), 'stage': self.progress_sample}

    def snapshot(self):
        progress = self.live_progress()
        with self.lock:
            try: key_present = len(self.key_files()) == 1
            except (OSError, RuntimeError): key_present = False
            return {**self.status, **self.config, **self.stats, 'free_bytes': shutil.disk_usage(self.mirror).free,
                    'storage_path': os.environ.get('MIRROR_HOST_PATH', '') or '/mirror', 'storage_total_bytes': shutil.disk_usage(self.mirror).total,
                    'engine_ready': self.engine_ready(), 'rollback_available': self.previous() is not None, 'license_present': key_present, 'license_status': self.status.get('license_status', 'unchecked') if key_present else 'missing',
                    'progress': progress if self.running else None, 'running': self.running, 'ready': self.ready(), 'next_run': datetime.fromtimestamp(self.next_run, timezone.utc).isoformat(timespec='seconds') if self.config['enabled'] else None, 'published': self.current() is not None}

    def configure(self, enabled, interval, timeout=60):
        if type(enabled) is not bool or type(interval) is not int or not 15 <= interval <= 1440: raise ValueError('Интервал: 15–1440 минут')
        if type(timeout) is not int or not 5 <= timeout <= 240: raise ValueError('Тайм-аут: 5–240 минут')
        with self.lock:
            if self.running: raise ValueError('Дождитесь окончания обновления')
            self.config = {'enabled': enabled, 'interval': interval, 'timeout': timeout}
            self.schedule_next()

    def start(self, enable_after_success=False):
        if type(enable_after_success) is not bool: raise ValueError('Некорректный режим расписания')
        with self.lock:
            if self.running: return False
            if not self.ready(): raise ValueError('Загрузите оригинальные файлы Dr.Web и один действующий ключ')
            if shutil.disk_usage(self.mirror).free < self.stats['bytes'] + RESERVE: raise ValueError('Недостаточно места для временного зеркала')
            self.status.update(result='running', message='Выполняется обновление', last_attempt=now(), code=None, duration=None)
            save(self.state/'status.json', self.status)
            self.started = time.monotonic()
            self.enable_after_success = enable_after_success
            self.phase = 'prepare'
            self.stage = None
            self.progress_sample = None
            self.progress_sample_at = -5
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

    def clone_base(self, old, stage):
        """Copy bytes and timestamps only, without chmod/chown/ACL/xattr restoration."""
        # GNU cp may still call chmod even with --no-preserve=mode.
        # Directory-relative opens also prevent following unexpected symlinks.
        dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

        def copy_tree(src_fd, dst_fd):
            directory_stat = os.fstat(src_fd)
            with os.scandir(src_fd) as entries:
                for entry in entries:
                    name = entry.name
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        child_src = os.open(name, dir_flags, dir_fd=src_fd)
                        try:
                            os.mkdir(name, dir_fd=dst_fd)
                            child_dst = os.open(name, dir_flags, dir_fd=dst_fd)
                            try:
                                copy_tree(child_src, child_dst)
                            finally:
                                os.close(child_dst)
                        finally:
                            os.close(child_src)
                    elif stat.S_ISREG(info.st_mode) and not name.lower().endswith('.key'):
                        source = os.open(name, file_flags, dir_fd=src_fd)
                        with os.fdopen(source, 'rb') as inp:
                            before = os.fstat(inp.fileno())
                            if not stat.S_ISREG(before.st_mode):
                                raise RuntimeError('unsupported file in mirror')
                            target = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                             0o666, dir_fd=dst_fd)
                            with os.fdopen(target, 'wb') as out:
                                shutil.copyfileobj(inp, out, length=1024*1024)
                                out.flush()
                                after = os.fstat(inp.fileno())
                                if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                                        after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                                    raise RuntimeError('source mirror changed during copying')
                                if os.fstat(out.fileno()).st_size != before.st_size:
                                    raise RuntimeError('incomplete mirror copy')
                                os.utime(out.fileno(), ns=(before.st_atime_ns, before.st_mtime_ns))
                    else:
                        raise RuntimeError('unsupported file or key in mirror')
            os.utime(dst_fd, ns=(directory_stat.st_atime_ns, directory_stat.st_mtime_ns))

        self.validate(old)
        src_fd = os.open(old, dir_flags)
        try:
            dst_fd = os.open(stage, dir_flags)
            try:
                copy_tree(src_fd, dst_fd)
            finally:
                os.close(dst_fd)
        finally:
            os.close(src_fd)
        self.validate(stage)

    def update(self):
        start = time.monotonic()
        ident = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:8]
        stage = self.generations/('.'+ident)
        run_dir = self.state/'runs'/ident
        code = None; result = 'error'; message = 'Ошибка выполнения; см. закрытый журнал на сервере.'; success = None
        try:
            run_dir.mkdir(parents=True); stage.mkdir()
            with self.lock: self.stage = stage
            old = self.current()
            if old:
                self.set_phase('copy')
                self.clone_base(old, stage)
            self.set_phase('download')
            code = self.runner(stage, run_dir)
            if code == 6:
                # Official return code requests a restart. Retry at most once.
                self.set_phase('retry')
                retry_dir = run_dir/'retry'
                retry_dir.mkdir()
                code = self.runner(stage, retry_dir)
            self.set_phase('validate')
            if code == 8 and old:
                self.validate(old)
                result, message, success = 'ok', 'Обновления не требуются; зеркало не изменено.', now()
            elif code == 0:
                count = self.validate(stage)
                stats = self.measure(stage)
                self.set_phase('publish')
                with self.lock:
                    self.storage.publish(stage)
                    self.stats = stats
                result, message, success = 'ok', f'Загрузчик завершился без ошибок. Файлов: {count}.', now()
                try:
                    for p in self.generations.iterdir():
                        if p != self.previous() and re.fullmatch(r'\d{8}T\d{6}-[0-9a-f]{8}', p.name) and p.is_dir() and not p.is_symlink():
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
        except Exception as exc:
            with self.lock:
                phase = self.phase
                self.config['enabled'] = False
            descriptions = {'prepare':'Не удалось подготовить временное зеркало',
                            'copy':'Не удалось скопировать рабочие базы: проверьте ACL и свободное место',
                            'download':'Не удалось запустить загрузчик Dr.Web',
                            'retry':'Не удалось повторно запустить загрузчик Dr.Web',
                            'validate':'Не пройдена проверка файлов зеркала',
                            'publish':'Не удалось опубликовать зеркало: проверьте хранилище'}
            message = descriptions.get(phase, 'Внутренняя ошибка менеджера') + '. Расписание приостановлено; см. закрытый журнал.'
            if run_dir.is_dir():
                try:
                    detail = repr(exc)
                    if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
                        detail += '\n' + str(exc.stderr)[-16384:]
                    (run_dir/'manager-error.log').write_text(detail)
                except OSError: pass
        finally:
            self.set_phase('cleanup')
            with self.lock: self.stage = None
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
                if success and self.enable_after_success and self.status.get('license_status') == 'accepted':
                    self.config['enabled'] = True
                self.enable_after_success = False
                self.running = False
                self.phase = None
                self.started = None
                self.progress_sample = None
                self.schedule_next()
                save(self.state/'status.json', self.status)
                if run_dir.is_dir():
                    save(run_dir/'summary.json', {'time': now(), 'result': result, 'code': code, 'message': message, 'duration': self.status['duration']})

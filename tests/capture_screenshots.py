"""Capture the actual app UI with synthetic API responses. No NAS or license required."""
from pathlib import Path
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
html = (root / "app/index.html").read_text(encoding="utf-8")
out = root / "docs/screenshots"
out.mkdir(parents=True, exist_ok=True)
state = dict(result="ok", message="Загрузчик завершился без ошибок. Файлов: 622.", ready=True,
             license_status="accepted", engine_ready=True, license_present=True, published=True,
             rollback_available=True, running=False, enabled=True, interval=30, timeout=60,
             last_success="2026-12-16T14:29:54+00:00", last_attempt="2026-12-16T14:29:18+00:00",
             next_run="2026-12-16T14:59:54+00:00", code=0, duration=36, files=622,
             bytes=622770258, free_bytes=733*2**30, storage_total_bytes=950*2**30,
             storage_path="/mnt/tank/Updates/DrWeb", progress=None)
history = [dict(time=state["last_success"], result="ok", code=0, duration=36, message=state["message"]),
           dict(time="2026-12-16T13:59:18+00:00", result="error", code=9, duration=18,
                message="Dr.Web: Ошибка соединения с сервером (9). Рабочее зеркало не изменено."),
           dict(time="2026-12-16T13:29:18+00:00", result="ok", code=8, duration=5,
                message="Обновления не требуются; зеркало не изменено.")]
with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1240, "height": 840}, device_scale_factor=1,
                            locale="ru-RU", timezone_id="Europe/Moscow", reduced_motion="reduce")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    def route(r):
        path = r.request.url.split("demo.local",1)[1]
        if path == "/": r.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
        elif path == "/api/status": r.fulfill(json=state)
        elif path == "/api/history": r.fulfill(json=history)
        else: r.fulfill(status=404, body="")
    page.route("http://demo.local/**", route)
    page.goto("http://demo.local/")
    page.wait_for_function("document.querySelector('#connection').classList.contains('online')")
    for tab, name in [("overview","overview"),("storagePanel","storage"),("licensePanel","license"),
                      ("settingsPanel","settings"),("historyPanel","history")]:
        page.locator(f'[data-tab="{tab}"]').click()
        if tab == "historyPanel": page.locator(".history-row").first.wait_for()
        page.locator(f"#{tab}").wait_for(state="visible")
        page.screenshot(path=str(out / f"{name}.png"), full_page=True, animations="disabled")
    page.locator('[data-tab="overview"]').click()
    state.update(result="running", message="Выполняется обновление", running=True, code=None, duration=None,
                 progress=dict(phase="download",elapsed=42,stage=dict(files=326,bytes=284*2**20)))
    page.wait_for_function("!document.querySelector('#live').hidden")
    page.screenshot(path=str(out / "progress.png"),full_page=True,animations="disabled")
    for width in (390, 1240):
        page.set_viewport_size({"width":width,"height":840})
        for tab in ("overview","storagePanel","licensePanel","settingsPanel","historyPanel"):
            page.locator(f'[data-tab="{tab}"]').click()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (tab,width)
    assert not errors, errors
    browser.close()

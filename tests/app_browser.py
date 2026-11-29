"""Browser check of UX phase 4: python -m tests.app_browser.

Swiping a row on a touch screen rates it (and the toast undoes it), a
vertical drag only scrolls, the service worker registers and serves the
offline page, and the CV import fills "My expectations" without saving.
Same setup as `tests.design_system_browser`: an isolated SQLite database, a
loopback server, no external request, a fake model for the CV. Screenshots
land in .pytest-tmp/app.
"""

import asyncio
import json
import os
import uuid
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright, expect

from tests import instance

# The same registry as the tests and production: private sources, Pro buttons.
instance.install()

from src.database import Database
from src.desk.api import add_routes
from src.desk.session_api import add_routes as add_session_routes
from tests.design_system_browser import PROFILE, seed
from tests.scoring_fixtures import make_finance
try:
    from pro_tests.test_cv_import import CV_TEXT, FakeLLM, _pdf
except ImportError:  # the bare core: the CV import is Pro, nothing to check
    CV_TEXT = FakeLLM = _pdf = None  # type: ignore[assignment,misc]
from tests.user_fixtures import app_as


async def touch_drag(page, start, end, steps=12):
    """A real touch gesture through CDP: Playwright's touchscreen only taps."""
    cdp = await page.context.new_cdp_session(page)
    (x0, y0), (x1, y1) = start, end
    await cdp.send("Input.dispatchTouchEvent", {
        "type": "touchStart", "touchPoints": [{"x": x0, "y": y0}]})
    for i in range(1, steps + 1):
        x = x0 + (x1 - x0) * i / steps
        y = y0 + (y1 - y0) * i / steps
        await cdp.send("Input.dispatchTouchEvent", {
            "type": "touchMove", "touchPoints": [{"x": x, "y": y}]})
        await page.wait_for_timeout(16)
    await cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    await cdp.detach()


async def row_box(page, index):
    row = page.locator("#rows [data-row]").nth(index)
    await row.scroll_into_view_if_needed()
    box = await row.bounding_box()
    return await row.get_attribute("data-row"), box


async def check_swipe(browser, base, artifacts, guard):
    context = await browser.new_context(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True,
        device_scale_factor=2, locale="fr-FR", timezone_id="Europe/Paris")
    await guard(context)
    page = await context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    sent = []
    page.on("request", lambda r: sent.append((r.method, r.url, r.post_data))
            if "/verdict" in r.url else None)
    await page.goto(base + "/board?f=all")
    await expect(page.locator("#rows [data-row]").first).to_be_visible()
    # The help line follows `(pointer: coarse)`, which headless Chromium
    # does not report even with touch on.
    coarse = await page.evaluate("matchMedia('(pointer: coarse)').matches")
    assert await page.locator("#swipe-help").is_visible() == coarse

    # Right, a third of the row: 4.
    job_id, box = await row_box(page, 0)
    y = box["y"] + 30
    await touch_drag(page, (box["x"] + 40, y), (box["x"] + 40 + box["width"] * 0.35, y))
    await page.wait_for_timeout(400)
    rated = [s for s in sent if s[0] == "POST" and job_id in s[1]]
    assert rated and json.loads(rated[-1][2]) == {"rating": 4}, sent
    await expect(page.locator("#flash")).to_contain_text("Notée 4")
    # The drag did not open the offer.
    assert "sheet-open" not in (await page.get_attribute("body", "class") or "")
    await page.screenshot(path=str(artifacts / "swipe-toast.png"))

    # Undo from the toast: no U key on a phone.
    sent.clear()
    await page.locator("#flash .flash-undo").click()
    await page.wait_for_timeout(400)
    assert any(s[0] == "DELETE" and job_id in s[1] for s in sent), sent

    # Left, past half the row: 1.
    sent.clear()
    job_id, box = await row_box(page, 1)
    y = box["y"] + 30
    await touch_drag(page, (box["x"] + box["width"] * 0.75, y), (box["x"] + 10, y), steps=16)
    await page.wait_for_timeout(400)
    rated = [s for s in sent if s[0] == "POST" and job_id in s[1]]
    assert rated and json.loads(rated[-1][2]) == {"rating": 1}, sent

    # Too short: nothing. Vertical: nothing.
    sent.clear()
    job_id, box = await row_box(page, 2)
    y = box["y"] + 30
    await touch_drag(page, (box["x"] + 40, y), (box["x"] + 80, y))
    await touch_drag(page, (box["x"] + 60, y + 40), (box["x"] + 70, y - 160))
    await page.wait_for_timeout(400)
    assert not [s for s in sent if s[0] == "POST"], sent

    # Mid-drag: the band says what the row will get.
    job_id, box = await row_box(page, 3)
    y = box["y"] + 30
    cdp = await context.new_cdp_session(page)
    await cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": box["x"] + 40, "y": y}]})
    for dx in (20, 60, 120, 160):
        await cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": box["x"] + 40 + dx, "y": y}]})
        await page.wait_for_timeout(16)
    await expect(page.locator(".swipe-hint")).to_have_text("4 · Oui")
    await page.screenshot(path=str(artifacts / "swipe-mid.png"))
    await cdp.send("Input.dispatchTouchEvent", {"type": "touchCancel", "touchPoints": []})
    await cdp.detach()
    await page.wait_for_timeout(200)
    assert await page.locator(".swipe-hint").count() == 0

    # Installable: the worker covers the board itself (`/board`).
    scope = await page.evaluate("navigator.serviceWorker.ready.then(r => r.scope)")
    assert scope == base + "/board", scope
    manifest = await page.evaluate(
        "fetch(document.querySelector('link[rel=manifest]').href).then(r => r.json())")
    assert manifest["display"] == "standalone"
    assert not errors, errors
    await context.close()


async def check_offline(browser, base, artifacts, guard, runner):
    """The server gone, a navigation gets the worker's offline page.
    `context.set_offline` would not do: it does not reach the worker's own
    fetches."""
    context = await browser.new_context(viewport={"width": 390, "height": 844},
                                        locale="fr-FR")
    await guard(context)
    page = await context.new_page()
    await page.goto(base + "/board")
    await page.wait_for_function("navigator.serviceWorker.controller !== null", timeout=10_000)
    # The whole runner: a stopped site keeps its open connections.
    await runner.cleanup()
    await page.goto(base + "/board/opportunities")
    await expect(page.locator("h1")).to_have_text("Tu es hors ligne")
    loaded = await page.evaluate("document.querySelector('main img').naturalWidth")
    assert loaded == 192, loaded
    await page.screenshot(path=str(artifacts / "offline.png"))
    await context.close()


async def check_cv(browser, base, artifacts, guard, llm):
    context = await browser.new_context(viewport={"width": 1440, "height": 1000},
                                        locale="fr-FR", timezone_id="Europe/Paris")
    await guard(context)
    page = await context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    saves = []
    page.on("request", lambda r: saves.append(r.url)
            if r.method == "PUT" and r.url.endswith("/board/api/preferences") else None)
    await page.goto(base + "/board/preferences")
    # Never saved: the three questions show, with the CV shortcut.
    shortcut = page.locator("#essentials [data-cv-open]")
    await expect(shortcut).to_be_visible()
    await shortcut.click()
    dialog = page.locator("#cv-dialog")
    await expect(dialog).to_be_visible()

    # Nothing chosen: said, no call.
    await page.locator("#cv-submit").click()
    await expect(page.locator("#cv-status")).to_contain_text("Choisis un fichier")

    await page.locator("#cv-file").set_input_files(
        files=[{"name": "cv.pdf", "mimeType": "application/pdf", "buffer": _pdf(CV_TEXT)}])
    await page.locator("#cv-submit").click()
    await expect(page.locator("#cv-review")).to_be_visible()
    await expect(page.locator("#cv-found")).to_contain_text("PDF lu")
    choices = page.locator("#cv-choices .cv-choice")
    assert await choices.count() >= 5, await choices.count()
    await page.screenshot(path=str(artifacts / "cv-review.png"))
    assert "Decathlon" in llm.texts[-1][0]

    # Untick the skills, keep the rest.
    await page.locator(".cv-choice", has_text="Compétences").locator("input").uncheck()
    await page.locator("#cv-apply").click()
    await expect(dialog).to_be_hidden()
    await expect(page.locator("#ess-jobs")).to_contain_text("Data engineer")
    await expect(page.locator("#dirty-status")).to_contain_text("Formulaire rempli")
    assert not saves, saves

    await page.locator("#ess-more").click()
    await page.locator("#tab-profile").click()
    await expect(page.locator("#profile-headline")).to_have_value(
        "Data engineer · plateformes de données fiables")
    await expect(page.locator("#profile-experiences .experience-card")).to_have_count(2)
    await page.screenshot(path=str(artifacts / "cv-filled.png"), full_page=False)

    # A second import adds nothing twice and does not tick a replacement.
    await page.locator("#section-profile [data-cv-open]").click()
    await page.locator("#cv-text").fill(CV_TEXT)
    await page.locator("#cv-submit").click()
    await expect(page.locator("#cv-review")).to_be_visible()
    headline = page.locator(".cv-choice", has_text="Titre")
    await expect(headline).to_have_count(0)
    skills = page.locator(".cv-choice", has_text="Compétences")
    await expect(skills.locator("input")).to_be_checked()
    await expect(page.locator(".cv-choice", has_text="expérience")).to_have_count(0)
    await page.locator("#cv-dialog [data-close]").click()

    # Mobile: the dialog fits.
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.locator("#section-profile [data-cv-open]").click()
    width = await page.evaluate("document.documentElement.scrollWidth")
    assert width <= 390, width
    await page.screenshot(path=str(artifacts / "cv-mobile.png"))
    assert not errors, errors
    await context.close()


async def main():
    artifacts = Path(__file__).resolve().parents[1] / ".pytest-tmp" / "app"
    artifacts.mkdir(parents=True, exist_ok=True)
    db = Database(str(artifacts / f"demo-{uuid.uuid4().hex}.db"))
    seed(db)
    llm = FakeLLM() if FakeLLM is not None else None
    app = app_as(db)
    add_routes(app, db, profile=PROFILE, cities=("barcelona", "paris"),
               finance=make_finance(), llm=llm)
    add_session_routes(app, db)
    runner = web.AppRunner(app)
    await runner.setup()
    # `localhost` and not 127.0.0.1: both are secure contexts, but the
    # worker's scope check reads the origin the page was opened on.
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = f"http://localhost:{site._server.sockets[0].getsockname()[1]}"
    bad_network = []

    async def guard(context):
        async def local_only(route):
            if route.request.url.startswith(base + "/"):
                await route.continue_()
            else:
                bad_network.append("External request: " + route.request.url)
                await route.abort()
        await context.route("**/*", local_only)

    try:
        async with async_playwright() as playwright:
            options = {"headless": True}
            if os.environ.get("BROWSER_EXECUTABLE_PATH"):
                options["executable_path"] = os.environ["BROWSER_EXECUTABLE_PATH"]
            browser = await playwright.chromium.launch(**options)
            try:
                print("Checking swipe, worker and offline page…", flush=True)
                await check_swipe(browser, base, artifacts, guard)
                if FakeLLM is not None:
                    print("Checking CV import…", flush=True)
                    await check_cv(browser, base, artifacts, guard, llm)
                else:
                    print("CV import is a Pro feature: not checked", flush=True)
                print("Checking the offline page…", flush=True)
                await check_offline(browser, base, artifacts, guard, runner)
                assert not bad_network, bad_network
                print("Browser OK: swipe 4/1 + undo, vertical drag ignored, worker, offline page, CV import.")
                print(artifacts)
            finally:
                await browser.close()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

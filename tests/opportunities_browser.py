"""Optional browser check: python -m tests.opportunities_browser.

Requires Playwright and Chromium (or Edge on Windows). Isolated demo database
and screenshots in .pytest-tmp/browser; no external service contacted.
"""
import asyncio
import os
import uuid
from pathlib import Path

import yaml
from aiohttp import web
from playwright.async_api import async_playwright

from tests import instance

# The same registry as the tests and production: private sources, Pro buttons.
instance.install()

from src.database import Database
from src.desk.api import add_routes
from src.opportunities import today
from tests.conftest import make_job
from tests.user_fixtures import app_as


async def main():
    root = Path(__file__).resolve().parents[1]
    artifacts = root / ".pytest-tmp" / "browser"
    artifacts.mkdir(parents=True, exist_ok=True)
    db = Database(str(artifacts / f"demo-{uuid.uuid4().hex}.db"))
    job = make_job(
        title="Data Platform Engineer", company="Équipe musique — exemple",
        location="Rennes, France", score=78, score_growth=85, score_stack=82,
        score_passion=90, description="Python dbt data contracts BigQuery",
        missing_skills=["Airflow"], salary_is_estimated=True, salary_min=55000,
    )
    db.save(job, filter_reason=None)
    db.record_rating(job.id, 5, user_id=1)
    app = app_as(db)
    profile = yaml.safe_load((root / "config/profile.example.yaml").read_text(encoding="utf-8"))
    add_routes(app, db, profile=profile)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    errors = []
    try:
        async with async_playwright() as p:
            options = {"headless": True}
            if os.name == "nt" and not Path(p.chromium.executable_path).exists():
                options["channel"] = "msedge"
            browser = await p.chromium.launch(**options)
            try:
                page = await browser.new_page(viewport={"width": 1440, "height": 1000})
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(f"http://127.0.0.1:{port}/board/opportunities?kind=job&id={job.id}")
                await page.locator("#detail h2").first.wait_for()
                await page.locator('[data-criterion="manager"] summary').click()
                form = page.locator('form[data-observation="manager"]')
                await form.locator('[name="verdict"]').select_option("good")
                await form.locator('[name="note"]').fill("Revues techniques en binôme chaque semaine.")
                await form.locator('[name="source"]').fill("Entretien avec le manager")
                await form.locator('[name="observed_on"]').fill(today().isoformat())
                async with page.expect_response(lambda r: "/criteria/manager" in r.url and r.status == 200):
                    await form.get_by_role("button").click()
                await page.reload()
                await page.locator('[data-criterion="manager"] summary').click()
                assert await form.locator('[name="note"]').input_value() == "Revues techniques en binôme chaque semaine."
                await page.locator('[data-criterion="manager"] summary').click()
                await page.screenshot(path=str(artifacts / "desktop.png"), full_page=True)
                event = page.locator("#event-form")
                await event.locator('[name="stage"]').select_option("interview")
                await event.locator('[name="channel"]').select_option("manager")
                await event.locator('[name="note"]').fill("Entretien technique prévu.")
                async with page.expect_response(lambda r: r.url.endswith("/events") and r.status == 201):
                    await event.get_by_role("button").click()
                await page.locator(".event").first.wait_for()
                assert "Entretien technique prévu." in await page.locator(".event").first.inner_text()
                await page.locator("#review-panel summary").click()
                await page.locator("#review table").wait_for()
                assert "Pair / manager" in await page.locator("#review table").inner_text()
                async with page.expect_download() as download:
                    await page.get_by_role("link", name="Télécharger la préparation").click()
                downloaded = await download.value
                await downloaded.save_as(str(artifacts / "preparation.md"))
                assert "Revues techniques" in (artifacts / "preparation.md").read_text(encoding="utf-8")
                await page.set_viewport_size({"width": 390, "height": 844})
                await page.locator("#review-panel summary").click()
                await page.evaluate("window.scrollTo(0, 0)")
                await page.screenshot(path=str(artifacts / "mobile.png"), full_page=True)
                assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                async with page.expect_response(lambda r: "/events/" in r.url and r.status == 204):
                    await page.locator(".event").get_by_role("button", name="Retirer").click()
                assert not errors, errors
                print("Browser OK: observation saved/reloaded, event recorded/removed, review, export, mobile, no JS errors.")
                print(artifacts)
            finally:
                await browser.close()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

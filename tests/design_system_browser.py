"""Optional visual and interaction check: python -m tests.design_system_browser.

Requires Playwright and Chromium (or Edge on Windows). Uses a synthetic profile,
an isolated SQLite database and a loopback-only server. No external services or
real applications are touched. Screenshots land in .pytest-tmp/design-system.
Set BROWSER_EXECUTABLE_PATH to use a particular installed Chromium executable.
"""

import asyncio
import json
import os
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright, expect

from tests import instance

# The same registry as the tests and production: private sources, Pro buttons.
instance.install()

from src.database import Database
from src.desk.api import add_routes
from src.desk.session_api import add_routes as add_session_routes
from src.desk.telegram_api import TelegramLinkSettings
from src.desk.telegram_api import add_routes as add_telegram_routes
from src.opportunities import today
from src.search_plan import Settings
from tests.conftest import make_job
from tests.scoring_fixtures import make_finance
from tests.user_fixtures import app_as


PROFILE = {
    "recherche": {
        "positionnement": "Data Engineer — construire des pipelines fiables avec Python et dbt.",
        "mobilite": "Rennes, Nantes et télétravail en France.",
    },
    "situation": {"disponibilite": "Disponible pour un premier échange."},
    "preuves": [{
        "id": "demo-pipeline",
        "titre": "Fiabiliser un pipeline de données",
        "contexte": "Projet de démonstration — plateforme de données",
        "contribution": "Contrats de données, tests et alerting avec Python et dbt.",
        "resultat": "Anomalies détectées avant la consommation des données.",
        "competences": ["Python", "dbt", "data contracts"],
        "a_preparer": "Expliquer un incident et les compromis de validation.",
        "source": "https://example.com/portfolio",
    }],
}


def seed(db):
    """Varied demo records that stay open regardless of the date of the check."""
    rows = [
        ("Data Platform Engineer", "Atelier Sonore", "Rennes, France", "permanent", 92, None),
        ("Analytics Engineer", "Maison Data", "Nantes, France", "permanent", 86, 5),
        ("Data Engineer · Python / dbt", "Studio Atlas", "Paris, France", "contractor", 82, 4),
        ("Ingénieur données sport", "Collectif Sport", "Lyon, France", "permanent", 76, 3),
        ("Senior Data Architect", "Horizon Tech", "Paris, France", "permanent", 74, 2),
        ("Consultant Data Engineering", "Nouvelles Données", "Bordeaux, France", "contractor", 71, None),
        ("Cloud Data Engineer", "Bureau Nord", "Lille, France", "permanent", 68, None),
        ("Analytics & Streaming Engineer", "Équipe Musique", "Angers, France", "permanent", 64, 5),
        ("Mission Data Quality", "Open Studio", "Remote", "contractor", 59, None),
        ("Data Engineer — plateforme événementielle et outils internes", "Laboratoire des données", "Toulouse, France", "permanent", 53, 4),
    ]
    jobs = []
    for index, (title, company, location, contract, score, rating) in enumerate(rows):
        job = make_job(
            url=f"https://example.com/jobs/{index}", title=title, company=company,
            location=location, contract=contract, score=score,
            score_growth=min(score + 3, 100), score_passion=max(score - 5, 0),
            score_stack=min(score + 6, 100), score_money=max(score - 8, 0),
            score_housing=80 if index % 2 else 62,
            summary="Construire une plateforme de données fiable avec Python, dbt et BigQuery, au sein d’une équipe qui partage ses pratiques.",
            description="Python dbt data contracts SQL BigQuery, équipe produit et tests.",
            missing_skills=["Airflow"] if index % 2 == 0 else [],
            risks=["Rythme de présence sur site à clarifier."] if index % 3 == 0 else [],
            salary_min=48000 + index * 1000 if contract == "permanent" else None,
            salary_max=60000 + index * 1000 if contract == "permanent" else None,
            salary_is_estimated=index == 6, tjm_min=450 if contract == "contractor" else None,
            tjm_max=600 if contract == "contractor" else None,
            duration_months=12 if contract == "contractor" else None,
            work_mode="remote" if index == 8 else "hybrid", remote=index == 8,
            tier="A" if index % 2 else "S", theme="music" if index == 7 else "data",
        )
        db.save(job, filter_reason=None)
        if rating:
            db.record_rating(job.id, rating, user_id=1)
        # "To apply" on the 3 and more, as the 2026-12-04 migration did for
        # the verdicts then in service: the workbench keeps its five.
        if rating and rating >= 3:
            db.set_shortlisted(job.id, True, user_id=1)
        jobs.append(job)
    db.set_application_status(jobs[7].id, "sent", user_id=1)
    for name, city, lane, segment in [
        ("Studio des possibles", "Nantes", "cdi", "music"),
        ("Collectif numérique", "Rennes", "freelance", "data_tech"),
    ]:
        db.create_outreach_account(
            user_id=1,
            name=name, city=city, lane=lane, segment=segment, priority="P0", tier="A",
            reason="Une équipe produit avec une plateforme de données à développer.",
            source_url="https://example.com/team",
        )
    return jobs


async def saved(page, url_suffix, action, status=200):
    async with page.expect_response(lambda response: response.url.endswith(url_suffix) and response.status == status):
        await action()


async def check_layout(page, artifacts, name):
    await expect(page.locator(".app-shell")).to_have_count(1)
    await expect(page.locator(".app-sidebar")).to_have_count(1)
    await expect(page.locator(".app-topbar")).to_have_count(1)
    await expect(page.locator(".app-content")).to_have_count(1)
    await page.evaluate("document.fonts.ready")
    font_loaded = await page.evaluate("""() => [...document.fonts].some(font =>
        font.family === 'Inter' && font.status === 'loaded')""")
    assert font_loaded, (name, "The locally served Inter font did not load")
    for width, height in [(3440, 1440), (2560, 1080), (1920, 1080), (1440, 1000), (1024, 1000), (768, 1000), (390, 844)]:
        await page.set_viewport_size({"width": width, "height": height})
        await page.evaluate("window.scrollTo({top: 0, left: 0, behavior: 'instant'})")
        await page.wait_for_timeout(150)
        # A late render (fonts, data) can move the page after the scroll:
        # measure once it really stands at the top.
        await page.evaluate("window.scrollTo({top: 0, left: 0, behavior: 'instant'})")
        await page.wait_for_function("window.scrollY === 0")
        overflow = await page.evaluate("""() => ({
            viewport: innerWidth, document: document.documentElement.scrollWidth,
            offenders: [...document.querySelectorAll('body *')].filter(el => {
                const rect = el.getBoundingClientRect();
                return rect.width && rect.right > innerWidth + 1 && getComputedStyle(el).position !== 'fixed';
            }).slice(0, 8).map(el => ({tag: el.tagName, class: el.className, id: el.id}))
        })""")
        assert overflow["document"] <= width + 1, (name, width, overflow)
        shell = await page.locator(".app-shell").bounding_box()
        assert abs(shell["x"]) < 1 and abs(shell["y"]) < 1, (name, width, shell)
        assert abs(shell["width"] - width) < 1 and shell["height"] >= height, (name, width, shell)
        if width > 1000:
            # The account row closes the sidebar: it must stay on screen
            # whatever the page's length, at the top as further down, and its
            # menu (language, sign-out) must open within the screen too.
            for top in (0, 100000):
                await page.evaluate(f"window.scrollTo({{top: {top}, left: 0, behavior: 'instant'}})")
                row = await page.locator("[data-account-toggle]").bounding_box()
                assert row and 0 <= row["y"] and row["y"] + row["height"] <= height, (name, width, top, row)
            await page.locator("[data-account-toggle]").click()
            menu = await page.locator("#account-menu").bounding_box()
            assert menu and menu["y"] >= 0 and menu["x"] >= 0, (name, width, menu)
            await expect(page.locator("#account-menu .language-switch:not(.theme-switch)")).to_be_visible()
            await expect(page.locator("#account-menu .theme-switch button")).to_have_count(3)
            await expect(page.locator("#account-menu .sign-out button")).to_be_visible()
            if width == 1440:
                await page.screenshot(path=str(artifacts / f"{name}-account-menu.png"), full_page=False)
            await page.keyboard.press("Escape")
            await expect(page.locator("#account-menu")).to_be_hidden()
            await expect(page.locator("[data-account-toggle]")).to_have_attribute("aria-expanded", "false")
            await page.evaluate("window.scrollTo({top: 0, left: 0, behavior: 'instant'})")
        if width in (3440, 2560, 1440, 390):
            size = {3440: "ultrawide-3440", 2560: "ultrawide-2560", 1440: "desktop", 390: "mobile"}[width]
            await page.screenshot(path=str(artifacts / f"{name}-{size}.png"), full_page=False)
    # The top bar's button below 1000 px, the tab bar's "More" on a phone.
    toggle = page.locator("[data-menu-toggle]:visible")
    await expect(toggle).to_be_visible()
    for close in ("[data-menu-close]", "[data-menu-backdrop]", "Escape"):
        await toggle.click()
        await expect(page.locator("body")).to_have_class(re.compile(r"\bmenu-open\b"))
        await expect(toggle).to_have_attribute("aria-expanded", "true")
        if close == "Escape":
            await page.keyboard.press("Escape")
        elif close == "[data-menu-backdrop]":
            await page.locator(close).click(position={"x": 380, "y": 400})
        else:
            await page.locator(close).click()
        await expect(page.locator("body")).not_to_have_class(re.compile(r"\bmenu-open\b"))
        await expect(toggle).to_have_attribute("aria-expanded", "false")
    await page.set_viewport_size({"width": 1440, "height": 1000})


async def check_board(page, base, jobs, artifacts):
    await page.goto(base + "/board")
    await page.locator("[data-row]").first.wait_for()
    await page.locator('#f-state [data-v="all"]').click()
    await expect(page.locator("[data-row]")).to_have_count(10)
    await page.locator('#f-lane [data-v="contractor"]').click()
    await expect(page.locator("[data-row]")).to_have_count(3)
    await page.locator('#f-lane [data-v="all"]').click()
    # The Region options are the reader's: with no zone saved yet, the
    # countries of the offers and the offers naming no place.
    region_values = await page.locator("#f-region option").evaluate_all("o => o.map(x => x.value)")
    assert region_values == ["all", "country:fr", "remote"], region_values
    await page.locator("#f-region").select_option("remote")
    await expect(page.locator("[data-row]")).to_have_count(1)
    await page.locator("#f-region").select_option("all")
    # The filters live in the address: a reload reopens the same list.
    await page.locator('#f-lane [data-v="contractor"]').click()
    await expect(page).to_have_url(re.compile(r"lane=contractor"))
    await page.reload()
    await page.locator("[data-row]").first.wait_for()
    await expect(page.locator("[data-row]")).to_have_count(3)
    await expect(page.locator('#f-lane [data-v="contractor"]')).to_have_attribute("aria-pressed", "true")
    await page.locator('#f-lane [data-v="all"]').click()
    # The search reads the summary too, served by the API.
    await page.locator("#f-q").fill("bigquery")
    await expect(page.locator("[data-row]")).to_have_count(10)
    await page.locator("#f-q").fill("")
    # "?" lists every key.
    await page.evaluate("document.activeElement.blur()")
    await page.keyboard.press("?")
    await expect(page.locator("#keys-dialog")).to_be_visible()
    await page.keyboard.press("Escape")
    await expect(page.locator("#keys-dialog")).to_be_hidden()
    # T: the quick sort, one offer at a time; the arrows walk the list.
    await page.keyboard.press("t")
    await expect(page.locator("#focus-dialog")).to_be_visible()
    await expect(page.locator("#focus-progress")).to_have_text(re.compile(r"^1 / 10$"))
    await expect(page.locator("#focus-body .focus-rate button")).to_have_count(5)
    await page.keyboard.press("ArrowRight")
    await expect(page.locator("#focus-progress")).to_have_text(re.compile(r"^2 / 10$"))
    await page.screenshot(path=str(artifacts / "board-quick-sort.png"), full_page=False)
    await page.keyboard.press("Escape")
    await expect(page.locator("#focus-dialog")).to_be_hidden()
    # A 2 asks why, under the row; Skip folds it; U puts the rating back.
    low = page.locator('[data-row] .rate button[data-n="2"][aria-pressed="false"]').first
    row_id = await low.get_attribute("data-rate")
    await low.click()
    ask = page.locator(f'[data-row="{row_id}"] .ask-why')
    await expect(ask).to_be_visible()
    await expect(ask.locator("button[data-why]")).to_have_count(7)
    await ask.locator("[data-why-skip]").click()
    await expect(ask).to_have_count(0)
    await page.evaluate("document.activeElement.blur()")
    await page.keyboard.press("u")
    await expect(page.locator(f'[data-row="{row_id}"] .rate button[data-n="2"]')).to_have_attribute("aria-pressed", "false")
    await page.locator("#f-min").select_option("70")
    await expect(page.locator("[data-row]")).to_have_count(6)
    await page.locator("#f-min").select_option("0")
    await page.locator("#f-q").fill("Atelier Sonore")
    await expect(page.locator("[data-row]")).to_have_count(1)
    await page.locator("#f-q").fill("")
    await page.locator('[data-mode="etabli"]').click()
    # The four rated 3 or more, plus the application sent (jobs[7]): since the
    # pipeline, the workbench keeps every application still alive.
    await expect(page.locator("[data-row]")).to_have_count(5)
    await page.locator('[data-mode="tri"]').click()
    await page.locator('#f-state [data-v="all"]').click()
    # An expired ad leaves the board, and "Undo" brings it back
    # (2026-12-04). jobs[8] is unrated, untouched by what follows.
    gone = jobs[8]
    total = await page.locator("[data-row]").count()
    await page.locator(f'[data-pick="{gone.id}"]').click()
    await saved(page, f"/{gone.id}/closed", lambda: page.locator(f'#panel [data-closed="{gone.id}"]').click())
    await expect(page.locator("[data-row]")).to_have_count(total - 1)
    await saved(page, f"/{gone.id}/closed", lambda: page.locator("#flash .flash-undo").click())
    await expect(page.locator("[data-row]")).to_have_count(total)
    job = jobs[0]
    await page.locator(f'[data-pick="{job.id}"]').click()
    await expect(page.locator("#panel .sum")).to_contain_text("Construire")
    await saved(page, f"/{job.id}/verdict", lambda: page.locator(f'[data-rate="{job.id}"][data-n="2"]').click())
    await expect(page.locator(".row.busy")).to_have_count(0)
    await saved(page, f"/{job.id}/verdict", lambda: page.locator('#panel [data-why="loin"]').click())
    await expect(page.locator(".row.busy")).to_have_count(0)
    comment = "Équipe intéressante ; organisation du télétravail à préciser."
    await page.locator("textarea[data-say]").fill(comment)
    await saved(page, f"/{job.id}/verdict", lambda: page.locator("textarea[data-say]").blur())
    await expect(page.locator(".row.busy")).to_have_count(0)
    await saved(page, f"/{job.id}/verdict", lambda: page.locator(f'[data-rate="{job.id}"][data-n="5"]').click())
    await expect(page.locator(".row.busy")).to_have_count(0)
    await saved(page, f"/{job.id}/status", lambda: page.locator(f'[data-post-btn="{job.id}"]').click())
    await expect(page.locator(".row.busy")).to_have_count(0)
    await page.reload()
    await page.locator('#f-state [data-v="all"]').click()
    await page.locator(f'[data-pick="{job.id}"]').click()
    await expect(page.locator(f'[data-rate="{job.id}"][data-n="5"]')).to_have_attribute("aria-pressed", "true")
    await expect(page.locator(f'[data-post-btn="{job.id}"]')).to_have_attribute("aria-pressed", "true")
    await expect(page.locator("textarea[data-say]")).to_have_value(comment)
    await check_layout(page, artifacts, "board")
    await page.locator('.app-sidebar a[data-nav="etabli"]').click()
    await page.wait_for_url(base + "/board?mode=etabli")
    await expect(page.locator('[data-mode="etabli"]')).to_have_attribute("aria-pressed", "true")
    await expect(page.locator('.app-sidebar a[data-nav="etabli"]')).to_have_attribute("aria-current", "page")
    # The same five, plus jobs[0], just applied to: an application stays in
    # the pipeline instead of leaving the workbench.
    await expect(page.locator("[data-row]")).to_have_count(6)
    # One column per stage; a card opens on its application, and the
    # Prepare tab brings the preparation into the panel.
    await expect(page.locator("#rows.pipeline .stage-col")).to_have_count(4)
    await page.locator(f'.tile [data-pick="{job.id}"]').click()
    await expect(page.locator('#panel [data-tab="app"]')).to_have_attribute("aria-selected", "true")
    await expect(page.locator("#panel [data-status]").first).to_be_visible()
    await page.locator('#panel [data-tab="prep"]').click()
    await expect(page.locator('#panel [data-tab="prep"]')).to_have_attribute("aria-selected", "true")
    await expect(page.locator("#panel .prep, #panel .hint").first).to_be_visible()
    await page.screenshot(path=str(artifacts / "board-workbench.png"), full_page=False)
    await page.locator('#panel [data-tab="offer"]').click()


async def check_start(page, base, artifacts):
    """The first-run questionnaire: five screens on the same document as My
    expectations, a count of the offers kept on each, then a save."""
    await page.set_viewport_size({"width": 1280, "height": 900})
    await page.goto(base + "/board/start")
    await expect(page.locator("#step h1")).to_be_visible()
    await expect(page.locator("#step-count")).to_have_text(re.compile(r"^1 "))
    await page.locator('#step .ob-foot [data-go="1"]').click()
    # The job: a search adds one from the catalogue.
    await page.locator("#job-search").fill("mlops")
    await page.locator("[data-add-job]").first.click()
    await expect(page.locator('[data-job][aria-pressed="true"]')).not_to_have_count(0)
    await expect(page.locator("#yield-line b").first).to_be_visible()
    await page.locator('#step .ob-foot [data-go="2"]').click()
    # The level: seven levels, interns and staff apart.
    await expect(page.locator("[data-level]")).to_have_count(7)
    if await page.locator('[data-level="confirme"]').get_attribute("aria-pressed") != "true":
        await page.locator('[data-level="confirme"]').click()
    await expect(page.locator('[data-level="confirme"]')).to_have_attribute("aria-pressed", "true")
    await page.locator("#stack-add").fill("dbt")
    await page.locator("#stack-form button").click()
    await expect(page.locator('[data-unstack="dbt"]')).to_have_count(1)
    await page.locator('#step .ob-foot [data-go="3"]').click()
    # The places: a city found by name, its priority and radius.
    before = await page.locator(".zone").count()
    await page.locator("#zone-search").fill("nant")
    await page.locator("[data-add-zone]").first.click()
    await expect(page.locator(".zone")).to_have_count(before + 1)
    await page.locator(f'[data-prio="{before}:20"]').click()
    await page.locator(f'[data-radius="{before}:15"]').click()
    await page.locator('[data-elsewhere="remote"]').click()
    await page.screenshot(path=str(artifacts / "start-places.png"), full_page=True)
    await page.locator('#step .ob-foot [data-go="4"]').click()
    await page.locator("[data-sector]").first.click()
    await page.locator('#step .ob-foot [data-go="5"]').click()
    await expect(page.locator("#yield-big b").first).to_be_visible()
    await page.screenshot(path=str(artifacts / "start-done.png"), full_page=True)
    # A phone: nothing wider than the screen.
    await page.set_viewport_size({"width": 390, "height": 844})
    width = await page.evaluate("document.documentElement.scrollWidth")
    assert width <= 391, width
    await page.set_viewport_size({"width": 1280, "height": 900})
    await saved(page, "/board/api/preferences", lambda: page.locator("#save").click())
    await page.wait_for_url(base + "/board")
    prefs = await page.evaluate("fetch('/board/api/preferences').then(r => r.json()).then(d => d.preferences)")
    assert "confirme" in prefs["levels"], prefs["levels"]
    assert "dbt" in prefs["stack_known"], prefs["stack_known"]
    assert prefs["zones_only"] is True and prefs["remote"] == "accepted", (prefs["zones_only"], prefs["remote"])
    zone = prefs["zones"][before]
    assert zone["bonus"] == 20 and zone["radius_km"] == 15 and not zone["excluded"], zone
    assert any(v > 0 for v in prefs["passion_sectors"].values()), prefs["passion_sectors"]
    # The dark theme, chosen in the account menu, on three pages.
    await page.set_viewport_size({"width": 1440, "height": 1000})
    await page.locator("[data-account-toggle]").click()
    await page.locator('[data-theme-choice="dark"]').click()
    await expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    for path, name in (("/board", "board"), ("/board/prospection", "prospection"), ("/board/account", "account")):
        await page.goto(base + path)
        await expect(page.locator("html")).to_have_attribute("data-theme", "dark")
        await page.wait_for_timeout(400)
        await page.screenshot(path=str(artifacts / f"{name}-dark.png"), full_page=False)
    await page.evaluate("localStorage.removeItem('tj-theme')")


async def check_prospection(page, base, artifacts):
    await page.locator('.app-sidebar a[href="/board/prospection"]').click()
    await page.wait_for_url(base + "/board/prospection")
    await page.locator("[data-account]").first.wait_for()
    await page.locator("#open-account").click()
    await page.locator("#a-name").fill("Atelier Démo")
    await page.locator("#a-city").fill("Rennes")
    await page.locator("#a-reason").fill("Développer la plateforme data au contact de l’équipe produit.")
    await page.locator("#a-source").fill("https://example.com/atelier")
    await saved(page, "/outreach/accounts", lambda: page.locator('#account-form button[type="submit"]').click(), 201)
    await expect(page.locator("#detail h2").first).to_have_text("Atelier Démo")
    await page.get_by_text("Ajouter un contact", exact=True).click()
    form = page.locator("#contact-form")
    await form.locator('[name="full_name"]').fill("Camille Démo")
    await form.locator('[name="role"]').fill("Engineering Manager")
    await form.locator('[name="contact_kind"]').select_option("manager")
    await saved(page, "/contacts", lambda: form.locator('button[type="submit"]').click(), 201)
    await expect(page.locator("#detail")).to_contain_text("Camille Démo")
    await page.get_by_text("Planifier une action", exact=True).click()
    action = page.locator("#action-form")
    await action.locator('[name="action_type"]').select_option("call")
    await action.locator('[name="contact_id"]').select_option(label="Camille Démo")
    await action.locator('[name="due_local"]').fill((datetime.now() - timedelta(days=1)).strftime("%Y-%m-%dT10:00"))
    await action.locator('[name="note"]').fill("Préparer les questions sur les pratiques de l’équipe.")
    await saved(page, "/actions", lambda: action.locator('button[type="submit"]').click(), 201)
    await expect(page.locator(".action[data-state=planned]")).to_have_count(1)
    await page.locator('[data-view="all"]').click()
    await page.locator("#f-lane").select_option("freelance")
    await expect(page.locator("[data-account]")).to_have_count(1)
    await page.locator("#f-lane").select_option("")
    await expect(page.locator("[data-account]")).to_have_count(3)
    await page.locator("#f-city").fill("Rennes")
    await expect(page.locator("[data-account]")).to_have_count(2)
    await page.locator("#f-city").fill("")
    await expect(page.locator("[data-account]")).to_have_count(3)
    await page.locator("[data-account]").filter(has_text="Atelier Démo").click()
    await expect(page.locator("#detail h2").first).to_have_text("Atelier Démo")
    await check_layout(page, artifacts, "prospection")
    async with page.expect_response(lambda response: "/outreach/actions/" in response.url and response.request.method == "PATCH" and response.status == 200):
        await page.locator("[data-done]").click()
    await expect(page.locator(".action[data-state=done]")).to_have_count(1)
    await page.locator("#open-discovery").click()
    await expect(page.locator("#discovery-dialog")).to_be_visible()
    await page.locator("#discovery-dialog [data-close]").click()


async def check_opportunities(page, base, artifacts):
    await page.goto(base + "/board/opportunities")
    await page.wait_for_url(base + "/board/opportunities")
    await page.locator("#targets .target").first.wait_for()
    profile = page.locator("#profile").locator("xpath=ancestor::details[1]")
    await profile.locator("summary").click()
    await expect(page.locator("#profile")).to_contain_text("Data Engineer")
    await expect(page.locator("#library")).to_contain_text("Fiabiliser un pipeline")
    await profile.locator("summary").click()
    await page.locator("#search").fill("Atelier Sonore")
    await expect(page.locator("#targets .target")).to_have_count(1)
    await page.locator("#targets .target").click()
    await expect(page.locator("#detail h2").first).to_contain_text("Atelier Sonore")
    await page.locator("#search").fill("")
    await page.locator('[data-criterion="manager"] summary').click()
    form = page.locator('form[data-observation="manager"]')
    note = "Revues techniques en binôme chaque semaine."
    await form.locator('[name="verdict"]').select_option("good")
    await form.locator('[name="note"]').fill(note)
    await form.locator('[name="source"]').fill("Échange avec le manager")
    await form.locator('[name="observed_on"]').fill(today().isoformat())
    await saved(page, "/criteria/manager", lambda: form.get_by_role("button").click())
    await page.reload()
    await page.locator('[data-criterion="manager"] summary').click()
    await expect(form.locator('[name="note"]')).to_have_value(note)
    await page.locator('[data-criterion="manager"] summary').click()
    event = page.locator("#event-form")
    await event.locator('[name="stage"]').select_option("interview")
    await event.locator('[name="channel"]').select_option("manager")
    await event.locator('[name="note"]').fill("Entretien technique prévu.")
    await saved(page, "/events", lambda: event.get_by_role("button").click(), 201)
    await expect(page.locator(".event")).to_contain_text("Entretien technique prévu.")
    await page.locator("#review-panel summary").click()
    await expect(page.locator("#review table")).to_contain_text("Pair / manager")
    await page.locator("#review-panel summary").click()
    async with page.expect_download() as download:
        await page.locator('a[href$="/preparation.md"]').click()
    await (await download.value).save_as(str(artifacts / "preparation.md"))
    assert note in (artifacts / "preparation.md").read_text(encoding="utf-8")
    await check_layout(page, artifacts, "opportunities")
    async with page.expect_response(lambda response: "/events/" in response.url and response.status == 204):
        await page.locator(".event [data-delete]").click()
    await expect(page.locator(".event")).to_have_count(0)
    await page.wait_for_load_state("networkidle")
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.locator("[data-menu-toggle]:visible").click()
    await page.locator('.app-sidebar .nav-item[href="/board"]').click()
    await page.wait_for_url(base + "/board")
    await expect(page.locator("body")).not_to_have_class(re.compile(r"\bmenu-open\b"))
    await page.locator("[data-row]").first.wait_for()


async def pick(page, field, text, option):
    """Types into an autocomplete field and picks an option by its text."""
    await page.locator(field).fill(text)
    listbox = page.locator(field + " + .listbox")
    await expect(listbox).to_be_visible()
    await listbox.get_by_role("option", name=option).first.click()
    await expect(listbox).to_be_hidden()


async def check_preferences(page, base, artifacts):
    await page.set_viewport_size({"width": 1440, "height": 1000})
    await page.locator('.app-sidebar a[href="/board/preferences"]').click()
    await page.wait_for_url(base + "/board/preferences")
    await expect(page.locator("#preferences-fields")).to_be_enabled()
    # Never saved: three questions first, the six tabs behind them.
    await expect(page.locator("#essentials")).to_be_visible()
    await expect(page.locator('[data-step="terms"]')).to_be_hidden()
    await page.locator("#ess-save").click()
    await expect(page.locator("#ess-status")).to_contain_text("au moins un métier")
    await page.locator("#ess-more").click()
    await expect(page.locator("#essentials")).to_be_hidden()
    await expect(page.locator('[data-step="terms"]')).to_be_visible()
    await expect(page.locator("#advanced")).to_be_visible()
    # First visit, nothing chosen yet: since the least-privilege rule, no job
    # and no country want nothing, so the preview may well say 0 out of 10.
    await expect(page.locator("#preview-lead")).to_contain_text(
        re.compile(r"offres? passe(nt)? sur 10"))
    original = await page.evaluate("collect()")
    loaded = await page.evaluate("loaded")
    assert original == loaded, {key: (loaded.get(key), original.get(key)) for key in loaded.keys() | original.keys() if loaded.get(key) != original.get(key)}
    await pick(page, "#job-search", "analytics", "Analytics engineer")
    chip = page.locator('[data-job="analytics_engineer"]')
    await chip.locator(".open").click()
    await expect(chip).to_contain_text("Reconnu dans un intitulé")
    await page.locator("#keyword-exceptions > summary").click()
    await page.locator("#title-exclude").fill("architect")
    await page.locator("#title-exclude").press("Enter")
    await expect(page.locator("#preview-lead")).to_contain_text("9 offres passent sur 10")
    await expect(page.locator("#preview")).to_contain_text("mot exclu dans l'intitulé")
    await pick(page, "#stack-known", "postgres", "PostgreSQL")
    await pick(page, "#stack-known", "k8s", "Kubernetes")
    await page.locator("#stack-wanted").fill("Outil maison")
    await page.locator("#stack-wanted").press("Enter")
    # Pasting aliases deduplicates them against the already selected stack.
    await page.get_by_role("combobox", name="Niveau actuel en PostgreSQL", exact=True).select_option("advanced")
    await page.get_by_role("combobox", name="Niveau visé en Outil maison", exact=True).select_option("expert")
    await page.locator("#stack-known").fill("postgres, k8s, dbt,")
    stack = await page.evaluate("collect().stack_known")
    assert stack.count("postgresql") == 1 and stack.count("kubernetes") == 1
    await expect(page.locator("#dirty-status")).to_have_text("Modifications non enregistrées")
    await page.locator('[data-step="places"]').click()
    await pick(page, "#baseline-search", "paris", "Paris (75), France")
    await page.locator('[data-place-kind="dept"]').click()
    await pick(page, "#zone-search", "44", "Loire-Atlantique (44)")
    await expect(page.locator('#zones .zone')).to_have_count(1)
    await page.locator('[data-place-kind="city"]').click()
    await pick(page, "#zone-search", "renne", "Rennes (35)")
    rennes = page.locator('[data-place="fr:city:rennes"]')
    await rennes.locator('[data-zone="radius_km"]').fill("50")
    await rennes.locator(".preference-select").select_option("20")
    await rennes.locator(".zone-exact summary").click()
    await rennes.locator('[data-zone="bonus"]').fill("17")
    await expect(rennes.locator(".preference-select")).to_have_value("custom")
    await page.locator('[data-step="terms"]').click()
    cdi = page.locator('[data-field="contracts"][value="cdi"]')
    await page.locator("#salary").fill("65000")
    await cdi.uncheck(force=True)
    await expect(page.locator("#cdi-conditions")).to_be_hidden()
    await cdi.check(force=True)
    await expect(page.locator("#salary")).to_have_value("65000")
    freelance = page.locator('[data-field="contracts"][value="freelance"]')
    await page.locator("#m-tjm").fill("550")
    await freelance.uncheck(force=True)
    await expect(page.locator("#freelance-conditions")).to_be_hidden()
    await expect(page.locator("#m-low")).to_be_hidden()
    await freelance.check(force=True)
    await expect(page.locator("#m-tjm")).to_have_value("550")
    await page.locator('[data-step="profile"]').click()
    await pick(page, "#languages", "espagnol", "Espagnol")
    await page.locator("#profile-headline").fill("Data engineer")
    await page.locator("#profile-goals").fill("Construire une plateforme streaming")
    await page.locator("#experience-add").click()
    await page.locator("#experience-0-role").fill("Data Engineer")
    await page.locator("#experience-0-company").fill("Studio Data")
    await page.locator("#experience-0-start").fill("2023-01")
    await page.locator("#experience-0-end").fill("2024-06")
    await page.locator("#experience-0-highlights").fill("Fiabiliser les pipelines")
    await page.locator('[data-step="passions"]').click()
    await pick(page, "#sector-search", "musique", "Musique")
    await expect(page.locator('#sectors [data-sector="musique"]')).to_be_visible()
    await pick(page, "#liked-search", "Atelier", "Atelier Sonore")
    await pick(page, "#blocked-search", "Bureau", "Bureau Nord")
    await expect(page.locator("#preview-lead")).to_contain_text("8 offres passent sur 10")
    await page.locator("#preview .collect-disclosure > summary").click()
    await expect(page.locator("#preview-collect")).to_contain_text(re.compile(r"requêtes? aux sources"))
    await expect(page.locator("#preview-collect")).to_contain_text("€/mois")
    await saved(page, "/board/api/preferences", lambda: page.locator("#save").click())
    await expect(page.locator("#essentials")).to_be_hidden()
    await expect(page.locator("#dirty-status")).to_have_text("Toutes les modifications sont enregistrées")
    await expect(page.locator("#reset")).to_be_disabled()
    await page.reload()
    await expect(page.locator("#preferences-fields")).to_be_enabled()
    await expect(page.locator('[data-job="analytics_engineer"]')).to_be_visible()
    # Persisted technologies, languages, custom bonuses and exact weights.
    stored = await page.evaluate("collect()")
    assert "Outil maison".lower() in stored["stack_wanted"]
    assert "es" in stored["languages"]
    assert stored["stack_known_levels"] == {"postgresql": "advanced"}
    assert stored["stack_wanted_levels"] == {"outil maison": "expert"}
    assert stored["profile_details"]["goals"] == "Construire une plateforme streaming"
    assert stored["profile_details"]["experiences"][0]["company"] == "Studio Data"
    assert stored["weights"] == original["weights"]
    assert next(z for z in stored["zones"] if z["place"] == "fr:city:rennes")["bonus"] == 17
    await page.locator('[data-step="places"]').click()
    await expect(page.locator('[data-place="fr:city:rennes"] [data-zone="radius_km"]')).to_have_value("50")
    await expect(page.locator('[data-place="fr:city:rennes"] .preference-select')).to_have_value("custom")
    await page.locator('[data-step="passions"]').click()
    await expect(page.locator('#companies-liked [data-company="atelier sonore"]')).to_be_visible()
    await expect(page.locator('#companies-blocked [data-blocked="bureau nord"]')).to_be_visible()
    await pick(page, "#blocked-search", "Atelier", "Atelier Sonore")
    await expect(page.locator("#company-conflict")).to_be_visible()
    await page.locator("#reset").click()
    await expect(page.locator("#company-conflict")).to_be_hidden()
    assert await page.evaluate("collect()") == stored
    # A hidden invalid finance-city control reveals its visible search field.
    # An empty city is valid since audit bug 9; an unknown one is not — the
    # case of a saved city since dropped from the cost table.
    await page.locator('[data-step="places"]').click()
    await page.evaluate("document.getElementById('baseline').value = 'narnia'")
    await page.locator('[data-step="jobs"]').click()
    await saved(page, "/board/api/preferences", lambda: page.locator("#save").click(), 400)
    await expect(page.locator('[data-step-panel="places"]')).to_be_visible()
    await expect(page.locator("#baseline-search")).to_have_attribute("aria-invalid", "true")
    await expect(page.locator("#baseline-search")).to_be_focused()
    await page.locator("#reset").click()
    # An error in nested advanced settings opens all containing disclosures.
    await page.locator("#advanced > summary").click()
    weights = page.locator(".advanced-group").filter(has=page.locator("#w-growth"))
    await weights.locator("summary").click()
    for field in ("#w-growth", "#w-stack", "#w-passion"):
        await page.locator(field).fill("0")
    await page.locator("#advanced > summary").click()
    await page.locator('[data-step="jobs"]').click()
    await saved(page, "/board/api/preferences", lambda: page.locator("#save").click(), 400)
    await expect(page.locator("#error")).to_contain_text("Croissance, stack et passion")
    await expect(page.locator("#advanced")).to_have_attribute("open", "")
    await expect(weights).to_have_attribute("open", "")
    await page.locator("#reset").click()
    await page.locator("#advanced > summary").click()
    await check_layout(page, artifacts, "preferences-jobs")
    await page.locator('[data-step="profile"]').click()
    await check_layout(page, artifacts, "preferences-profile")
    await page.locator('[data-step="places"]').click()
    await check_layout(page, artifacts, "preferences-places")
    await page.locator('[data-step="terms"]').click()
    await check_layout(page, artifacts, "preferences-conditions")
    await page.locator('[data-step="notify"]').click()
    await page.locator('[data-threshold="digest"]').fill("50")
    await expect(page.locator("#digest")).to_have_value("50")
    await page.locator("#reset").click()
    # Keyboard section navigation and compact mobile preview.
    await page.locator('[data-step="jobs"]').focus()
    await page.keyboard.press("ArrowRight")
    await expect(page.locator('[data-step="profile"]')).to_have_attribute("aria-selected", "true")
    await page.set_viewport_size({"width": 390, "height": 844})
    await expect(page.locator("#preview-disclosure")).not_to_have_attribute("open", "")
    await page.set_viewport_size({"width": 1440, "height": 1000})
    await expect(page.locator("#preview-disclosure")).to_have_attribute("open", "")
    # Free jobs use token keywords and a searchable family, then round-trip.
    await page.locator('[data-step="jobs"]').click()
    await page.locator("#custom-open").click()
    await page.locator("#custom-label").fill("Ingénieur API métier")
    await page.locator("#custom-keywords").fill("api métier, plateforme interne,")
    await pick(page, "#custom-family-search", "backend", "Développement backend")
    await expect(page.locator("#custom-preview")).to_contain_text("plateforme interne")
    await page.locator("#custom-add").click()
    await saved(page, "/board/api/preferences", lambda: page.locator("#save").click())
    await page.reload()
    await expect(page.locator("#preferences-fields")).to_be_enabled()
    custom = (await page.evaluate("collect()"))["custom_jobs"][0]
    assert custom["family"] == "backend"
    assert custom["keywords"] == ["api metier", "plateforme interne"], custom
    # A late suggestions response must not reopen a list closed by Escape.
    await page.locator('[data-step="places"]').click()
    requested, release, fulfilled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def delayed_places(route):
        if requested.is_set():
            await route.continue_()
            return
        requested.set()
        response = await route.fetch()
        await release.wait()
        await route.fulfill(response=response)
        fulfilled.set()

    await page.route("**/board/api/places?*", delayed_places)
    await page.locator("#zone-search").fill("loire")
    await asyncio.wait_for(requested.wait(), timeout=5)
    await page.locator("#zone-search").press("Escape")
    release.set()
    await asyncio.wait_for(fulfilled.wait(), timeout=5)
    await page.wait_for_timeout(200)
    await expect(page.locator("#zone-results")).to_be_hidden()
    await page.unroute("**/board/api/places?*", delayed_places)
    # A preview started before an edit must not overwrite the new draft.
    await page.locator('[data-step="jobs"]').click()
    await expect(page.locator("#preferences-metrics")).to_have_attribute("aria-busy", "false")
    requested, release, fulfilled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def delayed_preview(route):
        if requested.is_set():
            await route.continue_()
            return
        requested.set()
        response = await route.fetch()
        body = await response.json()
        body["kept"] = 999
        await release.wait()
        await route.fulfill(response=response, json=body)
        fulfilled.set()

    await page.route("**/board/api/preferences/preview", delayed_preview)
    await page.evaluate("runPreview()")
    await asyncio.wait_for(requested.wait(), timeout=5)
    await page.locator("#years").fill("2")
    release.set()
    await asyncio.wait_for(fulfilled.wait(), timeout=5)
    await page.unroute("**/board/api/preferences/preview", delayed_preview)
    await page.wait_for_timeout(200)
    await expect(page.locator("#metric-kept")).not_to_have_text("999")
    await expect(page.locator("#preferences-metrics")).to_have_attribute("aria-busy", "true")
    await page.locator("#reset").click()
    await expect(page.locator("#preferences-metrics")).to_have_attribute("aria-busy", "false")

    # Multiple levels, explicit exclusions and conversion of legacy keywords.
    await page.locator('[data-step="jobs"]').click()
    await page.locator('[data-field="levels"] input[value="junior"]').check()
    await page.locator('[data-field="levels"] input[value="confirme"]').check()
    await page.locator('[data-field="excluded_levels"] input[value="internship"]').check()
    await page.locator('[data-field="excluded_levels"] input[value="lead"]').check()
    await page.locator('[data-field="levels"] input[value="lead"]').check()
    await expect(page.locator('[data-field="excluded_levels"] input[value="lead"]')).not_to_be_checked()
    await page.locator('[data-field="excluded_levels"] input[value="lead"]').check()
    await expect(page.locator('[data-field="levels"] input[value="lead"]')).not_to_be_checked()
    await page.locator("#keyword-exceptions > summary").click()
    await page.locator("#title-exclude").fill("intern, graduate,")
    await page.locator("#simplify-exclusions").click()
    prefs = await page.evaluate("collect()")
    assert prefs["excluded_levels"] == ["internship", "junior", "lead"]
    assert prefs["levels"] == ["confirme"]
    assert "architect" in prefs["title_exclude"] and "intern" not in prefs["title_exclude"]
    await page.locator('[data-step="places"]').click()
    await page.get_by_role("combobox", name="Mode de travail en France", exact=True).select_option("remote")
    assert (await page.evaluate("collect()"))["remote_countries"] == ["FR"]
    await expect(page.locator("#preview")).to_contain_text("full remote exigé")
    await saved(page, "/board/api/preferences", lambda: page.locator("#save").click())
    await page.reload()
    await expect(page.locator("#preferences-fields")).to_be_enabled()
    assert (await page.evaluate("collect()"))["remote_countries"] == ["FR"]
    assert (await page.evaluate("collect()"))["excluded_levels"] == ["internship", "junior", "lead"]
    # Nested profile errors reveal the section and focus the relevant month.
    await page.locator('[data-step="profile"]').click()
    await page.locator("#experience-0-end").fill("2022-06")
    await page.locator('[data-step="jobs"]').click()
    await saved(page, "/board/api/preferences", lambda: page.locator("#save").click(), 400)
    await expect(page.locator('[data-step-panel="profile"]')).to_be_visible()
    await expect(page.locator("#experience-0-end")).to_be_focused()
    await page.locator("#reset").click()
    # The same forms render in English, including dynamically created rows.
    await page.goto(base + "/board/language/en?next=/board/preferences")
    await page.goto(base + "/board/preferences")
    await expect(page.locator("#preferences-fields")).to_be_enabled()
    await expect(page.locator('[data-step="profile"]')).to_have_text("My profile")
    await page.locator('[data-step="profile"]').click()
    await expect(page.get_by_label("Role or project", exact=True)).to_have_value("Data Engineer")
    await page.locator('[data-step="jobs"]').click()
    await expect(page.get_by_role("combobox", name="Current level in PostgreSQL", exact=True)).to_have_value("advanced")

    # A realistically long stack stays a readable, bounded list on mobile.
    await page.locator("#stack-known").fill("python, dbt, sql, apache flink, bigquery, gcp, data contracts, alerting, etl, elt, streaming, modelisation, react, next.js, typescript, vue.js, spring boot, java, node.js, tailwind css, docusaurus, elasticsearch, mongodb, docker, apis llm, prompt engineering, automatisation, power bi,")
    assert len((await page.evaluate("collect()"))["stack_known"]) >= 28
    await page.locator("#stack-known").blur()
    await expect(page.locator("#preferences-metrics")).to_have_attribute("aria-busy", "false")
    await check_layout(page, artifacts, "preferences-long-stack")
    await page.set_viewport_size({"width": 1440, "height": 1000})
    await page.locator("#stack-known").locator("xpath=ancestor::div[contains(@class, 'form-card')][1]").screenshot(path=str(artifacts / "preferences-stack-detail.png"))
    await page.locator("#reset").click()


async def main():
    artifacts = Path(__file__).resolve().parents[1] / ".pytest-tmp" / "design-system"
    artifacts.mkdir(parents=True, exist_ok=True)
    db = Database(str(artifacts / f"demo-{uuid.uuid4().hex}.db"))
    jobs = seed(db)
    app = app_as(db)
    add_routes(app, db, profile=PROFILE, cities=("barcelona", "paris"),
               finance=make_finance(),
               collect=Settings(quotas={"wttj": 20, "jobspy:linkedin": 26,
                                        "francetravail": 20},
                                prices={"input": 0.09, "output": 0.55}))
    add_session_routes(app, db)
    add_telegram_routes(app, db, TelegramLinkSettings(bot_username="demo_bot"))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    errors, bad_network = [], []
    try:
        async with async_playwright() as playwright:
            options = {"headless": True}
            if os.environ.get("BROWSER_EXECUTABLE_PATH"):
                options["executable_path"] = os.environ["BROWSER_EXECUTABLE_PATH"]
            elif os.name == "nt" and not Path(playwright.chromium.executable_path).exists():
                options["channel"] = "msedge"
            browser = await playwright.chromium.launch(**options)
            page = None
            try:
                context = await browser.new_context(viewport={"width": 1440, "height": 1000}, locale="fr-FR", timezone_id="Europe/Paris")

                async def local_only(route):
                    if route.request.url.startswith(base + "/"):
                        await route.continue_()
                    else:
                        bad_network.append("External request: " + route.request.url)
                        await route.abort()

                await context.route("**/*", local_only)
                page = await context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                # A 400 from the preferences API is a validation answer the
                # page shows to the person; the check provokes one on purpose.
                page.on("response", lambda response: bad_network.append(f"HTTP {response.status}: {response.url}") if response.status >= 400 and not (response.status == 400 and "/board/api/preferences" in response.url) else None)
                # Chromium reports an unread response body as aborted when a
                # later navigation replaces the document. The write itself is
                # verified below after reload, so only real transport failures
                # belong in this list.
                page.on("requestfailed", lambda request: bad_network.append(f"Failed: {request.url} ({request.failure})") if not (request.failure == "net::ERR_ABORTED" and (request.url.startswith(base + "/board/api/") or request.url.endswith("/preparation.md"))) else None)
                print("Checking board…", flush=True)
                await check_board(page, base, jobs, artifacts)
                print("Checking prospection…", flush=True)
                await check_prospection(page, base, artifacts)
                print("Checking opportunities…", flush=True)
                await check_opportunities(page, base, artifacts)
                print("Checking preferences…", flush=True)
                await check_preferences(page, base, artifacts)
                print("Checking getting started…", flush=True)
                await check_start(page, base, artifacts)
                assert not errors, errors
                assert not bad_network, bad_network
                report = {"pages": ["board", "prospection", "opportunities", "preferences"], "widths": [390, 768, 1024, 1440, 1920, 2560, 3440], "edge_to_edge_shell": True, "local_font_loaded": True, "javascript_errors": errors, "network_errors": bad_network, "result": "passed"}
                (artifacts / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
                print("Browser OK: shared navigation, responsive layouts, filters, ratings/comments/applied, target/contact/action, profile/observation/event/export, preferences sections/catalogues/drafts/preview.")
                print(artifacts)
            except Exception:
                if page is not None:
                    await page.screenshot(path=str(artifacts / "failure.png"))
                raise
            finally:
                await browser.close()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

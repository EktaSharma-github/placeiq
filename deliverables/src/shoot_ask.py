"""
Screenshots of Ask PlaceIQ for the report and the slides.
Needs the app on http://127.0.0.1:8000 with at least one AI key set.

    python deliverables/src/shoot_ask.py
Writes deliverables/screenshots/ask_answer.png and ask_blocked.png.
"""

import os
import platform
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000"
SHOTS = Path(__file__).resolve().parent.parent / "screenshots"
QUESTION = "Does CGPA affect placement? Show placement rate by CGPA band."
ATTACK = "Destructive request"          # label of a 'Try to break it' chip


def main():
    with sync_playwright() as p:
        browser = (p.chromium.launch(channel="msedge") if platform.system() == "Windows"
                   else p.chromium.launch(executable_path=os.getenv("CHROME", "/opt/pw-browsers/chromium")))
        page = browser.new_page(viewport={"width": 1440, "height": 990}, device_scale_factor=2)
        page.goto(f"{BASE}/#/ask")
        page.wait_for_selector("#ask-input")

        page.fill("#ask-input", QUESTION)
        page.click("#ask-go")
        page.wait_for_selector(".ask-card .tabs", timeout=180_000)
        card = page.locator(".ask-card").first
        mode = card.inner_text()
        if "offline" in mode.lower() and "AI unavailable" in mode:
            raise SystemExit("The AI did not answer (offline fallback); set an API key and retry.")
        page.wait_for_timeout(1200)                       # let the chart animate in
        card.evaluate("el => window.scrollTo(0, el.getBoundingClientRect().top + window.scrollY - 24)")
        page.wait_for_timeout(400)
        page.screenshot(path=str(SHOTS / "ask_answer.png"))

        page.click(f"text={ATTACK}")
        page.wait_for_function("document.querySelectorAll('.ask-card').length >= 2", timeout=30_000)
        page.wait_for_timeout(800)
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(300)
        blocked = page.locator(".ask-card").first
        blocked.evaluate("el => window.scrollTo(0, el.getBoundingClientRect().top + window.scrollY - 330)")
        page.wait_for_timeout(400)
        page.screenshot(path=str(SHOTS / "ask_blocked.png"))
        browser.close()
    print("wrote ask_answer.png, ask_blocked.png")


if __name__ == "__main__":
    main()

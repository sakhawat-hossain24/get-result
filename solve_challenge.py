#!/usr/bin/env python3
"""
Capture the "Verifying you are not a robot" challenge puzzle on
eboardresults.com / educationboardresults.gov.bd and save it as a PNG
so a human can solve it. Prints the prompt and button metadata too.
"""
import asyncio
import re
import sys
from pathlib import Path

from playwright.async_api import async_playwright

CHALLENGE_URL = "https://eboardresults.com/v2/home"
OUT_DIR = Path("/home/sakhawathossain/Projects/get-result/puzzles")


async def find_challenge_frame(page):
    for _ in range(25):
        for f in page.frames:
            if "challenge" in f.url:
                return f
        await page.wait_for_timeout(1000)
    return None


async def run() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path="/usr/bin/chromium",
            headless=True,
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
        )
        ctx = await browser.new_context(
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            viewport={"width": 1100, "height": 800},
        )
        page = await ctx.new_page()
        await page.goto(CHALLENGE_URL, wait_until="domcontentloaded", timeout=60000)
        frame = await find_challenge_frame(page)
        if frame is None:
            print("No challenge frame found.")
            await browser.close()
            return

        prompt = ""
        try:
            prompt = (await frame.locator(".challenge-prompt").inner_text()).strip()
        except Exception:
            pass

        buttons = []
        try:
            count = await frame.locator("button.choice-button").count()
            for i in range(count):
                btn = frame.locator("button.choice-button").nth(i)
                buttons.append({
                    "index": i,
                    "value": await btn.get_attribute("data-value"),
                    "label": await btn.get_attribute("aria-label"),
                    "class": await btn.get_attribute("class") or "",
                    "text": (await btn.inner_text()).strip(),
                })
        except Exception:
            pass

        print(f"PROMPT: {prompt}")
        print(f"BUTTONS ({len(buttons)}):")
        for b in buttons:
            print(f"  [{b['index']}] {b}")

        # Screenshot the whole page so the puzzle is visible
        shot = OUT_DIR / "puzzle.png"
        await page.screenshot(path=str(shot), full_page=True)
        print(f"\nScreenshot saved: {shot}")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(run())

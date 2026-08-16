#!/usr/bin/env python3
"""
Human-in-the-loop scraper for educationboardresults.gov.bd / eboardresults.com

Runs a real Chromium via Playwright in a background thread. When the site's
"Verifying you are not a robot" challenge appears, the puzzle is screenshotted
and shown at http://127.0.0.1:8080. You click the correct answer in the browser,
and the scraper continues automatically.

Usage:
    python app.py [--exam ssc] [--year 2026] [--board dhaka] [--roll ...] [--reg ...]
"""
import argparse
import json
import os
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent
PUZZLE_DIR = BASE_DIR / "puzzles"
PUZZLE_DIR.mkdir(exist_ok=True)

HOST = "127.0.0.1"
PORT = 8080

START_URL = "https://eboardresults.com/v2/home"

# Shared state between HTTP server and Playwright controller
puzzle_q = queue.Queue()          # answers coming back from the web UI
puzzle_state = {
    "status": "starting",          # starting | awaiting_solve | solved | fetching | done | error
    "prompt": "",
    "buttons": [],
    "screenshot": "",
    "message": "",
    "result": None,
}
state_lock = threading.Lock()


def set_state(**kw):
    with state_lock:
        puzzle_state.update(kw)


def get_state():
    with state_lock:
        return json.dumps(puzzle_state)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            html = (BASE_DIR / "ui.html").read_text()
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/state":
            self._send(200, get_state().encode(), "application/json")
        elif self.path.startswith("/shot/"):
            name = self.path[len("/shot/"):].split("?")[0]
            safe = (PUZZLE_DIR / name).resolve()
            if safe.is_file() and safe.parent == PUZZLE_DIR.resolve():
                data = safe.read_bytes()
                self._send(200, data, "image/png")
            else:
                self._send(404, b"not found", "text/plain")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if self.path == "/answer":
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length) or b"{}")
            puzzle_q.put(payload)
            self._send(200, b'{"ok":true}', "application/json")
        else:
            self._send(404, b"not found", "text/plain")


# ---------------------------------------------------------------- Playwright

def find_challenge_frame(page):
    for _ in range(30):
        for f in page.frames:
            if "challenge" in f.url:
                return f
        time.sleep(1)
    return None


def describe_challenge(frame):
    prompt = ""
    try:
        prompt = frame.locator(".challenge-prompt").inner_text().strip()
    except Exception:
        pass
    buttons = []
    try:
        count = frame.locator("button.choice-button").count()
        for i in range(count):
            btn = frame.locator("button.choice-button").nth(i)
            buttons.append({
                "index": i,
                "value": btn.get_attribute("data-value"),
                "label": btn.get_attribute("aria-label"),
                "class": btn.get_attribute("class") or "",
                "text": btn.inner_text().strip(),
            })
    except Exception:
        pass
    return prompt, buttons


def click_challenge_answer(frame, payload):
    """Click the correct button (or coordinates) chosen by the human."""
    value = payload.get("value")
    index = payload.get("index")
    coords = payload.get("coords")

    if coords:
        try:
            frame.locator("body").click(position={"x": coords[0], "y": coords[1]}, force=True)
            return True
        except Exception as e:
            set_state(message=f"coord click failed: {e}")
            return False

    if index is not None:
        try:
            frame.locator("button.choice-button").nth(int(index)).click(force=True)
            return True
        except Exception as e:
            set_state(message=f"index click failed: {e}")

    if value is not None:
        try:
            frame.locator(f"button[data-value='{value}']").click(force=True)
            return True
        except Exception as e:
            set_state(message=f"value click failed: {e}")

    return False


def wait_for_challenge_solution(frame, page):
    """Loop: show puzzle -> wait for answer -> click -> check if solved."""
    for round_no in range(20):
        # re-read challenge each round (the site may rotate puzzles)
        prompt, buttons = describe_challenge(frame)
        shot = PUZZLE_DIR / "puzzle.png"
        try:
            frame.screenshot(path=str(shot))
        except Exception:
            page.screenshot(path=str(shot), full_page=True)

        set_state(
            status="awaiting_solve",
            prompt=prompt,
            buttons=buttons,
            screenshot=f"/shot/puzzle.png?t={int(time.time())}",
            message=f"Round {round_no + 1} — please solve the puzzle in your browser.",
        )
        try:
            payload = puzzle_q.get(timeout=300)
        except queue.Empty:
            set_state(status="error", message="Timed out waiting for you to solve.")
            return False

        clicked = click_challenge_answer(frame, payload)
        set_state(message="Answer sent, checking...")
        time.sleep(3)

        # check if challenge is gone (navigated away or frame detached)
        still_challenge = find_challenge_frame(page)
        if still_challenge is None:
            set_state(status="solved", message="Challenge solved! Moving on.")
            return True
        frame = still_challenge
    set_state(status="error", message="Could not get past the challenge after 20 tries.")
    return False


def controller():
    """Runs in a background thread; owns the browser."""
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path="/usr/bin/chromium",
                headless=True,
                args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
            )
            ctx = browser.new_context(
                user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                viewport={"width": 1100, "height": 800},
            )
            page = ctx.new_page()
            page.goto(START_URL, wait_until="domcontentloaded", timeout=60000)

            frame = find_challenge_frame(page)
            if frame is not None:
                ok = wait_for_challenge_solution(frame, page)
                if not ok:
                    browser.close()
                    return

            # Challenge passed — now we're on the result site
            set_state(status="fetching", message="Challenge passed. Loading result form...")
            page.wait_for_timeout(3000)
            shot = PUZZLE_DIR / "main.png"
            page.screenshot(path=str(shot), full_page=True)
            set_state(
                status="done",
                screenshot=f"/shot/main.png?t={int(time.time())}",
                message="Challenge passed. Now on the result site — next step: fill the result form.",
            )
            # keep browser alive so the user can look; wait for quit
            time.sleep(600)
            browser.close()
    except Exception as e:
        set_state(status="error", message=f"Controller error: {e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args()

    t = threading.Thread(target=controller, daemon=True)
    t.start()

    srv = ThreadingHTTPServer((HOST, args.port), Handler)
    print(f"Open http://{HOST}:{args.port} to solve the puzzle.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()

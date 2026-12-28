"""Screenshots of the web UI for pull requests. Uses generated demo data only.

    cd backend
    uv run --with playwright playwright install chromium-headless-shell   # once
    uv run --with playwright --with faker python ../scripts/screenshots.py

Starts its own backend and frontend on free ports with a temporary database, so it never
touches real logs or accounts.
"""
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import closing, contextmanager
from pathlib import Path

from playwright.sync_api import sync_playwright

from logsleuth import accounts

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs/screenshots/phase-2"
EMAIL, PASSWORD = "owner@example.com", secrets.token_urlsafe(16)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def create_owner(tmp: Path) -> None:
    with closing(accounts.connect(tmp / "accounts.db")) as con:
        accounts.create_owner(con, EMAIL, PASSWORD)
        con.execute("INSERT INTO memberships SELECT user_id, 'shop', 'admin' FROM users")


@contextmanager
def running(tmp: Path):
    """Generate and ingest demo logs, then serve them. Yields the address of the web UI."""
    env = os.environ | {"LOGSLEUTH_DB": str(tmp / "demo.duckdb"),
                        "LOGSLEUTH_ACCOUNTS_DB": str(tmp / "accounts.db"),
                        "LOGSLEUTH_HMAC_KEY": secrets.token_hex(32)}
    python = [sys.executable]
    subprocess.run([*python, ROOT / "demo/generate_logs.py", "--incident", "bad_config",
                    "--noise", "0.1", "--out", tmp / "logs"], check=True, capture_output=True)
    for command in (["ingest", tmp / "logs"], ["create-project", "shop"],
                    ["ingest", tmp / "logs/platform.jsonl", "--project", "shop"]):
        subprocess.run([*python, "-c", "from logsleuth.cli import app; app()", *command],
                       check=True, env=env, capture_output=True)
    backend, frontend = free_port(), free_port()
    env["LOGSLEUTH_API"] = f"http://127.0.0.1:{backend}"  # read by vite.config.ts
    servers = [
        subprocess.Popen([*python, "-m", "uvicorn", "logsleuth.api:app", "--port", str(backend),
                          "--log-level", "warning"], env=env),
        subprocess.Popen(["node", "node_modules/vite/bin/vite.js", "--port", str(frontend),
                          "--strictPort", "--logLevel", "error"], cwd=ROOT / "frontend", env=env)]
    try:
        url = f"http://localhost:{frontend}"
        for _ in range(100):
            try:
                urllib.request.urlopen(f"{url}/api/health", timeout=1)
                break
            except OSError:
                if any(server.poll() is not None for server in servers):
                    sys.exit("A server stopped, see the error above. Vite runs only once per "
                             "project, so stop `npm run dev` first.")
                time.sleep(0.2)
        else:
            sys.exit("The servers did not start in time.")
        yield url
    finally:
        for server in servers:
            server.terminate()
            server.wait()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with (tempfile.TemporaryDirectory() as d, running(Path(d)) as url,
          sync_playwright() as p, p.chromium.launch() as browser):
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        def shot(name: str) -> None:
            page.wait_for_load_state("networkidle")
            page.screenshot(path=OUT / f"{name}.png")
            print(f"saved {name}.png")

        page.goto(url)
        page.get_by_text("There is no account yet").wait_for()
        shot("first-account")
        create_owner(Path(d))
        page.get_by_role("button", name="Check again").click()
        page.get_by_label("Email").fill(EMAIL)
        shot("login")
        page.get_by_label("Password").fill(PASSWORD)
        page.get_by_role("button", name="Sign in").click()
        page.get_by_text(re.compile("PAYMENT_API_KEY")).first.wait_for()
        shot("issues-signed-in")
        page.get_by_label("Project").select_option("shop")
        page.get_by_text("Stock sync lag").first.wait_for()
        shot("project-switcher")


if __name__ == "__main__":
    main()

"""Screenshot GUI pages on the made-up projects, into a folder with an index.

For reviewing a change without a tunnel: the folder is a small static site, one
full-height image per page and scenario, that can be opened or published
anywhere. It holds nothing real (see ``dev_demo.py``).

Needs Playwright and its Chromium, which duckbrain does not depend on. Run it
with any Python that has them; the GUI itself is started by ``dev.sh`` in
duckbrain's own environment::

    python scripts/dev_shots.py OUT --pages setup
    python scripts/dev_shots.py OUT --pages setup status --scenarios ready board
"""

from __future__ import annotations

import argparse
import html
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

REPO = Path(__file__).resolve().parent.parent
#: Which scenarios show something different, by page. Others use DEFAULT.
SCENARIOS = {
    "setup": [
        "new-user",
        "new-project",
        "broken-preset",
        "ready",
    ],
    "pipeline": ["ready", "board", "unstated", "problems", "external"],
    "status": ["ready", "board", "external", "unstated"],
    "qc-overview": ["qc"],
    "qc-inspect": ["qc"],
}
DEFAULT = ["ready"]
PAGES = (
    "pipeline setup status ingestion conversion project preprocessing qc-overview qc-inspect guide"
).split()

STYLE = """
:root{color-scheme:light dark;--bg:light-dark(#fff,#1a1a19);--ink:light-dark(#16171d,#ededea);
--line:light-dark(#d8d8d4,#454542)}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:1240px;margin:auto;padding:24px 16px 64px}
h1{font-size:32px;line-height:1.1;margin:0 0 8px}h2{font-size:22px;margin:48px 0 4px}
p{margin:0 0 12px;max-width:70ch}
nav{display:flex;flex-wrap:wrap;gap:4px 20px;margin-top:16px}
a{color:inherit;display:inline-block;padding:10px 0}
img{display:block;width:100%;height:auto;border:1px solid var(--line)}
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _settle(page: Page) -> None:
    """Wait until Streamlit has drawn the app and finished running the page."""
    page.wait_for_selector(
        "[data-testid=stTopNavLink], [data-testid=stTopNavSection]", timeout=60_000
    )
    page.wait_for_timeout(400)
    page.wait_for_function(
        "() => !document.querySelector('[data-testid=stStatusWidget]')", timeout=60_000
    )
    page.wait_for_timeout(400)


def _full_height(page: Page, width: int) -> None:
    """Grow the window to the page. Streamlit scrolls an inner box, so
    Playwright's own full-page option captures only the first screen."""
    for _ in range(3):  # content laid out in a taller window can grow again
        need = page.evaluate("() => document.querySelector('[data-testid=stMain]').scrollHeight")
        if need <= page.viewport_size["height"]:
            return
        page.set_viewport_size({"width": width, "height": min(need, 8000)})
        page.wait_for_timeout(500)


def _start(scenario: str, root: Path, port: int) -> tuple[subprocess.Popen[Any], str]:
    env = {**os.environ, "DUCKBRAIN_DEV_DIR": str(root), "DUCKBRAIN_PORT": str(port)}
    log = (root.parent / f"{scenario}.log").open("w")
    server = subprocess.Popen(
        ["bash", str(REPO / "scripts/dev.sh"), scenario], env=env, stdout=log, stderr=log
    )
    for _ in range(120):
        if server.poll() is not None:
            break
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return server, (root / "token").read_text().strip()
        time.sleep(0.5)
    server.kill()
    raise SystemExit(f"the {scenario} server did not start:\n{Path(log.name).read_text()}")


def _index(shots: list[dict[str, Any]], abouts: dict[str, str], version: str) -> str:
    title = "duckbrain screens"
    parts, links = [], []
    for shot in shots:
        name, page = shot["scenario"], shot["page"]
        anchor = f"{page}-{name}"
        label = html.escape(f"{page}: {name}")
        links.append(f'<a href="#{anchor}">{label}</a>')
        parts.append(
            f'<section id="{anchor}"><h2>{label}</h2><p>{html.escape(abouts.get(name, ""))}</p>'
            f'<img src="{shot["file"]}" width="{shot["width"]}" height="{shot["height"]}" '
            f'alt="Screenshot of the {label} screen"></section>'
        )
    return (
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>'
        '<meta name="claude:search" content="Full-height screenshots of the duckbrain GUI on '
        'made-up projects, one per screen and starting state, for reviewing a design change.">'
        '<meta name="viewport" content="width=device-width">'
        f"<style>{STYLE}</style></head><body><main><h1>{title}</h1>"
        f"<p>Code {html.escape(version)}. Every project shown is made up.</p>"
        f"<nav>{''.join(links)}</nav>{''.join(parts)}</main></body></html>\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--pages", nargs="+", choices=PAGES, default=list(PAGES))
    parser.add_argument("--scenarios", nargs="+", help="instead of each page's own list")
    parser.add_argument("--width", type=int, default=1280)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    listing = subprocess.run(
        ["bash", str(REPO / "scripts/dev.sh"), "--list"], capture_output=True, text=True, check=True
    )
    abouts = dict(re.split(r"\s+", line, maxsplit=1) for line in listing.stdout.splitlines())
    wanted: dict[str, list[str]] = {}
    for page in args.pages:
        for scenario in args.scenarios or SCENARIOS.get(page, DEFAULT):
            wanted.setdefault(scenario, []).append(page)

    shots, broken = [], []
    with tempfile.TemporaryDirectory(prefix="duckbrain-shots-") as tmp, sync_playwright() as p:
        browser = p.chromium.launch()
        for scenario, pages in wanted.items():
            server, token = _start(scenario, Path(tmp) / "demo", port := _free_port())
            base = f"http://127.0.0.1:{port}/"
            try:
                tab = browser.new_page(viewport={"width": args.width, "height": 900})
                tab.goto(f"{base}?token={token}")
                _settle(tab)
                # The landing page answers at the bare address and nowhere else.
                no_project = ("new-user", "new-project", "broken-preset")
                landing = "setup" if scenario in no_project else "pipeline"
                for name in pages:
                    tab.set_viewport_size({"width": args.width, "height": 900})
                    tab.goto(base if name == landing else base + name)
                    _settle(tab)
                    _full_height(tab, args.width)
                    file = f"{name}-{scenario}.png"
                    tab.screenshot(path=str(args.out / file))
                    size = tab.viewport_size
                    shots.append({"page": name, "scenario": scenario, "file": file, **size})
                    if tab.locator("[data-testid=stException]").count():
                        broken.append(file)
                    print(file, f"{size['width']}x{size['height']}", flush=True)
                tab.close()
            finally:
                server.terminate()
                server.wait()
        browser.close()

    shots.sort(key=lambda s: args.pages.index(s["page"]))
    version = subprocess.run(
        ["git", "-C", str(REPO), "describe", "--tags", "--always", "--dirty"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    (args.out / "index.html").write_text(_index(shots, abouts, version))
    if broken:
        sys.exit("a traceback is showing in: " + ", ".join(broken))


if __name__ == "__main__":
    main()

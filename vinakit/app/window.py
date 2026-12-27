"""
The desktop window.

The app is a local HTTP server plus a native webview pointed at it. That
shape was chosen over a pure-Python GUI toolkit for one reason: the parts of
this app that matter most to look at -- an interactive 3D pocket, an
annotated 2D diagram, a sortable screening table -- are things the web
platform does well and Tk/Qt do laboriously.

The server is bound to the loopback interface on a port chosen at startup,
and nothing about it is exposed to the network. ``--host`` exists for the
case where someone deliberately wants to reach the API from elsewhere; it
is not the default and the code says so when it is used.

Startup order matters. The window is only created once the server answers
its health endpoint, because a webview that loads before the server is up
shows a connection error and does not retry, which looks exactly like a
broken install.
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from ..logging_setup import get_logger

log = get_logger("app.window")

#: How long to wait for the API to come up before giving up on the window.
STARTUP_TIMEOUT = 40.0

WINDOW_TITLE = "vinakit"
MIN_WIDTH, MIN_HEIGHT = 1100, 720


def free_port(host: str = "127.0.0.1", preferred: int = 8731) -> int:
    """The preferred port if it is free, otherwise one the OS picks.

    A fixed port is convenient -- bookmarks and the dev proxy both rely on
    it -- but a second copy of the app, or anything else already using it,
    must not make startup fail.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, preferred))
            return preferred
        except OSError:
            pass

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((host, 0))
        return int(probe.getsockname()[1])


def wait_for_server(url: str, timeout: float = STARTUP_TIMEOUT) -> bool:
    """Poll the health endpoint until it answers."""
    import urllib.error
    import urllib.request

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=2) as response:
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(0.2)
    return False


def _serve_in_background(workspace: Optional[Path], host: str, port: int) -> threading.Thread:
    from . import server as app_server

    def run() -> None:
        import uvicorn

        uvicorn.run(
            app_server.create_app(workspace),
            host=host,
            port=port,
            log_level="warning",
        )

    thread = threading.Thread(target=run, daemon=True, name="vinakit-api")
    thread.start()
    return thread


def launch(
    workspace: Optional[Path] = None,
    host: str = "127.0.0.1",
    port: int = 8731,
    open_browser: bool = False,
) -> int:
    """Start the server and show the app."""
    port = free_port(host, port)
    url = f"http://{host}:{port}"

    if host not in {"127.0.0.1", "localhost"}:
        log.warning(
            "binding the API to %s exposes it beyond this machine. Anyone "
            "who can reach that address can start runs and read every file "
            "in the workspace.",
            host,
        )

    _serve_in_background(workspace, host, port)

    if not wait_for_server(url):
        print(
            f"The vinakit API did not start within {STARTUP_TIMEOUT:.0f}s.\n"
            "Run `vinakit app --server-only` to see the server's own error "
            "output.",
            file=sys.stderr,
        )
        return 1

    if open_browser:
        import webbrowser

        print(f"vinakit is running at {url}")
        webbrowser.open(url)
        return _idle()

    try:
        import webview  # type: ignore
    except ImportError:
        print(
            "pywebview is not installed, so no native window can be opened.\n"
            f"vinakit is running at {url} -- open that in a browser, or\n"
            "install the window support with:\n"
            "    python -m pip install pywebview\n",
            file=sys.stderr,
        )
        return _idle()

    webview.create_window(
        WINDOW_TITLE,
        url,
        width=1440,
        height=900,
        min_size=(MIN_WIDTH, MIN_HEIGHT),
        # The UI draws its own dark surface; matching it here stops a white
        # flash while the first paint happens.
        # A neutral near-black, matching the viewer canvas. The old value was
        # the saturated navy the interface itself dropped, so the window
        # flashed a colour that appears nowhere in the app any more.
        background_color="#16181c",
        text_select=True,
    )
    # gui=None lets pywebview choose per platform: WebKit on macOS, EdgeHTML
    # or Chromium on Windows. Naming one explicitly is what breaks on the
    # machines that have the other.
    webview.start(debug=bool(os.environ.get("VINAKIT_DEBUG")))
    return 0


def _idle() -> int:
    """Keep the process alive while the server serves."""
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0

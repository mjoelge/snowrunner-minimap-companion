"""Windows launcher for the packaged app: starts the bridge and opens the map in the default browser.

Any arguments are passed to `trailnav serve` (e.g. --lan for phone access on a trusted home Wi-Fi).
--no-browser skips opening the browser.
"""
import sys
import threading
import time
import urllib.request
import webbrowser

from trailnav.__main__ import main

PORT = 8765


def open_when_ready(port: int):
    url = f"http://127.0.0.1:{port}/"
    for _ in range(120):
        try:
            urllib.request.urlopen(url + "api/v1/health", timeout=1)
            webbrowser.open(url)
            return
        except OSError:
            time.sleep(0.5)


if __name__ == "__main__":
    args = sys.argv[1:]
    port = PORT
    if "--port" in args and args.index("--port") + 1 < len(args):
        port = int(args[args.index("--port") + 1])
    if "--no-browser" in args:
        args.remove("--no-browser")
    else:
        threading.Thread(target=open_when_ready, args=(port,), daemon=True).start()
    print("Snowrunner Minimap Companion - close this window to stop it.\n", flush=True)
    main(["serve", *args])

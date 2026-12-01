"""Launcher for the packaged app: starts the bridge and opens the map in the default browser.

Any arguments are passed to `trailnav serve` (e.g. --lan for phone access on a trusted home Wi-Fi).
--no-browser skips opening the browser.
"""
import argparse
import errno
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

from trailnav.__main__ import main

import updates

PORT = 8765


def select_port(host: str, port: int | None) -> int:
    """Check the requested port or find a free one when the default is busy."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family) as listener:
        try:
            listener.bind((host, PORT if port is None else port))
        except OSError as error:
            if port is not None or error.errno not in (errno.EADDRINUSE, 10048):
                raise
            listener.bind((host, 0))
        return listener.getsockname()[1]


def open_when_ready(port: int):
    url = f"http://127.0.0.1:{port}/"
    for _ in range(120):
        try:
            with urllib.request.urlopen(url + "api/v1/health", timeout=1):
                break
        except OSError:
            time.sleep(0.5)
    else:
        return

    try:
        if sys.platform.startswith("linux"):
            # KDE and other desktop launchers need the system's libraries.
            subprocess.run(["xdg-open", url], env=updates.child_env(), check=True)
        elif not webbrowser.open(url):
            print(f"Open {url} in your browser.", flush=True)
    except (OSError, subprocess.CalledProcessError):
        print(f"Open {url} in your browser.", flush=True)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["coop-check"]:
        main(args)
        if sys.stdin and sys.stdin.isatty():
            input("\nPress Enter to close.")
        sys.exit(0)
    auto_update = "--auto-update" in args
    if auto_update:
        args.remove("--auto-update")
    if getattr(sys, "frozen", False) and sys.platform == "win32":
        # Give external programs their own DLL search path.
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    if "--no-update-check" in args:
        args.remove("--no-update-check")
    elif auto_update:
        if updates.check(True, args):
            sys.exit(0)
    else:
        threading.Thread(target=updates.check, args=(False, args), daemon=True).start()
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--port", type=int)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--lan", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    options, _ = parser.parse_known_args(args)
    if options.no_browser:
        args.remove("--no-browser")
    if "--help" in args or "-h" in args:
        main(["serve", *args])
        sys.exit(0)

    try:
        port = select_port("0.0.0.0" if options.lan else options.host, options.port)
    except OSError as error:
        sys.exit(f"Could not open the bridge port: {error}. Choose another port with --port.")
    if options.port is None and port != PORT:
        print(f"Port {PORT} is in use. Starting TrailNav at http://127.0.0.1:{port}/", flush=True)
    if not options.no_browser:
        threading.Thread(target=open_when_ready, args=(port,), daemon=True).start()
    print("Snowrunner Minimap Companion - close this window to stop it.\n", flush=True)
    main(["serve", *args, "--port", str(port)])

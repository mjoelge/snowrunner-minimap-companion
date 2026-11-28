"""TrailNav PC minimap: a thin always-on-top window hosting the shared web client (?overlay=1).

Runs as a separate process (needs PySide6 with QtWebEngine; on Fedora/Nobara: python3-pyside6).
It only talks to the local bridge over loopback and never touches the game.

  python3 desktop/trailnav_overlay.py [--port 8765]

Default mode is click-through (mouse goes to the game) and never takes keyboard focus.
Use the tray icon to enter Edit mode (drag the title strip to move, drag the grip to resize),
change size/opacity/corner, hide/show, or quit. Settings persist in ~/.config/trailnav/overlay.json.
Wayland note: compositors do not let clients place windows or force "always on top", so on Linux we
run through XWayland (QT_QPA_PLATFORM=xcb), which KWin honours for keep-above.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request

if sys.platform.startswith("linux") and os.environ.get("WAYLAND_DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, QUrl                      # noqa: E402
from PySide6.QtGui import QAction, QColor, QCursor, QGuiApplication, QIcon, QPainter, QPixmap  # noqa: E402
from PySide6.QtWebEngineCore import QWebEnginePage                    # noqa: E402
from PySide6.QtWebEngineWidgets import QWebEngineView                 # noqa: E402
from PySide6.QtWidgets import (QApplication, QLabel, QMenu, QSizeGrip, QSystemTrayIcon,  # noqa: E402
                               QVBoxLayout, QWidget)

CFG = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "trailnav", "overlay.json")
DEFAULTS = {"size": 320, "opacity": 0.9, "corner": "top-right", "margin": 24, "visible": True, "screen": 0,
            "x": None, "y": None, "overFullscreen": True}
XCB = os.environ.get("QT_QPA_PLATFORM") == "xcb"


def load_cfg() -> dict:
    try:
        with open(CFG) as f:
            return {**DEFAULTS, **json.load(f)}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_cfg(c: dict):
    os.makedirs(os.path.dirname(CFG), exist_ok=True)
    tmp = CFG + ".tmp"
    with open(tmp, "w") as f:
        json.dump(c, f, indent=1)
    os.replace(tmp, CFG)


def tray_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#2f9bff"))
    p.setPen(Qt.NoPen)
    from PySide6.QtGui import QPolygon
    p.drawPolygon(QPolygon([QPoint(32, 4), QPoint(58, 60), QPoint(32, 46), QPoint(6, 60)]))
    p.end()
    return QIcon(pm)


class Overlay(QWidget):
    def __init__(self, url: str, cfg: dict):
        super().__init__(None)
        self.cfg = cfg
        self.edit = False
        self.setWindowTitle("TrailNav minimap")
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.strip = QLabel("  TrailNav — drag to move · tray menu → Done editing")
        self.strip.setStyleSheet("background:#2f9bff;color:white;font:600 12px sans-serif;padding:4px;")
        self.strip.hide()
        lay.addWidget(self.strip)
        self.view = QWebEngineView(self)
        self.view.page().setBackgroundColor(QColor("#1b2128"))
        self.view.setUrl(QUrl(url))
        lay.addWidget(self.view)
        self.grip = QSizeGrip(self)
        self.grip.setFixedSize(18, 18)
        self.grip.hide()
        self._drag: QPoint | None = None
        self.apply_flags()
        self.place()
        self.setWindowOpacity(cfg["opacity"])

    # -------------------------------------------------------------- window behaviour
    def apply_flags(self):
        f = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        if not self.edit:
            f |= Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus
            if XCB and self.cfg.get("overFullscreen", True):
                # override-redirect: the window manager does not stack it under fullscreen windows
                # (KWin keeps active fullscreen windows above "keep above"). Click-through stays on.
                f |= Qt.X11BypassWindowManagerHint
        vis = self.isVisible()
        self.setWindowFlags(f)
        if vis:
            self.show()

    def screen_geo(self) -> QRect:
        screens = QGuiApplication.screens()
        s = screens[min(self.cfg["screen"], len(screens) - 1)]
        return s.availableGeometry()

    def place(self):
        sz = int(self.cfg["size"])
        self.resize(sz, sz)
        if self.cfg.get("x") is not None:
            self.move(int(self.cfg["x"]), int(self.cfg["y"]))
            return
        g, m = self.screen_geo(), int(self.cfg["margin"])
        x = g.left() + m if "left" in self.cfg["corner"] else g.right() - sz - m
        y = g.top() + m if "top" in self.cfg["corner"] else g.bottom() - sz - m
        self.move(x, y)

    def set_edit(self, on: bool):
        self.edit = on
        self.strip.setVisible(on)
        self.grip.setVisible(on)
        self.apply_flags()
        if not on:
            self.cfg.update(x=self.x(), y=self.y(), size=max(self.width(), 120))
            save_cfg(self.cfg)

    def resizeEvent(self, e):
        self.grip.move(self.width() - self.grip.width(), self.height() - self.grip.height())
        super().resizeEvent(e)

    # drag by the strip in edit mode
    def mousePressEvent(self, e):
        if self.edit and self.strip.geometry().contains(e.position().toPoint()):
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):
        self._drag = None


class Bridge:
    """Tiny loopback client: the bridge is the source of truth for visibility/size (phone can change it)."""

    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"

    def get(self) -> dict | None:
        try:
            with urllib.request.urlopen(self.base + "/api/v1/display?host=1", timeout=0.4) as r:
                return json.load(r)
        except Exception:
            return None

    def patch(self, pc: dict):
        req = urllib.request.Request(self.base + "/api/v1/display", method="PATCH",
                                     data=json.dumps({"pcMinimap": pc}).encode(),
                                     headers={"Content-Type": "application/json", "Origin": self.base})
        try:
            urllib.request.urlopen(req, timeout=0.6).close()
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    cfg = load_cfg()
    w = Overlay(f"http://127.0.0.1:{a.port}/?overlay=1", cfg)
    if cfg["visible"]:
        w.show()

    tray = QSystemTrayIcon(tray_icon())
    tray.setToolTip("TrailNav minimap")
    menu = QMenu()

    bridge = Bridge(a.port)

    def toggle_visible():
        cfg["visible"] = not w.isVisible()
        w.setVisible(cfg["visible"])
        save_cfg(cfg)
        bridge.patch({"visible": cfg["visible"]})

    def set_size(px):
        cfg["size"] = px
        save_cfg(cfg)
        w.place()
        bridge.patch({"size": px})

    last_rev = [None]

    def sync():
        d = bridge.get()                       # also the heartbeat the phone sees as "running"
        if not d or d["revision"] == last_rev[0]:
            return
        first = last_rev[0] is None
        last_rev[0] = d["revision"]
        pc = d["pcMinimap"]
        if first and d["revision"] == 0:
            return                             # bridge has no settings yet: keep the local ones
        if pc["visible"] != w.isVisible():
            w.setVisible(pc["visible"])
            cfg["visible"] = pc["visible"]
            save_cfg(cfg)
        if pc["size"] != cfg["size"] and not w.edit:
            cfg["size"] = pc["size"]
            save_cfg(cfg)
            w.place()
    timer = QTimer()
    timer.timeout.connect(sync)
    timer.start(500)

    def set_corner(c):
        cfg.update(corner=c, x=None, y=None)
        save_cfg(cfg)
        w.place()

    def set_opacity(o):
        cfg["opacity"] = o
        save_cfg(cfg)
        w.setWindowOpacity(o)

    act_vis = QAction("Show / hide minimap", menu, triggered=toggle_visible)
    act_edit = QAction("Edit mode (move / resize)", menu, checkable=True)
    act_edit.toggled.connect(w.set_edit)
    menu.addAction(act_vis)
    menu.addAction(act_edit)
    sm = menu.addMenu("Size")
    for px in (220, 320, 400, 520):
        sm.addAction(QAction(f"{px} px", sm, triggered=lambda _=False, p=px: set_size(p)))
    cm = menu.addMenu("Corner")
    for c in ("top-left", "top-right", "bottom-left", "bottom-right"):
        cm.addAction(QAction(c, cm, triggered=lambda _=False, c=c: set_corner(c)))
    om = menu.addMenu("Opacity")
    for o in (1.0, 0.9, 0.75, 0.6):
        om.addAction(QAction(f"{int(o * 100)} %", om, triggered=lambda _=False, o=o: set_opacity(o)))
    act_fs = QAction("Draw over fullscreen games", menu, checkable=True)
    act_fs.setChecked(cfg.get("overFullscreen", True))

    def set_fs(on):
        cfg["overFullscreen"] = on
        save_cfg(cfg)
        w.apply_flags()
        w.place()
    act_fs.toggled.connect(set_fs)
    menu.addAction(act_fs)
    menu.addAction(QAction("Reload", menu, triggered=lambda: w.view.reload()))
    menu.addSeparator()
    menu.addAction(QAction("Quit minimap", menu, triggered=app.quit))
    tray.setContextMenu(menu)
    tray.activated.connect(lambda r: toggle_visible() if r == QSystemTrayIcon.Trigger else None)
    tray.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

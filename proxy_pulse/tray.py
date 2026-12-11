"""System tray integration using pystray and Pillow."""

from __future__ import annotations

import threading
from typing import Callable

import pystray
from PIL import Image, ImageDraw


def make_status_icon(color: str) -> Image.Image:
    """Create a crisp 64x64 tray icon with a colored status indicator."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Outer dark badge
    draw.ellipse((4, 4, 60, 60), fill="#0f172a", outline="#334155", width=3)
    # Pulse ring
    draw.ellipse((14, 14, 50, 50), outline=color, width=4)
    # Center dot
    draw.ellipse((24, 24, 40, 40), fill=color)
    return img


class TrayController:
    """Manages the Windows system tray icon and context menu."""

    def __init__(
        self,
        on_show: Callable[[], None],
        on_probe_now: Callable[[], None],
        on_copy_relay: Callable[[], None],
        on_exit: Callable[[], None],
    ) -> None:
        self._on_show = on_show
        self._on_probe_now = on_probe_now
        self._on_copy_relay = on_copy_relay
        self._on_exit = on_exit
        self._icon: pystray.Icon | None = None
        self._last_color = "#64748b"

    def start(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("显示主界面", lambda _icon, _item: self._on_show(), default=True),
            pystray.MenuItem("立即探测延迟", lambda _icon, _item: self._on_probe_now()),
            pystray.MenuItem("复制本地代理地址", lambda _icon, _item: self._on_copy_relay()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出 ProxyPulse", lambda _icon, _item: self._on_exit()),
        )
        self._icon = pystray.Icon(
            "ProxyPulse",
            make_status_icon(self._last_color),
            "ProxyPulse - 初始化中...",
            menu,
        )
        threading.Thread(target=self._icon.run, name="tray-icon", daemon=True).start()

    def update(self, color: str, tooltip: str) -> None:
        if self._icon is None:
            return
        if color != self._last_color:
            self._last_color = color
            self._icon.icon = make_status_icon(color)
        # Windows tray tooltip max length is 127 chars
        self._icon.title = tooltip[:120]

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None

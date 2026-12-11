"""Entry point for ProxyPulse."""

from __future__ import annotations

import argparse

from proxy_pulse.config import AppConfig
from proxy_pulse.ui import ProxyPulseApp


def main() -> None:
    parser = argparse.ArgumentParser(description="ProxyPulse - SOCKS5/VPN Monitor")
    parser.add_argument(
        "--minimized", action="store_true", help="Start hidden in the system tray"
    )
    args = parser.parse_args()

    cfg = AppConfig.load()
    app = ProxyPulseApp(cfg, start_minimized=args.minimized)
    app.run()


if __name__ == "__main__":
    main()

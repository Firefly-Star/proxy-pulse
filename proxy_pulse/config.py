"""Configuration management for ProxyPulse."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"
EXAMPLE_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.example.json"


@dataclass
class UpstreamConfig:
    host: str = "127.0.0.1"
    port: int = 1080
    username: str = ""
    password: str = ""

    def to_compact_str(self) -> str:
        if self.username or self.password:
            return f"{self.host}:{self.port}:{self.username}:{self.password}"
        return f"{self.host}:{self.port}"

    @classmethod
    def from_compact_str(cls, raw: str) -> "UpstreamConfig":
        parts = raw.strip().split(":")
        if len(parts) < 2:
            raise ValueError("格式应为 host:port 或 host:port:username:password")
        host = parts[0].strip()
        port = int(parts[1].strip())
        if not (1 <= port <= 65535):
            raise ValueError("端口号必须在 1-65535 之间")
        username = parts[2].strip() if len(parts) >= 3 else ""
        password = ":".join(parts[3:]).strip() if len(parts) >= 4 else ""
        return cls(host=host, port=port, username=username, password=password)


@dataclass
class LocalRelayConfig:
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 10808


@dataclass
class ProbeConfig:
    interval_sec: float = 2.0
    timeout_sec: float = 5.0
    target_host: str = "www.gstatic.com"
    target_port: int = 80
    target_path: str = "/generate_204"


@dataclass
class AppConfig:
    upstream: UpstreamConfig = field(default_factory=UpstreamConfig)
    local_relay: LocalRelayConfig = field(default_factory=LocalRelayConfig)
    probe: ProbeConfig = field(default_factory=ProbeConfig)
    history_points: int = 120
    minimize_to_tray_on_close: bool = True

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        cfg_path = path or DEFAULT_CONFIG_PATH
        source = cfg_path if cfg_path.exists() else EXAMPLE_CONFIG_PATH
        if not source.exists():
            return cls()
        with source.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return cls(
            upstream=UpstreamConfig(**data.get("upstream", {})),
            local_relay=LocalRelayConfig(**data.get("local_relay", {})),
            probe=ProbeConfig(**data.get("probe", {})),
            history_points=int(data.get("history_points", 120)),
            minimize_to_tray_on_close=bool(data.get("minimize_to_tray_on_close", True)),
        )

    def save(self, path: Path | None = None) -> None:
        cfg_path = path or DEFAULT_CONFIG_PATH
        with cfg_path.open("w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2, ensure_ascii=False)

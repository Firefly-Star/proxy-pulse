"""Lightweight local SOCKS5 + HTTP proxy relay with real-time traffic metering."""

from __future__ import annotations

import asyncio
import struct
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from .config import LocalRelayConfig, UpstreamConfig
from .probe import encode_socks5_addr


@dataclass
class TrafficSnapshot:
    timestamp: float
    rx_bps: float
    tx_bps: float
    total_rx: int
    total_tx: int
    active_conns: int


class TrafficCounter:
    """Thread-safe byte and connection counter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.total_rx = 0
        self.total_tx = 0
        self.active_conns = 0
        self._last_rx = 0
        self._last_tx = 0
        self._last_ts = time.monotonic()

    def add_rx(self, n: int) -> None:
        with self._lock:
            self.total_rx += n

    def add_tx(self, n: int) -> None:
        with self._lock:
            self.total_tx += n

    def conn_enter(self) -> None:
        with self._lock:
            self.active_conns += 1

    def conn_exit(self) -> None:
        with self._lock:
            self.active_conns = max(0, self.active_conns - 1)

    def sample(self) -> TrafficSnapshot:
        now_m = time.monotonic()
        now_w = time.time()
        with self._lock:
            dt = max(0.05, now_m - self._last_ts)
            rx_bps = (self.total_rx - self._last_rx) / dt
            tx_bps = (self.total_tx - self._last_tx) / dt
            self._last_rx = self.total_rx
            self._last_tx = self.total_tx
            self._last_ts = now_m
            return TrafficSnapshot(
                timestamp=now_w,
                rx_bps=rx_bps,
                tx_bps=tx_bps,
                total_rx=self.total_rx,
                total_tx=self.total_tx,
                active_conns=self.active_conns,
            )


class ProxyRelayServer:
    """Background asyncio server accepting local SOCKS5 & HTTP CONNECT and relaying upstream."""

    def __init__(self, upstream: UpstreamConfig, relay_cfg: LocalRelayConfig) -> None:
        self.upstream = upstream
        self.relay_cfg = relay_cfg
        self.counter = TrafficCounter()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._server: asyncio.AbstractServer | None = None
        self._ready = threading.Event()
        self.last_error: str = ""

    def update_upstream(self, upstream: UpstreamConfig) -> None:
        self.upstream = upstream

    def start(self) -> None:
        if not self.relay_cfg.enabled:
            return
        if self._thread and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_loop, name="proxy-relay", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def stop(self) -> None:
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._shutdown)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _shutdown(self) -> None:
        if self._server is not None:
            self._server.close()
        if self._loop is not None:
            self._loop.stop()

    def _run_loop(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._server = self._loop.run_until_complete(
                asyncio.start_server(
                    self._handle_client,
                    self.relay_cfg.host,
                    self.relay_cfg.port,
                )
            )
            self.last_error = ""
        except Exception as exc:
            self.last_error = str(exc)
            self._ready.set()
            return
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            if self._server is not None:
                self._server.close()
                self._loop.run_until_complete(self._server.wait_closed())
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            if pending:
                self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self._loop.close()

    async def _connect_upstream(self, target_host: str, target_port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        up = self.upstream
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(up.host, up.port), timeout=8.0
        )
        try:
            if up.username or up.password:
                writer.write(b"\x05\x02\x00\x02")
            else:
                writer.write(b"\x05\x01\x00")
            await writer.drain()

            ver, method = await reader.readexactly(2)
            if ver != 5:
                raise ValueError(f"Invalid upstream SOCKS version: {ver}")
            if method == 0x02:
                u = up.username.encode("utf-8")
                p = up.password.encode("utf-8")
                writer.write(bytes([1, len(u)]) + u + bytes([len(p)]) + p)
                await writer.drain()
                _, status = await reader.readexactly(2)
                if status != 0:
                    raise PermissionError("Upstream SOCKS5 authentication failed")
            elif method != 0x00:
                raise PermissionError(f"Upstream SOCKS5 unsupported method: {method}")

            addr_payload = encode_socks5_addr(target_host, target_port)
            writer.write(b"\x05\x01\x00" + addr_payload)
            await writer.drain()

            rep_hdr = await reader.readexactly(4)
            if rep_hdr[0] != 5 or rep_hdr[1] != 0:
                raise ConnectionError(f"Upstream CONNECT failed (rep={rep_hdr[1]})")
            atyp = rep_hdr[3]
            if atyp == 1:
                await reader.readexactly(6)
            elif atyp == 4:
                await reader.readexactly(18)
            elif atyp == 3:
                ln = (await reader.readexactly(1))[0]
                await reader.readexactly(ln + 2)
            return reader, writer
        except Exception:
            writer.close()
            raise

    async def _pipe(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        on_bytes,
    ) -> None:
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                on_bytes(len(data))
                writer.write(data)
                await writer.drain()
        except (asyncio.CancelledError, ConnectionError, OSError):
            pass
        finally:
            try:
                writer.close()
            except OSError:
                pass

    async def _handle_client(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        self.counter.conn_enter()
        up_writer: asyncio.StreamWriter | None = None
        try:
            first = await asyncio.wait_for(client_reader.readexactly(1), timeout=10.0)
            if first == b"\x05":
                up_reader, up_writer = await self._handle_socks5(client_reader, client_writer)
            else:
                up_reader, up_writer, initial_payload = await self._handle_http(
                    first, client_reader, client_writer
                )
                if initial_payload:
                    self.counter.add_tx(len(initial_payload))
                    up_writer.write(initial_payload)
                    await up_writer.drain()

            t1 = asyncio.create_task(self._pipe(client_reader, up_writer, self.counter.add_tx))
            t2 = asyncio.create_task(self._pipe(up_reader, client_writer, self.counter.add_rx))
            await asyncio.gather(t1, t2, return_exceptions=True)
        except Exception:
            pass
        finally:
            self.counter.conn_exit()
            for w in (client_writer, up_writer):
                if w is not None:
                    try:
                        w.close()
                    except OSError:
                        pass

    async def _handle_socks5(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        nmethods = (await client_reader.readexactly(1))[0]
        await client_reader.readexactly(nmethods)
        client_writer.write(b"\x05\x00")
        await client_writer.drain()

        ver, cmd, _, atyp = await client_reader.readexactly(4)
        if ver != 5 or cmd != 1:
            client_writer.write(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
            await client_writer.drain()
            raise ValueError(f"Unsupported SOCKS5 cmd={cmd}")

        if atyp == 1:
            raw_ip = await client_reader.readexactly(4)
            host = ".".join(str(b) for b in raw_ip)
        elif atyp == 3:
            ln = (await client_reader.readexactly(1))[0]
            host = (await client_reader.readexactly(ln)).decode("utf-8", errors="replace")
        elif atyp == 4:
            import ipaddress

            raw_ip = await client_reader.readexactly(16)
            host = str(ipaddress.IPv6Address(raw_ip))
        else:
            raise ValueError(f"Unsupported ATYP={atyp}")

        port = struct.unpack("!H", await client_reader.readexactly(2))[0]
        up_reader, up_writer = await self._connect_upstream(host, port)
        client_writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
        await client_writer.drain()
        return up_reader, up_writer

    async def _handle_http(
        self,
        first: bytes,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, bytes]:
        header_bytes = first + await client_reader.readuntil(b"\r\n\r\n")
        header_text = header_bytes.decode("latin-1")
        lines = header_text.split("\r\n")
        request_line = lines[0]
        parts = request_line.split(" ", 2)
        if len(parts) != 3:
            raise ValueError("Invalid HTTP request line")
        method, target, version = parts

        if method.upper() == "CONNECT":
            if ":" in target:
                host, port_str = target.rsplit(":", 1)
                port = int(port_str)
            else:
                host, port = target, 443
            up_reader, up_writer = await self._connect_upstream(host, port)
            client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await client_writer.drain()
            return up_reader, up_writer, b""

        parsed = urlsplit(target)
        host = parsed.hostname or ""
        port = parsed.port or 80
        if not host:
            for line in lines[1:]:
                if line.lower().startswith("host:"):
                    host_hdr = line.split(":", 1)[1].strip()
                    if ":" in host_hdr:
                        host, port_str = host_hdr.rsplit(":", 1)
                        port = int(port_str)
                    else:
                        host = host_hdr
                    break

        rel_path = parsed.path or "/"
        if parsed.query:
            rel_path += f"?{parsed.query}"
        rebuilt_lines = [f"{method} {rel_path} {version}"]
        for line in lines[1:]:
            if not line.lower().startswith("proxy-connection:"):
                rebuilt_lines.append(line)
        payload = "\r\n".join(rebuilt_lines).encode("latin-1")
        up_reader, up_writer = await self._connect_upstream(host, port)
        return up_reader, up_writer, payload

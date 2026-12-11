"""Reachability and latency probing for upstream SOCKS5 proxy."""

from __future__ import annotations

import ipaddress
import socket
import struct
import time
from dataclasses import dataclass

from .config import ProbeConfig, UpstreamConfig


@dataclass
class ProbeResult:
    timestamp: float
    reachable: bool
    tcp_ms: float | None
    e2e_ms: float | None
    status_code: int | None = None
    error: str = ""


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Unexpected EOF from SOCKS5 server")
        buf.extend(chunk)
    return bytes(buf)


def encode_socks5_addr(host: str, port: int) -> bytes:
    """Encode host and port into SOCKS5 ATYP + DST.ADDR + DST.PORT."""
    try:
        ip = ipaddress.ip_address(host)
        if ip.version == 4:
            return b"\x01" + ip.packed + struct.pack("!H", port)
        return b"\x04" + ip.packed + struct.pack("!H", port)
    except ValueError:
        host_bytes = host.encode("idna")
        if len(host_bytes) > 255:
            raise ValueError(f"Domain name too long: {host}")
        return b"\x03" + bytes([len(host_bytes)]) + host_bytes + struct.pack("!H", port)


def _consume_socks5_bound_addr(sock: socket.socket, atyp: int) -> None:
    if atyp == 1:
        _recv_exact(sock, 6)
    elif atyp == 4:
        _recv_exact(sock, 18)
    elif atyp == 3:
        length = _recv_exact(sock, 1)[0]
        _recv_exact(sock, length + 2)
    else:
        raise ValueError(f"Unsupported SOCKS5 ATYP: {atyp}")


def run_probe(upstream: UpstreamConfig, probe_cfg: ProbeConfig) -> ProbeResult:
    """Run one TCP + SOCKS5 E2E reachability and latency probe."""
    now = time.time()
    tcp_ms: float | None = None
    e2e_ms: float | None = None
    sock: socket.socket | None = None

    try:
        t0 = time.perf_counter()
        sock = socket.create_connection((upstream.host, upstream.port), timeout=probe_cfg.timeout_sec)
        tcp_ms = (time.perf_counter() - t0) * 1000.0

        # Greeting: support NO AUTH (0x00) and USERNAME/PASSWORD (0x02)
        if upstream.username or upstream.password:
            sock.sendall(b"\x05\x02\x00\x02")
        else:
            sock.sendall(b"\x05\x01\x00")

        ver, method = _recv_exact(sock, 2)
        if ver != 5:
            raise ValueError(f"Invalid SOCKS version: {ver}")

        if method == 0x02:
            u = upstream.username.encode("utf-8")
            p = upstream.password.encode("utf-8")
            sock.sendall(bytes([1, len(u)]) + u + bytes([len(p)]) + p)
            auth_ver, auth_status = _recv_exact(sock, 2)
            if auth_ver != 1 or auth_status != 0:
                raise PermissionError(f"SOCKS5 auth failed (status={auth_status})")
        elif method != 0x00:
            raise PermissionError(f"SOCKS5 rejected auth methods (method={method})")

        # CONNECT to target
        addr_payload = encode_socks5_addr(probe_cfg.target_host, probe_cfg.target_port)
        sock.sendall(b"\x05\x01\x00" + addr_payload)

        rep_ver, rep_code, _, atyp = _recv_exact(sock, 4)
        if rep_ver != 5 or rep_code != 0:
            raise ConnectionError(f"SOCKS5 CONNECT failed (rep={rep_code})")
        _consume_socks5_bound_addr(sock, atyp)

        # HTTP reachability check through tunnel
        req = (
            f"GET {probe_cfg.target_path} HTTP/1.1\r\n"
            f"Host: {probe_cfg.target_host}\r\n"
            "User-Agent: ProxyPulse/0.1\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        sock.sendall(req)
        first_line = b""
        while b"\r\n" not in first_line and len(first_line) < 512:
            chunk = sock.recv(256)
            if not chunk:
                break
            first_line += chunk
        e2e_ms = (time.perf_counter() - t0) * 1000.0

        status_line = first_line.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
        parts = status_line.split()
        status_code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
        reachable = status_code is not None and 200 <= status_code < 400
        return ProbeResult(
            timestamp=now,
            reachable=reachable,
            tcp_ms=tcp_ms,
            e2e_ms=e2e_ms,
            status_code=status_code,
            error="" if reachable else f"Unexpected HTTP: {status_line}",
        )
    except Exception as exc:
        return ProbeResult(
            timestamp=now,
            reachable=False,
            tcp_ms=tcp_ms,
            e2e_ms=e2e_ms,
            error=str(exc),
        )
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

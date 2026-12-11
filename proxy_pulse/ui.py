"""Main tkinter UI for ProxyPulse."""

from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import messagebox
import urllib.request

from .chart import ChartSeries, CurveChart, format_bps, format_bytes, format_ms
from .config import AppConfig, UpstreamConfig
from .probe import ProbeResult, run_probe
from .relay import ProxyRelayServer, TrafficSnapshot
from .tray import TrayController


class ProxyPulseApp:
    """Main application window + background probe/relay coordinator."""

    def __init__(self, cfg: AppConfig, start_minimized: bool = False) -> None:
        self.cfg = cfg
        self.root = tk.Tk()
        self.root.title("ProxyPulse - VPN 连通性 / 延迟 / 流量监控")
        self.root.geometry("780x600")
        self.root.minsize(640, 500)
        self.root.configure(bg="#020617")

        self._stop_event = threading.Event()
        self._probe_now_event = threading.Event()
        self._probe_queue: queue.Queue[ProbeResult] = queue.Queue()

        max_pts = max(30, cfg.history_points)
        self._tcp_hist: deque[float | None] = deque(maxlen=max_pts)
        self._e2e_hist: deque[float | None] = deque(maxlen=max_pts)
        self._fail_hist: deque[bool] = deque(maxlen=max_pts)
        self._rx_hist: deque[float] = deque(maxlen=max_pts)
        self._tx_hist: deque[float] = deque(maxlen=max_pts)
        self._total_probes = 0
        self._ok_probes = 0
        self._last_probe: ProbeResult | None = None

        self.relay = ProxyRelayServer(cfg.upstream, cfg.local_relay)
        self.relay.start()

        self.tray = TrayController(
            on_show=lambda: self.root.after(0, self.show_window),
            on_probe_now=lambda: self._probe_now_event.set(),
            on_copy_relay=lambda: self.root.after(0, self.copy_relay_addr),
            on_exit=lambda: self.root.after(0, self.quit_app),
        )

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_window)

        if start_minimized:
            self.root.withdraw()

        self.tray.start()
        self._probe_thread = threading.Thread(target=self._probe_loop, name="probe-loop", daemon=True)
        self._probe_thread.start()

        self.root.after(200, self._tick_ui)

    def _build_ui(self) -> None:
        # Top bar: upstream config + actions
        top = tk.Frame(self.root, bg="#0f172a", highlightbackground="#1e293b", highlightthickness=1)
        top.pack(fill="x", padx=12, pady=(12, 6))

        row1 = tk.Frame(top, bg="#0f172a")
        row1.pack(fill="x", padx=12, pady=(10, 6))

        tk.Label(
            row1, text="SOCKS5 节点:", fg="#94a3b8", bg="#0f172a", font=("Segoe UI", 9, "bold")
        ).pack(side="left")

        self.upstream_var = tk.StringVar(value=self.cfg.upstream.to_compact_str())
        self.upstream_entry = tk.Entry(
            row1,
            textvariable=self.upstream_var,
            bg="#020617",
            fg="#e2e8f0",
            insertbackground="#38bdf8",
            relief="flat",
            font=("Consolas", 10),
            highlightbackground="#334155",
            highlightthickness=1,
        )
        self.upstream_entry.pack(side="left", fill="x", expand=True, padx=(8, 8), ipady=4)

        self._make_btn(row1, "应用节点", self._apply_upstream, "#0284c7").pack(side="left", padx=(0, 6))
        self._make_btn(row1, "立即探测", lambda: self._probe_now_event.set(), "#334155").pack(
            side="left", padx=(0, 6)
        )
        self._make_btn(row1, "隐藏托盘", self.hide_to_tray, "#475569").pack(side="left")

        row2 = tk.Frame(top, bg="#0f172a")
        row2.pack(fill="x", padx=12, pady=(0, 10))

        self.status_badge = tk.Label(
            row2,
            text="● 探测中...",
            fg="#94a3b8",
            bg="#1e293b",
            font=("Segoe UI", 9, "bold"),
            padx=10,
            pady=3,
        )
        self.status_badge.pack(side="left")

        relay_addr = f"{self.cfg.local_relay.host}:{self.cfg.local_relay.port}"
        relay_text = (
            f"本地中转代理: {relay_addr} (支持 SOCKS5 / HTTP)"
            if self.cfg.local_relay.enabled and not self.relay.last_error
            else f"本地中转未启动: {self.relay.last_error or '已禁用'}"
        )
        self.relay_lbl = tk.Label(
            row2, text=relay_text, fg="#38bdf8", bg="#0f172a", font=("Segoe UI", 9)
        )
        self.relay_lbl.pack(side="left", padx=(12, 8))

        self._make_btn(row2, "复制代理地址", self.copy_relay_addr, "#1e293b").pack(side="left", padx=(0, 6))
        self._make_btn(row2, "流量测速", self._trigger_speed_test, "#0f766e").pack(side="left")

        # KPI cards row
        kpi_row = tk.Frame(self.root, bg="#020617")
        kpi_row.pack(fill="x", padx=12, pady=4)
        self.kpi_e2e = self._make_kpi(kpi_row, "端到端延迟", "--")
        self.kpi_tcp = self._make_kpi(kpi_row, "TCP 握手", "--")
        self.kpi_loss = self._make_kpi(kpi_row, "可达率", "--")
        self.kpi_speed = self._make_kpi(kpi_row, "实时速率 ↓ / ↑", "0 B/s / 0 B/s")
        self.kpi_total = self._make_kpi(kpi_row, "累计流量 ↓ / ↑", "0 B / 0 B")

        # Charts
        self.latency_chart = CurveChart(
            self.root, title="延迟与可达性曲线 (ms)", y_formatter=format_ms, min_y_max=200.0
        )
        self.latency_chart.pack(fill="both", expand=True, padx=12, pady=(4, 6))

        self.traffic_chart = CurveChart(
            self.root, title="经过代理流量曲线 (B/s)", y_formatter=format_bps, min_y_max=2048.0
        )
        self.traffic_chart.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        # Footer hint
        self.footer_lbl = tk.Label(
            self.root,
            text="提示: 将系统代理或应用代理指向 127.0.0.1:10808，即可实时统计经过该 VPN 的上下行流量并绘制曲线。",
            fg="#64748b",
            bg="#020617",
            font=("Segoe UI", 8),
        )
        self.footer_lbl.pack(fill="x", padx=14, pady=(0, 8))

    def _make_btn(self, parent: tk.Misc, text: str, cmd, bg: str) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg="#f8fafc",
            activebackground="#0369a1",
            activeforeground="#ffffff",
            relief="flat",
            bd=0,
            padx=10,
            pady=4,
            cursor="hand2",
            font=("Segoe UI", 9),
        )

    def _make_kpi(self, parent: tk.Misc, title: str, initial: str) -> tk.Label:
        card = tk.Frame(parent, bg="#0f172a", highlightbackground="#1e293b", highlightthickness=1)
        card.pack(side="left", fill="x", expand=True, padx=3)
        tk.Label(card, text=title, fg="#64748b", bg="#0f172a", font=("Segoe UI", 8)).pack(
            anchor="w", padx=10, pady=(6, 0)
        )
        val_lbl = tk.Label(
            card, text=initial, fg="#f1f5f9", bg="#0f172a", font=("Segoe UI", 10, "bold")
        )
        val_lbl.pack(anchor="w", padx=10, pady=(2, 6))
        return val_lbl

    def _apply_upstream(self) -> None:
        try:
            new_up = UpstreamConfig.from_compact_str(self.upstream_var.get())
        except Exception as exc:
            messagebox.showerror("格式错误", str(exc), parent=self.root)
            return
        self.cfg.upstream = new_up
        self.cfg.save()
        self.relay.update_upstream(new_up)
        self._probe_now_event.set()

    def copy_relay_addr(self) -> None:
        addr = f"{self.cfg.local_relay.host}:{self.cfg.local_relay.port}"
        self.root.clipboard_clear()
        self.root.clipboard_append(addr)
        self.footer_lbl.configure(text=f"已复制本地代理地址: {addr}", fg="#34d399")

    def _trigger_speed_test(self) -> None:
        """Send a small HTTP download through local relay so traffic curve reflects real flow."""
        if not self.cfg.local_relay.enabled or self.relay.last_error:
            messagebox.showwarning("中转未运行", "本地中转代理未运行，无法通过中转测速。", parent=self.root)
            return

        def worker() -> None:
            proxy_url = f"http://{self.cfg.local_relay.host}:{self.cfg.local_relay.port}"
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            )
            try:
                with opener.open("http://speed.cloudflare.com/__down?bytes=200000", timeout=10) as resp:
                    resp.read()
                self.root.after(
                    0,
                    lambda: self.footer_lbl.configure(
                        text="测速请求已完成 (200 KB 经本地中转 -> 上游 VPN)", fg="#38bdf8"
                    ),
                )
            except Exception as exc:
                self.root.after(
                    0,
                    lambda: self.footer_lbl.configure(text=f"测速失败: {exc}", fg="#f87171"),
                )

        threading.Thread(target=worker, daemon=True).start()

    def _probe_loop(self) -> None:
        while not self._stop_event.is_set():
            res = run_probe(self.cfg.upstream, self.cfg.probe)
            self._probe_queue.put(res)
            # Wait interval or wake early on manual probe
            self._probe_now_event.wait(timeout=max(0.5, self.cfg.probe.interval_sec))
            self._probe_now_event.clear()

    def _tick_ui(self) -> None:
        if self._stop_event.is_set():
            return

        # Drain probe results
        while True:
            try:
                res = self._probe_queue.get_nowait()
            except queue.Empty:
                break
            self._last_probe = res
            self._total_probes += 1
            if res.reachable:
                self._ok_probes += 1
            self._tcp_hist.append(res.tcp_ms)
            self._e2e_hist.append(res.e2e_ms if res.reachable else None)
            self._fail_hist.append(not res.reachable)

        # Sample traffic every 1s (approx every 5 ticks of 200ms)
        now = time.monotonic()
        if not hasattr(self, "_last_traffic_ui"):
            self._last_traffic_ui = 0.0
        if now - self._last_traffic_ui >= 1.0:
            self._last_traffic_ui = now
            snap = self.relay.counter.sample()
            self._rx_hist.append(snap.rx_bps)
            self._tx_hist.append(snap.tx_bps)
            self._update_views(snap)

        self.root.after(200, self._tick_ui)

    def _update_views(self, snap: TrafficSnapshot) -> None:
        # Update probe KPIs & badge
        res = self._last_probe
        if res is None:
            tray_color = "#64748b"
            status_str = "探测中"
        elif res.reachable:
            e2e = res.e2e_ms or 0.0
            tray_color = "#22c55e" if e2e < 1500 else "#f59e0b"
            status_str = "在线"
            self.status_badge.configure(text=f"● 在线 (HTTP {res.status_code})", fg=tray_color)
            self.kpi_e2e.configure(text=format_ms(e2e), fg="#38bdf8")
        else:
            tray_color = "#ef4444"
            status_str = "离线"
            self.status_badge.configure(text=f"● 离线 ({res.error[:28]})", fg="#ef4444")
            self.kpi_e2e.configure(text="超时/不可达", fg="#ef4444")

        if res and res.tcp_ms is not None:
            self.kpi_tcp.configure(text=format_ms(res.tcp_ms))
        else:
            self.kpi_tcp.configure(text="--")

        if self._total_probes > 0:
            rate = (self._ok_probes / self._total_probes) * 100.0
            self.kpi_loss.configure(text=f"{rate:.1f}% ({self._ok_probes}/{self._total_probes})")

        self.kpi_speed.configure(text=f"{format_bps(snap.rx_bps)} / {format_bps(snap.tx_bps)}")
        self.kpi_total.configure(
            text=f"{format_bytes(snap.total_rx)} / {format_bytes(snap.total_tx)} ({snap.active_conns}连接)"
        )

        # Latency chart
        valid_e2e = [v for v in self._e2e_hist if v is not None]
        lat_stats = ""
        if valid_e2e:
            lat_stats = (
                f"Min {format_ms(min(valid_e2e))} | "
                f"Avg {format_ms(sum(valid_e2e)/len(valid_e2e))} | "
                f"Max {format_ms(max(valid_e2e))}"
            )
        self.latency_chart.set_data(
            [
                ChartSeries("E2E 延迟", "#38bdf8", list(self._e2e_hist)),
                ChartSeries("TCP 握手", "#a78bfa", list(self._tcp_hist)),
            ],
            stats_text=lat_stats,
            failures=list(self._fail_hist),
        )

        # Traffic chart
        peak_rx = max(self._rx_hist) if self._rx_hist else 0.0
        peak_tx = max(self._tx_hist) if self._tx_hist else 0.0
        traf_stats = f"峰值 ↓ {format_bps(peak_rx)} | ↑ {format_bps(peak_tx)}"
        self.traffic_chart.set_data(
            [
                ChartSeries("下行 ↓", "#34d399", list(self._rx_hist)),
                ChartSeries("上行 ↑", "#fb923c", list(self._tx_hist)),
            ],
            stats_text=traf_stats,
        )

        # Tray tooltip
        e2e_txt = format_ms(res.e2e_ms) if (res and res.reachable and res.e2e_ms is not None) else "--"
        tooltip = (
            f"ProxyPulse | {status_str} | 延迟 {e2e_txt}\n"
            f"↓ {format_bps(snap.rx_bps)}  ↑ {format_bps(snap.tx_bps)}"
        )
        self.tray.update(tray_color, tooltip)

    def _on_close_window(self) -> None:
        if self.cfg.minimize_to_tray_on_close:
            self.hide_to_tray()
        else:
            self.quit_app()

    def hide_to_tray(self) -> None:
        self.root.withdraw()

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def quit_app(self) -> None:
        self._stop_event.set()
        self._probe_now_event.set()
        self.tray.stop()
        self.relay.stop()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()

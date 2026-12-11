"""Lightweight real-time curve chart built on tkinter.Canvas."""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from typing import Callable


@dataclass
class ChartSeries:
    name: str
    color: str
    values: list[float | None]


def format_ms(val: float) -> str:
    if val >= 1000:
        return f"{val / 1000:.2f}s"
    return f"{val:.0f}ms"


def format_bps(bps: float) -> str:
    if bps < 1024:
        return f"{bps:.0f} B/s"
    if bps < 1024 * 1024:
        return f"{bps / 1024:.1f} KB/s"
    return f"{bps / (1024 * 1024):.2f} MB/s"


def format_bytes(total: int) -> str:
    if total < 1024:
        return f"{total} B"
    if total < 1024 * 1024:
        return f"{total / 1024:.1f} KB"
    if total < 1024 * 1024 * 1024:
        return f"{total / (1024 * 1024):.2f} MB"
    return f"{total / (1024 * 1024 * 1024):.2f} GB"


class CurveChart(tk.Frame):
    """Responsive dark-themed real-time multi-series curve chart."""

    def __init__(
        self,
        master: tk.Misc,
        title: str,
        y_formatter: Callable[[float], str] = format_ms,
        min_y_max: float = 100.0,
        height: int = 190,
    ) -> None:
        super().__init__(master, bg="#0f172a", highlightbackground="#1e293b", highlightthickness=1)
        self.title = title
        self.y_formatter = y_formatter
        self.min_y_max = min_y_max
        self._series: list[ChartSeries] = []
        self._failures: list[bool] = []
        self._subtitle_text = ""

        header = tk.Frame(self, bg="#0f172a")
        header.pack(fill="x", padx=12, pady=(8, 2))

        self.title_lbl = tk.Label(
            header, text=title, fg="#e2e8f0", bg="#0f172a", font=("Segoe UI", 10, "bold")
        )
        self.title_lbl.pack(side="left")

        self.stats_lbl = tk.Label(
            header, text="", fg="#94a3b8", bg="#0f172a", font=("Segoe UI", 9)
        )
        self.stats_lbl.pack(side="right")

        self.canvas = tk.Canvas(
            self, height=height, bg="#0b1120", highlightthickness=0, bd=0
        )
        self.canvas.pack(fill="both", expand=True, padx=10, pady=(2, 8))
        self.canvas.bind("<Configure>", lambda _e: self.redraw())

    def set_data(
        self,
        series: list[ChartSeries],
        stats_text: str = "",
        failures: list[bool] | None = None,
    ) -> None:
        self._series = series
        self._failures = failures or []
        self.stats_lbl.configure(text=stats_text)
        self.redraw()

    def redraw(self) -> None:
        c = self.canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 60 or h < 50:
            return

        pad_l, pad_r, pad_t, pad_b = 58, 14, 14, 22
        plot_w = max(10, w - pad_l - pad_r)
        plot_h = max(10, h - pad_t - pad_b)

        # Determine Y range
        all_vals = [v for s in self._series for v in s.values if v is not None]
        raw_max = max(all_vals) if all_vals else self.min_y_max
        y_max = max(self.min_y_max, raw_max * 1.18)

        # Horizontal gridlines (4 divisions)
        steps = 4
        for i in range(steps + 1):
            frac = i / steps
            y = pad_t + plot_h * (1.0 - frac)
            c.create_line(pad_l, y, pad_l + plot_w, y, fill="#1e293b", dash=(2, 3))
            label = self.y_formatter(y_max * frac)
            c.create_text(
                pad_l - 6, y, text=label, anchor="e", fill="#64748b", font=("Segoe UI", 8)
            )

        # Legend at bottom-left
        lx = pad_l
        for s in self._series:
            c.create_oval(lx, h - 13, lx + 7, h - 6, fill=s.color, outline="")
            c.create_text(
                lx + 11, h - 9, text=s.name, anchor="w", fill="#94a3b8", font=("Segoe UI", 8)
            )
            lx += 11 + len(s.name) * 7 + 14

        max_len = max((len(s.values) for s in self._series), default=0)
        if max_len < 2:
            c.create_text(
                pad_l + plot_w / 2,
                pad_t + plot_h / 2,
                text="等待采样数据...",
                fill="#475569",
                font=("Segoe UI", 9),
            )
            return

        # Failure markers
        if self._failures:
            n_fail = len(self._failures)
            for idx, failed in enumerate(self._failures):
                if failed:
                    x = pad_l + (idx / max(1, n_fail - 1)) * plot_w
                    c.create_line(x, pad_t, x, pad_t + plot_h, fill="#ef4444", width=1, dash=(2, 2))
                    c.create_oval(x - 2.5, pad_t + 2, x + 2.5, pad_t + 7, fill="#ef4444", outline="")

        # Draw each series
        for s in self._series:
            n = len(s.values)
            if n < 2:
                continue
            segment: list[float] = []
            last_pt: tuple[float, float] | None = None
            for idx, val in enumerate(s.values):
                x = pad_l + (idx / max(1, n - 1)) * plot_w
                if val is None:
                    if len(segment) >= 4:
                        c.create_line(*segment, fill=s.color, width=2, smooth=True)
                    segment = []
                else:
                    y = pad_t + plot_h * (1.0 - min(1.0, max(0.0, val / y_max)))
                    segment.extend((x, y))
                    last_pt = (x, y)
            if len(segment) >= 4:
                c.create_line(*segment, fill=s.color, width=2, smooth=True)
            elif len(segment) == 2:
                x, y = segment
                c.create_oval(x - 2.5, y - 2.5, x + 2.5, y + 2.5, fill=s.color, outline="")

            if last_pt is not None:
                lx_pt, ly_pt = last_pt
                c.create_oval(
                    lx_pt - 3.5, ly_pt - 3.5, lx_pt + 3.5, ly_pt + 3.5, fill=s.color, outline="#0b1120", width=1
                )

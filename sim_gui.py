import tkinter as tk
from tkinter import ttk

from feed_data import generate_hour_actual_booked
from telemetry_engine import GRAFANA_TARGET_DESC, TicketingSystem, flush_telemetry

LINES = ["Western", "Central", "Harbour"]


class StreamingTicketingGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Mumbai Local Streaming Ticketing & Train Scaling GUI")
        self.root.geometry("1160x760")
        self.root.minsize(960, 640)

        self.sys = TicketingSystem()
        self.next_feed_hour = 6
        self.auto_job = None

        self.dynamic_var = tk.BooleanVar(value=True)
        self.skip_upi_var = tk.BooleanVar(value=False)
        self.lag_var = tk.BooleanVar(value=False)

        self.chart_line_var = tk.StringVar(value="Western")
        self.feed_line_var = tk.StringVar(value="Western")
        self.feed_hour_var = tk.IntVar(value=6)
        self.feed_actual_var = tk.IntVar(value=4500)
        self.auto_interval_ms = tk.IntVar(value=1200)

        self._build_ui()
        self._refresh_cards_and_chart()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self):
        top = ttk.Frame(self.root, padding=10)
        top.pack(fill=tk.X)

        ttk.Label(
            top,
            text="Mumbai Local Live Hourly Feed & Expected-Capacity Train Allocator",
            font=("Segoe UI", 13, "bold"),
        ).pack(side=tk.LEFT)

        ttk.Label(top, text=f"Telemetry: {GRAFANA_TARGET_DESC}", font=("Segoe UI", 9)).pack(side=tk.RIGHT)

        ctrl = ttk.LabelFrame(self.root, text="Stream & Rule Controls", padding=8)
        ctrl.pack(fill=tk.X, padx=10, pady=(0, 8))

        ttk.Button(ctrl, text="Feed Next Hour (All Lines)", command=self._feed_next_hour).pack(side=tk.LEFT, padx=(0, 6))
        self.auto_btn = ttk.Button(ctrl, text="Start Auto-Feed", command=self._toggle_auto_feed)
        self.auto_btn.pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(ctrl, text="Interval (ms):").pack(side=tk.LEFT)
        ttk.Spinbox(ctrl, from_=300, to=5000, increment=100, textvariable=self.auto_interval_ms, width=6).pack(
            side=tk.LEFT, padx=(4, 12)
        )

        ttk.Checkbutton(ctrl, text="110%/150% Train Scaling", variable=self.dynamic_var, command=self._sync_flags).pack(
            side=tk.LEFT, padx=(0, 10)
        )
        ttk.Checkbutton(ctrl, text="Skip UPI Check", variable=self.skip_upi_var, command=self._sync_flags).pack(
            side=tk.LEFT, padx=(0, 10)
        )
        ttk.Checkbutton(ctrl, text="Payment Lag", variable=self.lag_var).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Button(ctrl, text="Reset Stream", command=self._reset_stream).pack(side=tk.RIGHT)

        cards = ttk.Frame(self.root, padding=(10, 0, 10, 8))
        cards.pack(fill=tk.X)
        self.line_cards = {}

        for idx, line in enumerate(LINES):
            box = ttk.LabelFrame(cards, text=f"{line} Line (Latest Fed Hour)", padding=8)
            box.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 6, 0 if idx == 2 else 6))
            cards.columnconfigure(idx, weight=1)

            l1 = ttk.Label(box, text="No data fed yet", font=("Segoe UI", 10, "bold"))
            l1.pack(anchor="w")
            l2 = ttk.Label(box, text="", font=("Segoe UI", 9))
            l2.pack(anchor="w", pady=(2, 0))
            l3 = ttk.Label(box, text="", font=("Segoe UI", 9))
            l3.pack(anchor="w", pady=(2, 0))
            self.line_cards[line] = (l1, l2, l3)

        mid = ttk.Frame(self.root, padding=(10, 0, 10, 8))
        mid.pack(fill=tk.BOTH, expand=True)

        chart_box = ttk.LabelFrame(mid, text="Live Fed Actual Booked vs. Expected & Expected-Driven Capacity", padding=8)
        chart_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 6))

        ch_top = ttk.Frame(chart_box)
        ch_top.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(ch_top, text="Line:").pack(side=tk.LEFT)
        combo = ttk.Combobox(ch_top, values=LINES, textvariable=self.chart_line_var, state="readonly", width=12)
        combo.pack(side=tk.LEFT, padx=(4, 14))
        combo.bind("<<ComboboxSelected>>", lambda _e: self._draw_chart())

        ttk.Label(ch_top, text="Blue = Expected | Orange = Actual Booked (Fed) | Green = Total Capacity").pack(
            side=tk.LEFT
        )

        self.canvas = tk.Canvas(chart_box, bg="#141820", highlightthickness=0, height=250)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._draw_chart())

        inj_box = ttk.LabelFrame(mid, text="Feed Single Hour Data Point", padding=8)
        inj_box.pack(side=tk.RIGHT, fill=tk.Y, padx=(6, 0))

        ttk.Label(inj_box, text="Line:").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Combobox(inj_box, values=LINES, textvariable=self.feed_line_var, state="readonly", width=15).grid(
            row=0, column=1, sticky="ew", pady=3
        )

        ttk.Label(inj_box, text="Hour (0-23):").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Spinbox(inj_box, from_=0, to=23, textvariable=self.feed_hour_var, width=8).grid(
            row=1, column=1, sticky="w", pady=3
        )

        ttk.Label(inj_box, text="Actual Booked:").grid(row=2, column=0, sticky="w", pady=3)
        ttk.Spinbox(inj_box, from_=0, to=50000, increment=100, textvariable=self.feed_actual_var, width=10).grid(
            row=2, column=1, sticky="w", pady=3
        )

        ttk.Button(inj_box, text="Push Hour Data", command=self._push_single_hour).grid(
            row=3, column=0, columnspan=2, sticky="ew", pady=(10, 0)
        )

        log_box = ttk.LabelFrame(self.root, text="Hourly Feed & Train Allocation Log", padding=8)
        log_box.pack(fill=tk.BOTH, padx=10, pady=(0, 10))
        self.log_text = tk.Text(log_box, height=6, state=tk.DISABLED, font=("Consolas", 9))
        self.log_text.pack(fill=tk.BOTH, expand=True)

    def _log(self, text: str):
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert("1.0", text + "\n")
        self.log_text.configure(state=tk.DISABLED)

    def _sync_flags(self):
        self.sys.dynamic_allocation_enabled = bool(self.dynamic_var.get())
        self.sys.skip_upi_failure_check = bool(self.skip_upi_var.get())

    def _feed_next_hour(self):
        self._sync_flags()
        hour = self.next_feed_hour % 24
        for line in LINES:
            actual_booked = generate_hour_actual_booked(self.sys, line, hour)
            rec = self.sys.ingest_hour_data(
                line,
                hour,
                actual_booked,
                simulate_payment_lag=bool(self.lag_var.get()),
            )
            self._log(
                f"[{rec['hour_label']}] {line:7s} | Actual: {rec['actual_booked']:4d} | "
                f"Exp: {rec['expected_users']:7.2f} | Cap: {rec['effective_capacity']:5d} ({rec['capacity_pct']}%) | "
                f"{rec['train_action']} | {rec['oversell_flag']}"
            )
        self.next_feed_hour = (hour + 1) % 24
        self.feed_hour_var.set(self.next_feed_hour)
        self._refresh_cards_and_chart()

    def _push_single_hour(self):
        self._sync_flags()
        line = self.feed_line_var.get()
        try:
            hour = max(0, min(23, int(self.feed_hour_var.get())))
        except (tk.TclError, ValueError):
            hour = 9
        try:
            actual_booked = max(0, int(self.feed_actual_var.get()))
        except (tk.TclError, ValueError):
            actual_booked = 0

        rec = self.sys.ingest_hour_data(
            line,
            hour,
            actual_booked,
            simulate_payment_lag=bool(self.lag_var.get()),
        )
        self._log(
            f"[{rec['hour_label']}] {line:7s} | Actual: {rec['actual_booked']:4d} | "
            f"Exp: {rec['expected_users']:7.2f} | Cap: {rec['effective_capacity']:5d} ({rec['capacity_pct']}%) | "
            f"{rec['train_action']} | {rec['oversell_flag']}"
        )
        self._refresh_cards_and_chart()

    def _toggle_auto_feed(self):
        if self.auto_job is not None:
            self.root.after_cancel(self.auto_job)
            self.auto_job = None
            self.auto_btn.configure(text="Start Auto-Feed")
            return
        self.auto_btn.configure(text="Stop Auto-Feed")
        self._auto_step()

    def _auto_step(self):
        self._feed_next_hour()
        try:
            delay = max(200, int(self.auto_interval_ms.get()))
        except (tk.TclError, ValueError):
            delay = 1200
        self.auto_job = self.root.after(delay, self._auto_step)

    def _reset_stream(self):
        if self.auto_job is not None:
            self.root.after_cancel(self.auto_job)
            self.auto_job = None
            self.auto_btn.configure(text="Start Auto-Feed")
        self.sys.reset_stream()
        self.next_feed_hour = 6
        self.feed_hour_var.set(6)
        self._log("Reset streamed hour data points.")
        self._refresh_cards_and_chart()

    def _refresh_cards_and_chart(self):
        for line in LINES:
            rec = self.sys.get_latest_record(line)
            l1, l2, l3 = self.line_cards[line]
            if rec is None:
                l1.configure(text="No hour data fed yet")
                l2.configure(text="Click 'Feed Next Hour' or push data")
                l3.configure(text="")
            else:
                l1.configure(
                    text=f"{rec['hour_label']} | Actual: {rec['actual_booked']} | Exp: {rec['expected_users']}"
                )
                l2.configure(
                    text=f"Cap: {rec['effective_capacity']} ({rec['capacity_pct']}%) | {rec['train_action']}"
                )
                l3.configure(text=f"{rec['tier_mode']} | {rec['oversell_flag']}")
        self._draw_chart()

    def _draw_chart(self):
        self.canvas.delete("all")
        w = max(300, self.canvas.winfo_width())
        h = max(180, self.canvas.winfo_height())

        pad_l, pad_r, pad_t, pad_b = 58, 18, 18, 30
        plot_w = max(100, w - pad_l - pad_r)
        plot_h = max(80, h - pad_t - pad_b)

        points = self.sys.get_streamed_points(self.chart_line_var.get())
        if not points:
            self.canvas.create_text(
                w // 2,
                h // 2,
                text="Waiting for hourly data points from feeder script...",
                fill="#9fb0c7",
                font=("Segoe UI", 10),
            )
            return

        max_val = max(
            100.0,
            max(max(p["expected_users"], p["actual_booked"], p["effective_capacity"]) for p in points),
        )

        for i in range(5):
            y = pad_t + plot_h * (1 - i / 4)
            val = int(max_val * i / 4)
            self.canvas.create_line(pad_l, y, w - pad_r, y, fill="#283040", dash=(2, 2))
            self.canvas.create_text(pad_l - 8, y, text=str(val), fill="#9fb0c7", anchor="e", font=("Segoe UI", 8))

        n = len(points)
        for idx, p in enumerate(points):
            x = pad_l if n == 1 else pad_l + (plot_w * idx / (n - 1))
            self.canvas.create_text(x, h - 12, text=p["hour_label"], fill="#9fb0c7", font=("Segoe UI", 8))

        def draw_series(key: str, color: str):
            pts = []
            for idx, p in enumerate(points):
                x = pad_l if n == 1 else pad_l + (plot_w * idx / (n - 1))
                y = pad_t + plot_h * (1 - (p[key] / max_val))
                pts.extend([x, y])
                self.canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=color, outline=color)
            if len(pts) >= 4:
                self.canvas.create_line(*pts, fill=color, width=2, smooth=False)

        draw_series("effective_capacity", "#38d996")
        draw_series("expected_users", "#4dabf7")
        draw_series("actual_booked", "#ffa94d")

    def _on_close(self):
        if self.auto_job is not None:
            self.root.after_cancel(self.auto_job)
        flush_telemetry()
        self.root.destroy()


def main():
    root = tk.Tk()
    StreamingTicketingGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
import random
import numpy as np
import matplotlib.pyplot as plt
from telemetry_engine import TicketingSystem

LINES = ["Western", "Central", "Harbour"]
HOURS = list(range(6, 22))


def simulate_comparison(seed: int = 42):
    results = {}
    for mode_name, dynamic_enabled in [("WITH Surge (110%/150%)", True), ("WITHOUT Surge (100% Static)", False)]:
        rng = random.Random(seed)
        sys = TicketingSystem(dynamic_allocation_enabled=dynamic_enabled)
        hourly_totals = {
            h: {"label": f"{h:02d}:00", "requested": 0, "capacity": 0, "stopped": 0}
            for h in HOURS
        }

        for h in HOURS:
            for line in LINES:
                expected = sys.forecaster.get_weighted_expected_demand(h, line)
                requested = max(0, int(round(expected * rng.uniform(0.75, 1.25))))
                cap = sys.compute_capacity_for_expected(line, h, expected)
                stopped = max(0, requested - cap["effective_capacity"])

                hourly_totals[h]["requested"] += requested
                hourly_totals[h]["capacity"] += cap["effective_capacity"]
                hourly_totals[h]["stopped"] += stopped

        results[mode_name] = [hourly_totals[h] for h in HOURS]
    return results


def show_two_graphs(seed: int = 42):
    data = simulate_comparison(seed=seed)
    fig, axes = plt.subplots(1, 2, figsize=(14, 5.5), sharey=True)
    fig.canvas.manager.set_window_title("Mumbai Local Ticketing: Surge vs. No-Surge Pre-Run Comparison")

    titles = ["WITH Surge (110%/150%)", "WITHOUT Surge (100% Static)"]
    x = np.arange(len(HOURS))
    labels = [row["label"] for row in data[titles[0]]]

    for ax, title in zip(axes, titles):
        rows = data[title]
        req = [r["requested"] for r in rows]
        cap = [r["capacity"] for r in rows]
        stopped = [r["stopped"] for r in rows]

        ax.bar(x, stopped, width=0.65, color="#e03131", alpha=0.85, label="Stopped (Trains Full)")
        ax.plot(x, req, color="#ffa94d", marker="o", linewidth=2, label="Requested Bookings")
        ax.plot(x, cap, color="#38d996", marker="s", linewidth=2, label="Effective Capacity")

        ax.set_title(title, fontsize=11, fontweight="bold")
        ax.set_xlabel("Hour of Day")
        ax.set_xticks(x[::2])
        ax.set_xticklabels(labels[::2], rotation=25)
        ax.grid(True, linestyle="--", alpha=0.3)
        ax.legend(loc="upper left", fontsize=8.5)

    axes[0].set_ylabel("Passengers / Hour")
    plt.tight_layout()
    plt.show()


if __name__ == "__main__":
    show_two_graphs()
import argparse
import time
import random
from datetime import datetime
from telemetry_engine import GRAFANA_TARGET_DESC, TicketingSystem, flush_telemetry

STATIONS = {
    "Western": ["Churchgate", "Dadar", "Bandra", "Andheri", "Borivali", "Virar"],
    "Central": ["CSMT", "Dadar", "Kurla", "Ghatkopar", "Thane", "Kalyan"],
    "Harbour": ["CSMT", "Wadala", "Kurla", "Vashi", "Nerul", "Panvel"],
}


def _parse_int(raw: str, default: int, minimum: int = 1) -> int:
    cleaned = raw.strip()
    if not cleaned:
        return default
    try:
        return max(minimum, int(cleaned))
    except ValueError:
        print(f"Invalid input '{cleaned}', defaulting to {default}.")
        return default


def print_status(sys: TicketingSystem, hour: int):
    print(f"\n=== Hour {hour:02d}:00 | Dynamic: {sys.dynamic_allocation_enabled} | Skip UPI Skips: {sys.skip_upi_failure_check} ===")
    for line in ["Western", "Central", "Harbour"]:
        st = sys.evaluate_flags(line, hour)
        sys.emit_schedule_metrics_to_grafana(line, hour)
        print(
            f"[{line:7s}] Actual: {st['current_buyers']:4d} | Expected: {st['expected_demand']:7.2f} | "
            f"Cap ({st['capacity_pct']}%): {st['max_capacity']:5d} | "
            f"Trains: {st['active_trains']:2d} (base {st['base_trains']:2d}) | "
            f"{st['tier_mode']} | {st['oversell_flag']}"
        )


def print_24h_table(sys: TicketingSystem, line: str):
    print(f"\n--- 24-Hour Expected vs Actual vs Expected-Driven Capacity ({line}) ---")
    for row in sys.get_hourly_schedule_plan(line):
        print(
            f"{row['hour_label']} | Exp: {row['expected_users']:7.2f} | Act: {row['actual_bookings']:4d} | "
            f"Cap: {row['effective_capacity']:5d} ({row['capacity_pct']}%) | Trains: {row['active_trains']:2d} | {row['tier_mode']}"
        )


def run_burst(sys: TicketingSystem, line: str, hour: int, count: int, lag: bool):
    remaining = int(count)
    added = 0
    src, dst = STATIONS[line][0], STATIONS[line][-1]
    while remaining > 0:
        batch = min(20, remaining)
        ok, _, _ = sys.book_ticket(
            line,
            src,
            dst,
            "Second Class",
            batch,
            hour,
            simulate_payment_lag=lag,
            force_success=True,
            skip_upi_failure_check=True,
        )
        if ok:
            added += batch
        remaining -= batch
    print(f"Burst added {added} passengers on {line} at {hour:02d}:00.")


def run_auto_stream(sys: TicketingSystem, hour: int, lag: bool, interval: float):
    print(f"Streaming to Grafana ({GRAFANA_TARGET_DESC}) at hour {hour:02d}:00. Press Ctrl+C to stop.")
    try:
        while True:
            line = random.choice(["Western", "Central", "Harbour"])
            src, dst = random.sample(STATIONS[line], 2)
            t_class = random.choice(["Second Class", "First Class", "AC Local"])
            qty = random.randint(1, 15)
            _, msg, _ = sys.book_ticket(line, src, dst, t_class, qty, hour, simulate_payment_lag=lag)
            print(f"[{hour:02d}:00] {line}: {msg}")
            time.sleep(interval)
    except KeyboardInterrupt:
        flush_telemetry()
        print("\nStopped stream.")


def main():
    parser = argparse.ArgumentParser(description="Mumbai Local Ticketing Simulator -> Grafana OTLP")
    parser.add_argument("--auto", action="store_true", help="Continuously stream bookings to Grafana")
    parser.add_argument("--hour", type=int, default=datetime.now().hour, help="Simulated hour (0-23)")
    parser.add_argument("--interval", type=float, default=1.0, help="Seconds between auto bookings")
    parser.add_argument("--lag", action="store_true", help="Simulate payment latency spike")
    args = parser.parse_args()

    sys = TicketingSystem()
    hour = max(0, min(23, args.hour))
    sys.active_sim_hour = hour

    for line in ["Western", "Central", "Harbour"]:
        sys.emit_all_24h_metrics_to_grafana(line)

    print(f"Grafana OTLP Target: {GRAFANA_TARGET_DESC}")

    if args.auto:
        run_auto_stream(sys, hour, args.lag, max(0.1, args.interval))
        return

    print_status(sys, hour)
    try:
        while True:
            print("\nCommands: [b]ook | [burst] | [h]our <0-23> | [24h] <line> | [u]pi-skip | [s]tatus | [q]uit")
            cmd = input("> ").strip().lower()
            if cmd in ("q", "quit", "exit"):
                break
            elif cmd == "s":
                print_status(sys, hour)
            elif cmd.startswith("24h"):
                parts = cmd.split()
                line = parts[1].title() if len(parts) > 1 else "Western"
                print_24h_table(sys, line if line in STATIONS else "Western")
            elif cmd.startswith("h"):
                parts = cmd.split()
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    hour = max(0, min(23, int(parts[1])))
                    sys.active_sim_hour = hour
                    print_status(sys, hour)
                else:
                    print("Usage: h <0-23>")
            elif cmd == "u":
                sys.skip_upi_failure_check = not sys.skip_upi_failure_check
                print(f"Skip UPI failure check: {sys.skip_upi_failure_check}")
            elif cmd == "burst":
                line = input("Line (Western/Central/Harbour) [Western]: ").strip().title() or "Western"
                if line not in STATIONS:
                    line = "Western"
                count = _parse_int(input("Passengers count [1000]: "), default=1000, minimum=1)
                run_burst(sys, line, hour, count, args.lag)
                print_status(sys, hour)
            elif cmd == "b":
                line = input("Line (Western/Central/Harbour) [Western]: ").strip().title() or "Western"
                if line not in STATIONS:
                    line = "Western"
                t_class = input("Class (Second Class/First Class/AC Local) [Second Class]: ").strip() or "Second Class"
                qty = _parse_int(input("Tickets qty [1]: "), default=1, minimum=1)
                src, dst = STATIONS[line][0], STATIONS[line][-1]
                _, msg, _ = sys.book_ticket(line, src, dst, t_class, qty, hour, simulate_payment_lag=args.lag)
                print(msg)
                print_status(sys, hour)
    finally:
        flush_telemetry()


if __name__ == "__main__":
    main()
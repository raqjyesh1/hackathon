import argparse
import time
import random
from telemetry_engine import GRAFANA_TARGET_DESC, TicketingSystem, flush_telemetry

LINES = ["Western", "Central", "Harbour"]


def generate_hour_actual_booked(
    sys: TicketingSystem,
    line: str,
    hour: int,
    jitter_pct: float = 0.25,
    rng: random.Random | None = None,
) -> int:
    expected = sys.forecaster.get_weighted_expected_demand(hour, line)
    r = rng if rng is not None else random
    factor = r.uniform(1.0 - jitter_pct, 1.0 + jitter_pct)
    return max(0, int(round(expected * factor)))


def run_mode_pass(
    dynamic_allocation_enabled: bool,
    hours: list[int],
    delay: float,
    seed: int | None = None,
):
    sys = TicketingSystem(dynamic_allocation_enabled=dynamic_allocation_enabled)
    rng = random.Random(seed) if seed is not None else None
    mode_label = (
        "WITH 110%/150% Surge Scaling [run_mode=surge]"
        if dynamic_allocation_enabled
        else "WITHOUT 110%/150% Rule [run_mode=no_surge]"
    )
    print(f"\n--- {mode_label} ---")
    for h in hours:
        for line in LINES:
            requested = generate_hour_actual_booked(sys, line, h, rng=rng)
            rec = sys.ingest_hour_data(line, h, requested)
            print(
                f"[{rec['run_mode']:8s}] [{rec['hour_label']}] {line:7s} | "
                f"Req: {rec['requested_bookings']:4d} | Booked: {rec['actual_booked']:4d} | "
                f"Blocked(Full): {rec['stopped_full_trains']:4d} | "
                f"Cap: {rec['effective_capacity']:5d} ({rec['capacity_pct']}%) | {rec['train_action']}"
            )
        time.sleep(delay)


def run_cli_feeder(
    hours_to_feed: list[int] | None = None,
    delay: float = 1.0,
    run_surge: bool = True,
    run_no_surge: bool = True,
    seed: int = 42,
):
    hours = hours_to_feed if hours_to_feed is not None else list(range(6, 22))
    print(f"Telemetry Target: {GRAFANA_TARGET_DESC}")
    print("Feeding hourly actual bookings (1095-day EWMA model)...")
    try:
        if run_surge:
            run_mode_pass(True, hours, delay, seed=seed)
        if run_no_surge:
            run_mode_pass(False, hours, delay, seed=seed)
    except KeyboardInterrupt:
        print("\nFeeder stopped.")
    finally:
        flush_telemetry()


def main():
    parser = argparse.ArgumentParser(description="Mumbai Local Feeder -> Grafana OTLP (Surge & No-Surge)")
    parser.add_argument(
        "--only-surge",
        action="store_true",
        help="Run only WITH 110%% / 150%% surge scaling",
    )
    parser.add_argument(
        "--only-no-surge",
        action="store_true",
        help="Run only WITHOUT 110%% / 150%% surge rule",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Seconds between hours",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Seed so surge & no-surge see matching demand",
    )
    args = parser.parse_args()

    if args.only_surge and not args.only_no_surge:
        run_surge, run_no_surge = True, False
    elif args.only_no_surge and not args.only_surge:
        run_surge, run_no_surge = False, True
    else:
        run_surge, run_no_surge = True, True

    run_cli_feeder(
        delay=max(0.1, args.delay),
        run_surge=run_surge,
        run_no_surge=run_no_surge,
        seed=args.seed,
    )


if __name__ == "__main__":
    main()
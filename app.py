import os
import base64
import math
import time
import random
import numpy as np

from opentelemetry import trace, metrics
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter as HTTPSpanExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter as HTTPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter as GRPCSpanExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter as GRPCMetricExporter

LINE_SEEDS = {"Western": 1, "Central": 2, "Harbour": 3}


def _build_grafana_exporters():
    protocol = os.getenv("GRAFANA_OTLP_PROTOCOL", "http/protobuf").strip().lower()
    endpoint = os.getenv("GRAFANA_OTLP_ENDPOINT", "http://localhost:4318").strip().rstrip("/")

    headers = {}
    auth_header = os.getenv("GRAFANA_OTLP_AUTH_HEADER", "").strip()
    instance_id = os.getenv("GRAFANA_CLOUD_INSTANCE_ID", "").strip()
    api_key = os.getenv("GRAFANA_CLOUD_API_KEY", "").strip()

    if auth_header:
        headers["Authorization"] = auth_header
    elif instance_id and api_key:
        token = base64.b64encode(f"{instance_id}:{api_key}".encode("utf-8")).decode("utf-8")
        headers["Authorization"] = f"Basic {token}"

    if protocol == "grpc":
        grpc_endpoint = endpoint if "://" in endpoint else f"http://{endpoint}"
        return (
            GRPCSpanExporter(endpoint=grpc_endpoint, insecure=True, headers=headers or None),
            GRPCMetricExporter(endpoint=grpc_endpoint, insecure=True, headers=headers or None),
            f"{grpc_endpoint} (gRPC)",
        )

    traces_url = endpoint if endpoint.endswith("/v1/traces") else f"{endpoint}/v1/traces"
    metrics_url = endpoint if endpoint.endswith("/v1/metrics") else f"{endpoint}/v1/metrics"
    return (
        HTTPSpanExporter(endpoint=traces_url, headers=headers or None),
        HTTPMetricExporter(endpoint=metrics_url, headers=headers or None),
        f"{endpoint} (HTTP/protobuf)",
    )


resource = Resource.create({
    "service.name": "mumbai-local-ticketing",
    "service.version": "3.0.0",
    "deployment.environment": os.getenv("GRAFANA_ENV", "grafana-sim"),
})

span_exporter, metric_exporter, GRAFANA_TARGET_DESC = _build_grafana_exporters()

trace_provider = TracerProvider(resource=resource)
trace_provider.add_span_processor(BatchSpanProcessor(span_exporter))
trace.set_tracer_provider(trace_provider)
tracer = trace.get_tracer(__name__)

metric_reader = PeriodicExportingMetricReader(
    metric_exporter,
    export_interval_millis=3000,
)
meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
metrics.set_meter_provider(meter_provider)
meter = metrics.get_meter(__name__)


def flush_telemetry():
    try:
        trace_provider.force_flush(timeout_millis=3000)
        meter_provider.force_flush(timeout_millis=3000)
    except Exception:
        pass


tickets_sold_counter = meter.create_counter(
    name="local_tickets_sold_total",
    description="Total tickets sold per line and class",
    unit="1",
)
payment_failures_counter = meter.create_counter(
    name="local_payment_failures_total",
    description="Total failed payment transactions",
    unit="1",
)
oversell_events_counter = meter.create_counter(
    name="local_oversell_flags_total",
    description="Actual bookings exceeding expected-driven train capacity",
    unit="1",
)
crowd_density_gauge = meter.create_up_down_counter(
    name="local_hourly_crowd_count",
    description="Live ticket buyers added in the active hour",
    unit="passengers",
)
expected_demand_gauge = meter.create_gauge(
    name="local_expected_demand_users",
    description="3-year EWMA expected hourly bookings",
    unit="passengers",
)
actual_bookings_gauge = meter.create_gauge(
    name="local_actual_bookings_users",
    description="Simulated plus live actual hourly bookings",
    unit="passengers",
)
active_trains_gauge = meter.create_gauge(
    name="local_active_trains_per_hour",
    description="Active trains allocated per hour from expected demand",
    unit="trains",
)
effective_capacity_gauge = meter.create_gauge(
    name="local_effective_capacity_users",
    description="Total hourly capacity driven by expected demand",
    unit="passengers",
)


class DemandForecaster:
    def __init__(self, actual_jitter_pct: float = 0.18):
        self.days = 1095
        self.actual_jitter_pct = actual_jitter_pct
        self.base_curve = np.array([
            50, 20, 10, 15, 120, 450, 1200, 2800, 4500, 5200, 3800, 2400,
            2100, 2200, 2500, 2900, 3600, 4900, 5500, 4800, 3200, 1900, 900, 250
        ])
        self._expected_cache = {}
        self._actual_baseline_cache = {}

    def get_weighted_expected_demand(self, hour: int, line: str) -> float:
        hour = max(0, min(23, int(hour)))
        key = (line, hour)
        if key in self._expected_cache:
            return self._expected_cache[key]

        line_multiplier = {"Western": 1.2, "Central": 1.3, "Harbour": 0.8}.get(line, 1.0)
        base = self.base_curve[hour] * line_multiplier

        seed_id = LINE_SEEDS.get(line, 99)
        rng = np.random.default_rng(seed=seed_id * 100 + hour)
        trend = np.linspace(0.85, 1.15, self.days)
        noise = rng.normal(1.0, 0.08, self.days)
        series = base * trend * noise

        alpha = 0.015
        weights = np.array([(1 - alpha) ** (self.days - 1 - i) for i in range(self.days)])
        weights /= weights.sum()

        expected = round(float(np.dot(series, weights)), 2)
        self._expected_cache[key] = expected
        return expected

    def get_simulated_actual_baseline(self, hour: int, line: str, expected_users: float) -> int:
        hour = max(0, min(23, int(hour)))
        key = (line, hour)
        if key in self._actual_baseline_cache:
            return self._actual_baseline_cache[key]

        seed_id = LINE_SEEDS.get(line, 99)
        rng = np.random.default_rng(seed=seed_id * 1000 + hour + 77)
        factor = float(rng.uniform(1.0 - self.actual_jitter_pct, 1.0 + self.actual_jitter_pct))
        sim_actual = max(0, int(round(expected_users * factor)))
        self._actual_baseline_cache[key] = sim_actual
        return sim_actual

    def reseed_actuals(self):
        self._actual_baseline_cache.clear()


class TicketingSystem:
    def __init__(self):
        self.forecaster = DemandForecaster()
        self.base_trains_per_hour = {"Western": 15, "Central": 16, "Harbour": 10}
        self.safe_capacity_per_train = 250
        self.min_trains_per_hour = 2
        self.max_trains_per_hour = 40
        self.dynamic_allocation_enabled = True
        self.skip_upi_failure_check = False
        self.active_sim_hour = 9
        self.hourly_bookings = {"Western": 0, "Central": 0, "Harbour": 0}
        self.total_tickets_sold = {"Western": 0, "Central": 0, "Harbour": 0}
        self.payment_failures = {"Western": 0, "Central": 0, "Harbour": 0}
        self.oversell_events = {"Western": 0, "Central": 0, "Harbour": 0}

    def get_actual_bookings_for_hour(self, line: str, hour: int) -> int:
        hour = max(0, min(23, int(hour)))
        expected = self.forecaster.get_weighted_expected_demand(hour, line)
        sim_base = self.forecaster.get_simulated_actual_baseline(hour, line, expected)
        live_add = self.hourly_bookings[line] if hour == self.active_sim_hour else 0
        return max(0, sim_base + live_add)

    def compute_tiered_allocation(self, line: str, hour: int) -> dict:
        hour = max(0, min(23, int(hour)))
        expected = self.forecaster.get_weighted_expected_demand(hour, line)
        actual_bookings = self.get_actual_bookings_for_hour(line, hour)
        base_trains = self.base_trains_per_hour[line]
        baseline_capacity = base_trains * self.safe_capacity_per_train
        tier1_threshold = baseline_capacity * 1.10

        exceeds_100_by_expected = expected > baseline_capacity
        exceeds_110_by_expected = expected > tier1_threshold

        if not self.dynamic_allocation_enabled:
            tier_mode = "STATIC (100%)"
            capacity_multiplier = 1.0
            active_trains = base_trains
            max_capacity = baseline_capacity
        elif exceeds_110_by_expected:
            tier_mode = "TIER 2 SURGE (150%)"
            capacity_multiplier = 1.50
            per_train_cap = self.safe_capacity_per_train * capacity_multiplier
            target_space = expected * 1.50
            needed_trains = math.ceil(target_space / max(per_train_cap, 1))
            active_trains = max(base_trains, min(self.max_trains_per_hour, needed_trains))
            max_capacity = int(round(active_trains * per_train_cap))
        elif exceeds_100_by_expected:
            tier_mode = "TIER 1 EXPECTED SURGE (110%)"
            capacity_multiplier = 1.10
            per_train_cap = self.safe_capacity_per_train * capacity_multiplier
            target_space = expected * 1.10
            needed_trains = math.ceil(target_space / max(per_train_cap, 1))
            active_trains = max(base_trains, min(self.max_trains_per_hour, needed_trains))
            max_capacity = int(round(active_trains * per_train_cap))
        else:
            tier_mode = "STANDARD (100%)"
            capacity_multiplier = 1.0
            active_trains = base_trains
            max_capacity = baseline_capacity

        train_delta = active_trains - base_trains
        return {
            "expected_users": expected,
            "actual_bookings": actual_bookings,
            "base_trains": base_trains,
            "baseline_capacity": baseline_capacity,
            "active_trains": active_trains,
            "train_delta": train_delta,
            "capacity_multiplier": capacity_multiplier,
            "capacity_pct": int(round(capacity_multiplier * 100)),
            "effective_capacity": max_capacity,
            "tier_mode": tier_mode,
        }

    def get_hourly_schedule_plan(self, line: str) -> list[dict]:
        return [
            {
                "hour": h,
                "hour_label": f"{h:02d}:00",
                **self.compute_tiered_allocation(line, h),
            }
            for h in range(24)
        ]

    def emit_schedule_metrics_to_grafana(self, line: str, hour: int):
        tier = self.compute_tiered_allocation(line, hour)
        attrs = {"line": line, "hour": str(hour), "tier_mode": tier["tier_mode"]}
        expected_demand_gauge.set(tier["expected_users"], attrs)
        actual_bookings_gauge.set(tier["actual_bookings"], attrs)
        active_trains_gauge.set(tier["active_trains"], attrs)
        effective_capacity_gauge.set(tier["effective_capacity"], attrs)

    def emit_all_24h_metrics_to_grafana(self, line: str):
        for h in range(24):
            self.emit_schedule_metrics_to_grafana(line, h)

    def evaluate_flags(self, line: str, hour: int) -> dict:
        self.active_sim_hour = max(0, min(23, int(hour)))
        tier = self.compute_tiered_allocation(line, self.active_sim_hour)
        actual_buyers = tier["actual_bookings"]
        expected_demand = tier["expected_users"]
        max_capacity = tier["effective_capacity"]
        delta = tier["train_delta"]

        crowd_ratio = actual_buyers / max(expected_demand, 1)
        if crowd_ratio >= 1.1:
            crowd_flag = "HIGH SURGE (Actual >= 110% of Expected)"
        elif crowd_ratio >= 0.85:
            crowd_flag = "MODERATE CROWD (Approaching Expected)"
        else:
            crowd_flag = "NORMAL FLOW"

        oversold_count = max(0, actual_buyers - max_capacity)
        is_overselling = actual_buyers > max_capacity
        oversell_flag = (
            f"OVERSELLING (+{oversold_count} over {tier['capacity_pct']}% expected-cap)"
            if is_overselling
            else f"WITHIN {tier['capacity_pct']}% EXPECTED-CAP"
        )

        if delta > 0:
            allocation_action = f"ADD +{delta} trains ({tier['base_trains']} -> {tier['active_trains']}/hr | {tier['capacity_pct']}% cap)"
        elif delta < 0:
            allocation_action = f"REDUCE {delta} trains ({tier['base_trains']} -> {tier['active_trains']}/hr | {tier['capacity_pct']}% cap)"
        else:
            allocation_action = f"KEEP BASELINE ({tier['active_trains']}/hr | {tier['capacity_pct']}% cap)"

        return {
            "current_buyers": actual_buyers,
            "live_added_buyers": self.hourly_bookings[line],
            "expected_demand": expected_demand,
            "baseline_capacity": tier["baseline_capacity"],
            "max_capacity": max_capacity,
            "active_trains": tier["active_trains"],
            "base_trains": tier["base_trains"],
            "train_delta": delta,
            "capacity_pct": tier["capacity_pct"],
            "tier_mode": tier["tier_mode"],
            "allocation_action": allocation_action,
            "crowd_flag": crowd_flag,
            "oversell_flag": oversell_flag,
            "is_overselling": is_overselling,
            "utilization_pct": round((actual_buyers / max(max_capacity, 1)) * 100, 1),
        }

    def book_ticket(
        self,
        line: str,
        source: str,
        dest: str,
        ticket_class: str,
        qty: int,
        hour: int,
        simulate_payment_lag: bool = False,
        force_success: bool = False,
        skip_upi_failure_check: bool = False,
    ):
        qty = max(1, int(qty))
        self.active_sim_hour = max(0, min(23, int(hour)))
        attributes = {
            "line": line,
            "source": source,
            "destination": dest,
            "class": ticket_class,
        }

        with tracer.start_as_current_span("ticket_booking_workflow", attributes=attributes) as root_span:
            with tracer.start_as_current_span("check_capacity_and_demand") as cap_span:
                status = self.evaluate_flags(line, self.active_sim_hour)
                self.emit_schedule_metrics_to_grafana(line, self.active_sim_hour)
                cap_span.set_attribute("demand.weighted_3yr_mean", status["expected_demand"])
                cap_span.set_attribute("bookings.actual", status["current_buyers"])
                cap_span.set_attribute("capacity.max_hourly", status["max_capacity"])
                cap_span.set_attribute("capacity.tier_pct", status["capacity_pct"])
                cap_span.set_attribute("trains.active_per_hour", status["active_trains"])
                cap_span.set_attribute("flag.is_overselling", status["is_overselling"])

            with tracer.start_as_current_span("process_upi_payment") as pay_span:
                time.sleep(random.uniform(0.8, 1.5) if simulate_payment_lag else random.uniform(0.05, 0.15))

                ignore_upi_skips = force_success or skip_upi_failure_check or self.skip_upi_failure_check
                failure_chance = 0.20 if status["is_overselling"] else 0.05
                if not ignore_upi_skips and random.random() < failure_chance:
                    pay_span.set_status(trace.Status(trace.StatusCode.ERROR, "UPI Gateway Timeout"))
                    root_span.set_status(trace.Status(trace.StatusCode.ERROR, "Booking Failed at Payment"))
                    self.payment_failures[line] += 1
                    payment_failures_counter.add(1, attributes)
                    return (
                        False,
                        "Payment Failed: UPI Gateway Timeout",
                        self.evaluate_flags(line, self.active_sim_hour),
                    )

            with tracer.start_as_current_span("issue_uts_ticket"):
                self.hourly_bookings[line] += qty
                self.total_tickets_sold[line] += qty
                tickets_sold_counter.add(qty, attributes)
                crowd_density_gauge.add(qty, {"line": line})

                updated_status = self.evaluate_flags(line, self.active_sim_hour)
                self.emit_schedule_metrics_to_grafana(line, self.active_sim_hour)
                if updated_status["is_overselling"]:
                    self.oversell_events[line] += qty
                    oversell_events_counter.add(qty, {"line": line})
                    root_span.add_event(
                        "OVERSOLD_TRAIN_CAPACITY_BREACHED",
                        {
                            "oversold_by": updated_status["current_buyers"] - updated_status["max_capacity"],
                            "tier_pct": updated_status["capacity_pct"],
                        },
                    )

                return (
                    True,
                    f"Booked {qty}x {ticket_class} ticket(s) ({source} -> {dest})",
                    updated_status,
                )
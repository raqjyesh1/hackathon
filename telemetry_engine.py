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


def _is_export_enabled() -> bool:
    val = os.getenv("GRAFANA_EXPORT_ENABLED", "true").strip().lower()
    return val not in ("0", "false", "no", "off")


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
    "service.version": "4.4.0",
    "deployment.environment": os.getenv("GRAFANA_ENV", "grafana-stream"),
})

EXPORT_ENABLED = _is_export_enabled()

trace_provider = TracerProvider(resource=resource)
if EXPORT_ENABLED:
    span_exporter, metric_exporter, GRAFANA_TARGET_DESC = _build_grafana_exporters()
    trace_provider.add_span_processor(BatchSpanProcessor(span_exporter))
    metric_reader = PeriodicExportingMetricReader(metric_exporter, export_interval_millis=3000)
    meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
else:
    GRAFANA_TARGET_DESC = "DISABLED (local-only mode)"
    meter_provider = MeterProvider(resource=resource)

trace.set_tracer_provider(trace_provider)
tracer = trace.get_tracer(__name__)

metrics.set_meter_provider(meter_provider)
meter = metrics.get_meter(__name__)


def flush_telemetry():
    if not EXPORT_ENABLED:
        return
    try:
        trace_provider.force_flush(timeout_millis=3000)
        meter_provider.force_flush(timeout_millis=3000)
    except Exception:
        pass


tickets_sold_counter = meter.create_counter(
    name="local_tickets_sold_total",
    description="Total tickets booked per streamed hour, line, class, and run_mode",
    unit="1",
)
payment_failures_counter = meter.create_counter(
    name="local_payment_failures_total",
    description="Total failed payment transactions",
    unit="1",
)
oversell_events_counter = meter.create_counter(
    name="local_oversell_flags_total",
    description="Events where requested bookings exceeded train capacity",
    unit="1",
)
bookings_stopped_full_trains_counter = meter.create_counter(
    name="local_bookings_stopped_full_trains_total",
    description="Ticket sales blocked because trains are full / overfilled",
    unit="passengers",
)
expected_demand_gauge = meter.create_gauge(
    name="local_expected_demand_users",
    description="3-year EWMA expected hourly bookings",
    unit="passengers",
)
actual_bookings_gauge = meter.create_gauge(
    name="local_actual_bookings_users",
    description="Accepted bookings for the streamed hour",
    unit="passengers",
)
requested_bookings_gauge = meter.create_gauge(
    name="local_requested_bookings_users",
    description="Requested ticket bookings before train-full cap",
    unit="passengers",
)
active_trains_gauge = meter.create_gauge(
    name="local_active_trains_per_hour",
    description="Active trains allocated for the hour",
    unit="trains",
)
effective_capacity_gauge = meter.create_gauge(
    name="local_effective_capacity_users",
    description="Total hourly passenger capacity",
    unit="passengers",
)


class DemandForecaster:
    def __init__(self):
        self.days = 1095
        self.base_curve = np.array([
            50, 20, 10, 15, 120, 450, 1200, 2800, 4500, 5200, 3800, 2400,
            2100, 2200, 2500, 2900, 3600, 4900, 5500, 4800, 3200, 1900, 900, 250
        ])
        self._expected_cache = {}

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


class TicketingSystem:
    def __init__(self, dynamic_allocation_enabled: bool = True):
        self.forecaster = DemandForecaster()
        self.base_trains_per_hour = {"Western": 15, "Central": 16, "Harbour": 10}
        self.safe_capacity_per_train = 250
        self.min_trains_per_hour = 2
        self.max_trains_per_hour = 40
        self.dynamic_allocation_enabled = bool(dynamic_allocation_enabled)
        self.skip_upi_failure_check = False

        self.streamed_hours: dict[str, dict[int, dict]] = {
            "Western": {},
            "Central": {},
            "Harbour": {},
        }
        self.latest_hour: dict[str, int | None] = {
            "Western": None,
            "Central": None,
            "Harbour": None,
        }

    @property
    def run_mode(self) -> str:
        return "surge" if self.dynamic_allocation_enabled else "no_surge"

    def compute_capacity_for_expected(self, line: str, hour: int, expected_users: float) -> dict:
        base_trains = self.base_trains_per_hour[line]
        baseline_capacity = base_trains * self.safe_capacity_per_train
        tier1_threshold = baseline_capacity * 1.10

        if not self.dynamic_allocation_enabled:
            tier_mode = "NO_SURGE_STATIC (100%)"
            capacity_multiplier = 1.0
            active_trains = base_trains
            max_capacity = baseline_capacity
        elif expected_users > tier1_threshold:
            tier_mode = "TIER 2 SURGE (150%)"
            capacity_multiplier = 1.50
            per_train_cap = self.safe_capacity_per_train * capacity_multiplier
            target_space = expected_users * 1.50
            needed_trains = math.ceil(target_space / max(per_train_cap, 1))
            active_trains = max(base_trains, min(self.max_trains_per_hour, needed_trains))
            max_capacity = int(round(active_trains * per_train_cap))
        elif expected_users > baseline_capacity:
            tier_mode = "TIER 1 EXPECTED SURGE (110%)"
            capacity_multiplier = 1.10
            per_train_cap = self.safe_capacity_per_train * capacity_multiplier
            target_space = expected_users * 1.10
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
            "expected_users": expected_users,
            "base_trains": base_trains,
            "baseline_capacity": baseline_capacity,
            "active_trains": active_trains,
            "train_delta": train_delta,
            "capacity_multiplier": capacity_multiplier,
            "capacity_pct": int(round(capacity_multiplier * 100)),
            "effective_capacity": max_capacity,
            "tier_mode": tier_mode,
        }

    def ingest_hour_data(
        self,
        line: str,
        hour: int,
        actual_booked: int,
        ticket_class: str = "Second Class",
        simulate_payment_lag: bool = False,
        force_success: bool = False,
    ) -> dict:
        hour = max(0, min(23, int(hour)))
        requested_bookings = max(0, int(actual_booked))
        expected = self.forecaster.get_weighted_expected_demand(hour, line)
        cap = self.compute_capacity_for_expected(line, hour, expected)

        stopped_full_trains = max(0, requested_bookings - cap["effective_capacity"])
        accepted_bookings = min(requested_bookings, cap["effective_capacity"])
        is_overselling = stopped_full_trains > 0

        attrs = {
            "line": line,
            "hour": f"{hour:02d}:00",
            "class": ticket_class,
            "tier_mode": cap["tier_mode"],
            "run_mode": self.run_mode,
        }

        with tracer.start_as_current_span("stream_hour_ticketing", attributes=attrs) as span:
            time.sleep(random.uniform(0.25, 0.5) if simulate_payment_lag else 0.02)

            ignore_upi = force_success or self.skip_upi_failure_check
            fail_prob = 0.20 if is_overselling else 0.05
            payment_failed = (not ignore_upi) and (random.random() < fail_prob)

            if payment_failed:
                span.set_status(trace.Status(trace.StatusCode.ERROR, "UPI Gateway Timeout"))
                if EXPORT_ENABLED:
                    payment_failures_counter.add(1, attrs)

            prev_rec = self.streamed_hours[line].get(hour, {})
            prev_accepted = prev_rec.get("actual_booked", 0)
            prev_stopped = prev_rec.get("stopped_full_trains", 0)

            delta_accepted = max(0, accepted_bookings - prev_accepted)
            delta_stopped = max(0, stopped_full_trains - prev_stopped)

            oversell_flag = (
                f"TRAINS FULL: BLOCKED {stopped_full_trains} sales (cap {cap['effective_capacity']})"
                if is_overselling
                else f"WITHIN {cap['capacity_pct']}% CAP"
            )
            train_action = (
                f"ADDED +{cap['train_delta']} trains ({cap['base_trains']} -> {cap['active_trains']}/hr)"
                if cap["train_delta"] > 0
                else f"NO SURGE / BASELINE ({cap['active_trains']}/hr)"
            )

            record = {
                "run_mode": self.run_mode,
                "hour": hour,
                "hour_label": f"{hour:02d}:00",
                "expected_users": expected,
                "requested_bookings": requested_bookings,
                "actual_booked": accepted_bookings,
                "stopped_full_trains": stopped_full_trains,
                "base_trains": cap["base_trains"],
                "active_trains": cap["active_trains"],
                "train_delta": cap["train_delta"],
                "capacity_pct": cap["capacity_pct"],
                "effective_capacity": cap["effective_capacity"],
                "tier_mode": cap["tier_mode"],
                "is_overselling": is_overselling,
                "oversold_by": stopped_full_trains,
                "oversell_flag": oversell_flag,
                "train_action": train_action,
                "payment_failed": payment_failed,
            }

            self.streamed_hours[line][hour] = record
            self.latest_hour[line] = hour

            if EXPORT_ENABLED:
                expected_demand_gauge.set(expected, attrs)
                actual_bookings_gauge.set(accepted_bookings, attrs)
                requested_bookings_gauge.set(requested_bookings, attrs)
                active_trains_gauge.set(cap["active_trains"], attrs)
                effective_capacity_gauge.set(cap["effective_capacity"], attrs)
                if delta_accepted > 0:
                    tickets_sold_counter.add(delta_accepted, attrs)
                if delta_stopped > 0:
                    bookings_stopped_full_trains_counter.add(delta_stopped, attrs)
                if is_overselling:
                    oversell_events_counter.add(1, attrs)

            span.set_attribute("run.mode", self.run_mode)
            span.set_attribute("demand.expected", expected)
            span.set_attribute("bookings.requested", requested_bookings)
            span.set_attribute("bookings.accepted", accepted_bookings)
            span.set_attribute("bookings.stopped_full_trains", stopped_full_trains)
            span.set_attribute("trains.active", cap["active_trains"])
            span.set_attribute("capacity.effective", cap["effective_capacity"])
            span.set_attribute("flag.trains_full", is_overselling)

            return record

    def get_streamed_points(self, line: str) -> list[dict]:
        return [self.streamed_hours[line][h] for h in sorted(self.streamed_hours[line].keys())]

    def reset_stream(self):
        for line in self.streamed_hours:
            self.streamed_hours[line].clear()
            self.latest_hour[line] = None
import csv
import math
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = PROJECT_ROOT / "results"
REPORT_DIR = PROJECT_ROOT / "documentation"
HOUSES = (1, 2, 3)
CASE_ORDER = (
    ("Constant power", "const_P", "0 / 0 / 1"),
    ("Constant current", "const_I", "0 / 1 / 0"),
    ("Constant impedance", "const_Z", "1 / 0 / 0"),
    ("Mixed ZIP", "mixed_ZIP", "0.4 / 0.3 / 0.3"),
)
NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)")


@dataclass(frozen=True)
class ServiceSample:
    timestamp: datetime
    real_power_w: float
    reactive_power_var: float
    voltages_v: tuple[float, float]


@dataclass(frozen=True)
class CaseMetrics:
    label: str
    case_name: str
    zip_fractions: str
    peak_coincident_kva: float
    minimum_service_voltage_v: float
    daily_energy_kwh: float


def parse_voltage(value: str, path: Path, column: str) -> float:
    raw = value.strip()
    try:
        if "d" in raw.lower():
            match = NUMBER.match(raw)
            if match is None:
                raise ValueError
            return abs(float(match.group()))
        if "j" in raw.lower():
            return abs(complex(raw))
        return abs(float(raw))
    except ValueError as error:
        raise ValueError(f"Invalid voltage in '{column}' in {path}: {value}") from error


def read_service_recorder(path: Path) -> list[ServiceSample]:
    lines = path.read_text(encoding="utf-8").splitlines()
    header_line = next(
        (
            line[1:].strip()
            for line in lines
            if line.startswith("#") and line[1:].strip().startswith("timestamp,")
        ),
        None,
    )
    if header_line is None:
        raise ValueError(f"No '# timestamp,...' recorder header found in {path}")

    columns = [column.strip() for column in next(csv.reader([header_line]))]
    required = {
        "timestamp",
        "measured_real_power",
        "measured_reactive_power",
        "measured_voltage_1",
        "measured_voltage_2",
    }
    missing = required.difference(columns)
    if missing:
        raise ValueError(f"Missing columns in {path}: {', '.join(sorted(missing))}")

    data_lines = [line for line in lines if line.strip() and not line.startswith("#")]
    if not data_lines:
        raise ValueError(f"No recorder rows found in {path}")

    samples = []
    for row in csv.DictReader(data_lines, fieldnames=columns):
        timestamp_parts = row["timestamp"].split()
        if len(timestamp_parts) < 2:
            raise ValueError(f"Invalid timestamp '{row['timestamp']}' in {path}")
        timestamp = datetime.strptime(
            " ".join(timestamp_parts[:2]), "%Y-%m-%d %H:%M:%S"
        )
        try:
            real_power = float(row["measured_real_power"])
            reactive_power = float(row["measured_reactive_power"])
        except (TypeError, ValueError) as error:
            raise ValueError(f"Invalid meter power value in {path}") from error
        samples.append(
            ServiceSample(
                timestamp=timestamp,
                real_power_w=real_power,
                reactive_power_var=reactive_power,
                voltages_v=(
                    parse_voltage(row["measured_voltage_1"], path, "measured_voltage_1"),
                    parse_voltage(row["measured_voltage_2"], path, "measured_voltage_2"),
                ),
            )
        )

    if len({sample.timestamp for sample in samples}) != len(samples):
        raise ValueError(f"Duplicate timestamps found in {path}")
    return samples


def analyze_case(
    label: str,
    case_name: str,
    zip_fractions: str,
    rating_kva: str,
) -> CaseMetrics:
    recorders = {
        house: RESULTS_DIR / f"out_{case_name}_{rating_kva}kVA_m{house}.csv"
        for house in HOUSES
    }
    for path in recorders.values():
        if not path.is_file():
            raise FileNotFoundError(f"Required service-meter recorder not found: {path}")

    services = {
        house: read_service_recorder(path) for house, path in recorders.items()
    }
    reference = services[HOUSES[0]]
    reference_timestamps = [sample.timestamp for sample in reference]
    for house in HOUSES[1:]:
        if [sample.timestamp for sample in services[house]] != reference_timestamps:
            raise ValueError(
                f"Service recorder timestamps do not align for {case_name}, "
                f"house {house}"
            )

    if len(reference) != 1440:
        raise ValueError(
            f"{case_name} must contain 1440 one-minute samples; found {len(reference)}"
        )
    if any(
        (current - previous).total_seconds() != 60
        for previous, current in zip(reference_timestamps, reference_timestamps[1:])
    ):
        raise ValueError(f"{case_name} does not have a uniform 60-second interval")
    if (
        reference_timestamps[0].hour != 0
        or reference_timestamps[0].minute != 0
        or reference_timestamps[0].second != 0
        or reference_timestamps[-1].hour != 23
        or reference_timestamps[-1].minute != 59
        or reference_timestamps[-1].second != 0
        or reference_timestamps[-1].date() != reference_timestamps[0].date()
    ):
        raise ValueError(f"{case_name} does not cover exactly one full recorded day")

    interval_hours = 60 / 3600
    peak_apparent_va = 0.0
    minimum_voltage = math.inf
    daily_energy_wh = 0.0
    for index in range(len(reference)):
        real_power = sum(services[house][index].real_power_w for house in HOUSES)
        reactive_power = sum(
            services[house][index].reactive_power_var for house in HOUSES
        )
        peak_apparent_va = max(
            peak_apparent_va, math.hypot(real_power, reactive_power)
        )
        minimum_voltage = min(
            minimum_voltage,
            *(
                voltage
                for house in HOUSES
                for voltage in services[house][index].voltages_v
            ),
        )
        daily_energy_wh += real_power * interval_hours

    return CaseMetrics(
        label=label,
        case_name=case_name,
        zip_fractions=zip_fractions,
        peak_coincident_kva=peak_apparent_va / 1000,
        minimum_service_voltage_v=minimum_voltage,
        daily_energy_kwh=daily_energy_wh / 1000,
    )


def percentage_change(value: float, baseline: float) -> float:
    return (value - baseline) / baseline * 100 if baseline else 0.0


def build_report(metrics: list[CaseMetrics], rating_kva: str) -> str:
    baseline = next(case for case in metrics if case.case_name == "const_P")
    rows = [
        "| ZIP case | Z / I / P fractions | Peak coincident apparent power (kVA) | "
        "Minimum service voltage (V) | Daily service energy (kWh) |",
        "|---|---:|---:|---:|---:|",
    ]
    for case in metrics:
        rows.append(
            f"| {case.label} | {case.zip_fractions} | "
            f"{case.peak_coincident_kva:.3f} | "
            f"{case.minimum_service_voltage_v:.3f} | "
            f"{case.daily_energy_kwh:.3f} |"
        )

    highest_peak = max(metrics, key=lambda case: case.peak_coincident_kva)
    lowest_peak = min(metrics, key=lambda case: case.peak_coincident_kva)
    highest_energy = max(metrics, key=lambda case: case.daily_energy_kwh)
    lowest_energy = min(metrics, key=lambda case: case.daily_energy_kwh)
    highest_voltage = max(metrics, key=lambda case: case.minimum_service_voltage_v)
    lowest_voltage = min(metrics, key=lambda case: case.minimum_service_voltage_v)
    voltage_range = (
        highest_voltage.minimum_service_voltage_v
        - lowest_voltage.minimum_service_voltage_v
    )
    nominal_voltage_deviation = 120 - lowest_voltage.minimum_service_voltage_v

    explanations = [
        f"- **Peak apparent power:** {highest_peak.label} is highest at "
        f"{highest_peak.peak_coincident_kva:.3f} kVA; {lowest_peak.label} is "
        f"lowest at {lowest_peak.peak_coincident_kva:.3f} kVA "
        f"({percentage_change(lowest_peak.peak_coincident_kva, highest_peak.peak_coincident_kva):.2f}% "
        "from the highest case).",
        f"- **Minimum service voltage:** {highest_voltage.label} has the highest "
        f"minimum at {highest_voltage.minimum_service_voltage_v:.3f} V, while "
        f"{lowest_voltage.label} has the lowest at "
        f"{lowest_voltage.minimum_service_voltage_v:.3f} V.",
        f"- **Daily service energy:** {highest_energy.label} is highest at "
        f"{highest_energy.daily_energy_kwh:.3f} kWh; {lowest_energy.label} is "
        f"lowest at {lowest_energy.daily_energy_kwh:.3f} kWh "
        f"({percentage_change(lowest_energy.daily_energy_kwh, highest_energy.daily_energy_kwh):.2f}% "
        "from the highest case).",
        f"- **Why the differences are small:** minimum service voltage spans only "
        f"{voltage_range:.3f} V across cases. The lowest value is "
        f"{nominal_voltage_deviation:.3f} V below the 120 V nominal level, so the "
        "voltage-dependent portions of the ZIP loads remain close to their "
        "nominal-voltage demand.",
    ]

    return "\n".join(
        [
            "# Four-case ZIP load comparison",
            "",
            f"All cases use the same one-day household profiles, explicit water-heater "
            f"objects and water draws, model initial conditions, and feeder/service "
            f"configuration. Transformer rating: {rating_kva} kVA.",
            "",
            "The ZIP model is applied only to the three `triplex_load` objects. "
            "Water heaters remain explicit residential objects and their electrical "
            "demand is included in the service-meter measurements; their operation "
            "can respond to voltage changes.",
            "",
            "The household input profile is converted from real kW to base VA as "
            "`P_kW * 1000 / 0.95` for `base_power_12`. This gives the same nominal "
            "real-power profile at 120 V across cases. ZIP component power factors "
            "are all set to 0.95 lagging as a study assumption, not inferred from "
            "the profile data.",
            "",
            "## Comparison",
            "",
            *rows,
            "",
            "Peak coincident apparent power is the maximum over the day of "
            "`sqrt((sum service real power)^2 + (sum service reactive power)^2)`. "
            "Minimum voltage is the lowest magnitude across both measured service "
            "legs for all three houses. Daily energy is the integrated real power "
            "from all three service meters over the 1,440 one-minute samples.",
            "",
            "## Observed differences and voltage dependence",
            "",
            *explanations,
            "- At nominal voltage, all four ZIP compositions represent the same "
            "input real-power profile and 0.95 lagging power factor. Their measured "
            "results differ because the ZIP components respond differently to "
            "voltage: constant-power demand holds real power approximately fixed "
            "and draws more current as voltage falls; constant-current demand "
            "changes real power roughly in proportion to voltage; constant-impedance "
            "demand changes real power roughly with voltage squared. The mixed case "
            "combines these effects in the specified 40/30/30 fractions.",
            "- These voltage responses alter coincident demand, voltage drop, and "
            "daily energy. The direction and size of the observed differences depend "
            "on the operating voltages and feeder impedances. The table measures "
            "total service-meter load, including explicit water heaters; any "
            "water-heater output change is a response of the fixed heater model, "
            "not a replacement by ZIP loads.",
            "",
        ]
    )


def write_summary_csv(metrics: list[CaseMetrics], output_path: Path) -> None:
    with output_path.open("w", newline="", encoding="utf-8") as output_file:
        writer = csv.writer(output_file)
        writer.writerow(
            [
                "case",
                "zip_fractions_Z_I_P",
                "peak_coincident_apparent_power_kVA",
                "minimum_service_voltage_V",
                "daily_service_energy_kWh",
            ]
        )
        for case in metrics:
            writer.writerow(
                [
                    case.label,
                    case.zip_fractions,
                    f"{case.peak_coincident_kva:.6f}",
                    f"{case.minimum_service_voltage_v:.6f}",
                    f"{case.daily_energy_kwh:.6f}",
                ]
            )


def main() -> None:
    rating_kva = "400"
    metrics = [
        analyze_case(label, case_name, fractions, rating_kva)
        for label, case_name, fractions in CASE_ORDER
    ]
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = REPORT_DIR / "zip_case_comparison.md"
    summary_path = RESULTS_DIR / "zip_case_comparison.csv"
    report_path.write_text(build_report(metrics, rating_kva), encoding="utf-8")
    write_summary_csv(metrics, summary_path)
    print(f"Saved comparison table and explanation to {report_path}")
    print(f"Saved numerical summary to {summary_path}")


if __name__ == "__main__":
    main()

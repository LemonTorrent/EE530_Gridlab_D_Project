import csv
import html
import re
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = PROJECT_ROOT / "results"
FIGURES_DIR = PROJECT_ROOT / "figures"
SOURCE_FILE = re.compile(
    r"out_(?P<case>.+)_(?P<rating>\d+(?:\.\d+)?)kVA_xfmr\.csv"
)
HOUSES = (1, 2, 3)


def write_comparison_plot(
    run_name: str,
    timestamps: list[datetime],
    source_power: list[float],
    service_power: list[float],
) -> None:
    width, height = 1000, 560
    left, right, top, bottom = 85, 35, 65, 75
    plot_width = width - left - right
    plot_height = height - top - bottom
    values_kw = [power / 1000 for power in source_power + service_power]
    minimum = min(0.0, min(values_kw))
    maximum = max(values_kw)
    padding = (maximum - minimum) * 0.08 or 1.0
    minimum -= padding
    maximum += padding

    def x_position(index: int) -> float:
        return left + index * plot_width / max(1, len(timestamps) - 1)

    def y_position(power_w: float) -> float:
        return top + (maximum - power_w / 1000) * plot_height / (maximum - minimum)

    source_points = " ".join(
        f"{x_position(index):.2f},{y_position(power):.2f}"
        for index, power in enumerate(source_power)
    )
    service_points = " ".join(
        f"{x_position(index):.2f},{y_position(power):.2f}"
        for index, power in enumerate(service_power)
    )
    elements = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        "<rect width=\"100%\" height=\"100%\" fill=\"white\"/>",
        f'<text x="{width / 2}" y="32" text-anchor="middle" '
        f'font-family="sans-serif" font-size="20">{html.escape("Source-to-service real power: " + run_name)}</text>',
    ]

    for tick in range(6):
        value = minimum + tick * (maximum - minimum) / 5
        y = top + plot_height - tick * plot_height / 5
        elements.extend(
            [
                f'<line x1="{left}" y1="{y:.2f}" x2="{width - right}" y2="{y:.2f}" '
                'stroke="#dddddd"/>',
                f'<text x="{left - 10}" y="{y + 5:.2f}" text-anchor="end" '
                f'font-family="sans-serif" font-size="12">{value:.2f}</text>',
            ]
        )

    tick_indices = sorted({0, len(timestamps) // 2, len(timestamps) - 1})
    for index in tick_indices:
        x = x_position(index)
        elements.append(
            f'<text x="{x:.2f}" y="{height - bottom + 25}" text-anchor="middle" '
            f'font-family="sans-serif" font-size="12">{timestamps[index].strftime("%H:%M")}</text>'
        )

    elements.extend(
        [
            f'<line x1="{left}" y1="{top}" x2="{left}" y2="{height - bottom}" stroke="#333"/>',
            f'<line x1="{left}" y1="{height - bottom}" x2="{width - right}" '
            f'y2="{height - bottom}" stroke="#333"/>',
            f'<text x="22" y="{height / 2}" text-anchor="middle" '
            f'transform="rotate(-90 22 {height / 2})" font-family="sans-serif" '
            f'font-size="14">Real power (kW)</text>',
            f'<polyline points="{source_points}" fill="none" stroke="#1f77b4" stroke-width="1.8"/>',
            f'<polyline points="{service_points}" fill="none" stroke="#ff7f0e" stroke-width="1.5"/>',
            f'<line x1="{width - 270}" y1="48" x2="{width - 240}" y2="48" '
            'stroke="#1f77b4" stroke-width="2"/>',
            f'<text x="{width - 232}" y="53" font-family="sans-serif" font-size="13">Transformer input</text>',
            f'<line x1="{width - 270}" y1="68" x2="{width - 240}" y2="68" '
            'stroke="#ff7f0e" stroke-width="2"/>',
            f'<text x="{width - 232}" y="73" font-family="sans-serif" font-size="13">Combined services</text>',
            "</svg>",
        ]
    )

    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    plot_path = FIGURES_DIR / f"source_to_service_{run_name}.svg"
    plot_path.write_text("\n".join(elements), encoding="utf-8")


def read_power_recorder(
    path: Path,
    power_column: str,
    complex_power: bool = False,
) -> list[tuple[datetime, float]]:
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
    if power_column not in columns:
        raise ValueError(f"Missing column '{power_column}' in {path}")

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
            raw_power = row[power_column].strip()
            power = complex(raw_power).real if complex_power else float(raw_power)
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError(
                f"Invalid power value in '{power_column}' in {path}"
            ) from error
        samples.append((timestamp, power))

    if len({timestamp for timestamp, _ in samples}) != len(samples):
        raise ValueError(f"Duplicate timestamps found in {path}")
    return samples


def find_runs() -> dict[tuple[str, str], Path]:
    runs = {}
    for directory in (PROJECT_ROOT, RESULTS_DIR):
        for path in directory.glob("out_*_xfmr.csv"):
            match = SOURCE_FILE.fullmatch(path.name)
            if match is not None:
                runs.setdefault((match["case"], match["rating"]), path)

    if not runs:
        raise FileNotFoundError(
            f"No transformer recorder files matching out_*_xfmr.csv "
            f"were found in {PROJECT_ROOT} or {RESULTS_DIR}"
        )
    return runs


def assert_aligned(
    source: list[tuple[datetime, float]],
    services: list[list[tuple[datetime, float]]],
    run_name: str,
) -> int:
    reference = [timestamp for timestamp, _ in source]
    for house, samples in zip(HOUSES, services):
        timestamps = [timestamp for timestamp, _ in samples]
        if timestamps != reference:
            raise ValueError(
                f"Recorder timestamps do not align for {run_name}, house {house}"
            )

    if len(reference) < 2:
        raise ValueError(f"At least two recorder rows are required for {run_name}")
    interval_seconds = int((reference[1] - reference[0]).total_seconds())
    if interval_seconds <= 0 or any(
        int((current - previous).total_seconds()) != interval_seconds
        for previous, current in zip(reference, reference[1:])
    ):
        raise ValueError(f"Recorder interval is not positive and uniform for {run_name}")
    return interval_seconds


def write_comparison(
    case: str,
    rating: str,
    source_path: Path,
) -> dict[str, object]:
    run_name = f"{case}_{rating}kVA"
    service_paths = {
        house: RESULTS_DIR / f"out_{case}_{rating}kVA_m{house}.csv"
        for house in HOUSES
    }
    for path in service_paths.values():
        if not path.is_file():
            raise FileNotFoundError(f"Required service-meter recorder not found: {path}")

    source = read_power_recorder(source_path, "power_in", complex_power=True)
    services = [
        read_power_recorder(service_paths[house], "measured_real_power")
        for house in HOUSES
    ]
    interval_seconds = assert_aligned(source, services, run_name)

    service_total = [
        sum(samples[index][1] for samples in services)
        for index in range(len(source))
    ]
    source_power = [power for _, power in source]
    power_difference = [
        source_value - service_value
        for source_value, service_value in zip(source_power, service_total)
    ]
    interval_hours = interval_seconds / 3600
    source_energy = 0.0
    service_energy = 0.0
    output_path = RESULTS_DIR / f"source_to_service_{run_name}.csv"
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", newline="", encoding="utf-8") as output_file:
        writer = csv.writer(output_file)
        writer.writerow(
            [
                "timestamp",
                "source_power_W",
                "combined_service_power_W",
                "source_minus_service_W",
                "source_energy_kWh_cumulative",
                "service_energy_kWh_cumulative",
                "difference_energy_kWh_cumulative",
            ]
        )
        for (timestamp, source_value), service_value, difference in zip(
            source, service_total, power_difference
        ):
            source_energy += source_value * interval_hours / 1000
            service_energy += service_value * interval_hours / 1000
            writer.writerow(
                [
                    timestamp.isoformat(sep=" "),
                    f"{source_value:.6f}",
                    f"{service_value:.6f}",
                    f"{difference:.6f}",
                    f"{source_energy:.9f}",
                    f"{service_energy:.9f}",
                    f"{source_energy - service_energy:.9f}",
                ]
            )

    timestamps = [timestamp for timestamp, _ in source]
    write_comparison_plot(run_name, timestamps, source_power, service_total)

    energy_difference = sum(power_difference) * interval_hours / 1000
    power_balance_passed = min(power_difference) >= -1.0
    energy_balance_passed = energy_difference >= -len(source) * interval_hours / 1000
    summary = {
        "case": case,
        "transformer_rating_kVA": rating,
        "samples": len(source),
        "interval_seconds": interval_seconds,
        "source_peak_kW": max(source_power) / 1000,
        "service_peak_kW": max(service_total) / 1000,
        "minimum_source_minus_service_W": min(power_difference),
        "maximum_source_minus_service_W": max(power_difference),
        "source_energy_kWh": source_energy,
        "service_energy_kWh": service_energy,
        "source_minus_service_energy_kWh": energy_difference,
        "energy_difference_percent_of_source": (
            energy_difference / source_energy * 100 if source_energy else 0
        ),
        "power_balance_check": "PASS" if power_balance_passed else "FAIL",
        "energy_balance_check": "PASS" if energy_balance_passed else "FAIL",
        "source_at_least_service_each_sample": power_balance_passed,
    }
    if summary["power_balance_check"] != "PASS" or summary["energy_balance_check"] != "PASS":
        raise ArithmeticError(f"Power or energy balance check failed for {run_name}")
    return summary


def main() -> None:
    summaries = []
    for (case, rating), source_path in sorted(find_runs().items()):
        summary = write_comparison(case, rating, source_path)
        summaries.append(summary)
        print(
            f"{case}, {rating} kVA: "
            f"source energy={summary['source_energy_kWh']:.3f} kWh, "
            f"service energy={summary['service_energy_kWh']:.3f} kWh, "
            f"difference={summary['source_minus_service_energy_kWh']:.3f} kWh; "
            f"power/energy checks={summary['power_balance_check']}/"
            f"{summary['energy_balance_check']}; "
            f"source >= services={summary['source_at_least_service_each_sample']}"
        )

    summary_path = RESULTS_DIR / "source_to_service_summary.csv"
    with summary_path.open("w", newline="", encoding="utf-8") as output_file:
        writer = csv.DictWriter(output_file, fieldnames=summaries[0].keys())
        writer.writeheader()
        writer.writerows(summaries)
    print(f"Saved numerical summary to {summary_path}")


if __name__ == "__main__":
    main()

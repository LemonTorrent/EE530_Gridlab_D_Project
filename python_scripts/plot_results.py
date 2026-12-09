import re
from pathlib import Path
from typing import Optional

import matplotlib.pyplot as plt
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = PROJECT_ROOT / "results"
FIGURES_DIR = PROJECT_ROOT / "figures"
METER_FILE = re.compile(
    r"out_(?P<case>.+)_(?P<rating>\d+(?:\.\d+)?)kVA_m(?P<house>[1-3])\.csv"
)
HOUSES = (1, 2, 3)


def read_recorder(path: Path) -> pd.DataFrame:
    lines = path.read_text(encoding="utf-8").splitlines()
    header = next(
        (line[1:].strip() for line in lines if line.startswith("# timestamp,")),
        None,
    )
    if header is None:
        raise ValueError(f"No '# timestamp,...' recorder header found in {path}")

    columns = [column.strip() for column in header.split(",")]
    frame = pd.read_csv(path, comment="#", header=None, names=columns, dtype=str)
    if frame.empty:
        raise ValueError(f"No recorder rows found in {path}")

    frame["timestamp"] = pd.to_datetime(
        frame["timestamp"].str.replace(r"\s+(?:PDT|PST)$", "", regex=True),
        format="%Y-%m-%d %H:%M:%S",
        errors="raise",
    )
    if frame["timestamp"].duplicated().any():
        raise ValueError(f"Duplicate timestamps found in {path}")
    return frame.set_index("timestamp")


def require_column(frame: pd.DataFrame, column: str, path: Path) -> pd.Series:
    if column not in frame.columns:
        raise ValueError(f"Missing column '{column}' in {path}")
    return frame[column]


def real_power(series: pd.Series, path: Path, column: str) -> pd.Series:
    try:
        return series.map(lambda value: complex(value.strip()).real)
    except (TypeError, ValueError) as error:
        raise ValueError(f"Invalid complex power values in '{column}' in {path}") from error


def discover_runs() -> dict[tuple[str, str], dict[int, Path]]:
    runs: dict[tuple[str, str], dict[int, Path]] = {}
    for path in RESULTS_DIR.glob("out_*_m[1-3].csv"):
        match = METER_FILE.fullmatch(path.name)
        if match is None:
            continue
        key = (match["case"], match["rating"])
        runs.setdefault(key, {})[int(match["house"])] = path

    if not runs:
        raise FileNotFoundError(
            f"No household meter result files matching out_*_m1.csv were found in {RESULTS_DIR}"
        )
    return runs


def plot_day(
    curves: dict[str, pd.Series],
    title: str,
    output_path: Path,
    secondary_curve: Optional[tuple[str, pd.Series, str]] = None,
) -> None:
    figure, axis = plt.subplots(figsize=(11, 5.5))
    for label, values in curves.items():
        hour = values.index.hour + values.index.minute / 60
        axis.plot(hour, values.to_numpy(), label=label, linewidth=1.5)

    axes = [axis]
    if secondary_curve is not None:
        label, values, ylabel = secondary_curve
        secondary_axis = axis.twinx()
        hour = values.index.hour + values.index.minute / 60
        secondary_axis.plot(
            hour,
            values.to_numpy(),
            label=label,
            linewidth=1.5,
            linestyle=":",
        )
        secondary_axis.set_ylabel(ylabel)
        axes.append(secondary_axis)

    axis.set_title(title)
    axis.set_xlabel("Simulation time")
    axis.set_ylabel("Real power (kW)")
    axis.set_xlim(0, 24)
    axis.set_xticks(range(0, 25, 2))
    axis.grid(True, alpha=0.3)
    lines = [line for current_axis in axes for line in current_axis.get_lines()]
    axis.legend(lines, [line.get_label() for line in lines])
    figure.tight_layout()
    figure.savefig(output_path, dpi=180)
    plt.close(figure)


def plot_run(case: str, rating: str, meter_paths: dict[int, Path]) -> None:
    missing_houses = set(HOUSES).difference(meter_paths)
    if missing_houses:
        houses = ", ".join(str(house) for house in sorted(missing_houses))
        raise FileNotFoundError(f"Missing meter result(s) for house(s) {houses}")

    meter_frames = {house: read_recorder(path) for house, path in meter_paths.items()}
    waterheater_paths = {
        house: RESULTS_DIR / f"out_{case}_{rating}kVA_wh{house}.csv"
        for house in HOUSES
    }
    transformer_path = RESULTS_DIR / f"out_{case}_{rating}kVA_xfmr.csv"
    for path in [*waterheater_paths.values(), transformer_path]:
        if not path.is_file():
            raise FileNotFoundError(f"Required recorder result not found: {path}")

    waterheater_frames = {
        house: read_recorder(path) for house, path in waterheater_paths.items()
    }
    transformer_frame = read_recorder(transformer_path)
    reference_index = meter_frames[HOUSES[0]].index
    all_frames = [
        *meter_frames.values(),
        *waterheater_frames.values(),
        transformer_frame,
    ]
    for frame in all_frames:
        if not frame.index.equals(reference_index):
            raise ValueError(
                f"Recorder timestamps do not align for case {case}, {rating} kVA"
            )

    service_power = {
        house: pd.to_numeric(
            require_column(meter_frames[house], "measured_real_power", meter_paths[house]),
            errors="raise",
        )
        for house in HOUSES
    }
    heater_power = {
        house: real_power(
            require_column(waterheater_frames[house], "actual_load", waterheater_paths[house]),
            waterheater_paths[house],
            "actual_power",
        )
        for house in HOUSES
    }
    average_tank_temperature = sum(
        pd.to_numeric(
            require_column(
                waterheater_frames[house],
                "temperature",
                waterheater_paths[house],
            ),
            errors="raise",
        )
        for house in HOUSES
    ) / len(HOUSES)
    household_power = {
        house: service_power[house] - heater_power[house] for house in HOUSES
    }
    transformer_power = real_power(
        require_column(transformer_frame, "power_in", transformer_path),
        transformer_path,
        "power_in",
    )

    run_name = f"{case}_{rating}kVA"
    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    for day in reference_index.normalize().unique():
        day_mask = reference_index.normalize() == day
        day_index = reference_index[day_mask]
        date_text = day.strftime("%Y-%m-%d")
        daily = lambda series: series.loc[day_index] / 1000
        daily_temperature = lambda series: series.loc[day_index]

        plot_day(
            {
                **{f"House {house}": daily(household_power[house]) for house in HOUSES},
                "All households": daily(sum(household_power.values())),
            },
            f"Household demand: {date_text}",
            FIGURES_DIR / f"{run_name}_{date_text}_household_demand.png",
        )
        plot_day(
            {
                # **{f"Water heater {house}": daily(heater_power[house]) for house in HOUSES},
                "COMBINED SERVICE-METER REAL POWER (kW)": daily(
                    sum(service_power.values())
                ),
            },
            f"Water-heater demand: {date_text}",
            FIGURES_DIR / f"{run_name}_{date_text}_water_heater_demand.png",
            (
                "Average tank temperature",
                daily_temperature(average_tank_temperature),
                "Average tank temperature (°F)",
            ),
        )
        total_service = sum(service_power.values())
        plot_day(
            {
                **{f"House {house} service": daily(service_power[house]) for house in HOUSES},
                "All services": daily(total_service),
            },
            f"Combined service demand: {date_text}",
            FIGURES_DIR / f"{run_name}_{date_text}_combined_service_demand.png",
        )
        plot_day(
            {
                "Transformer input": daily(transformer_power),
                "Combined service meters": daily(total_service),
            },
            f"Transformer demand: {date_text}",
            FIGURES_DIR / f"{run_name}_{date_text}_transformer_demand.png",
        )


def main() -> None:
    for (case, rating), meter_paths in sorted(discover_runs().items()):
        plot_run(case, rating, meter_paths)
        print(f"Generated daily plots for {case}, {rating} kVA.")


if __name__ == "__main__":
    main()

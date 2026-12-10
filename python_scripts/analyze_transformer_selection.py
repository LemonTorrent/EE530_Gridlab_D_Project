#!/usr/bin/env python3
"""
GridLAB-D transformer-selection workflow.

By default, analyzes existing one-minute recorder CSV files. With
--run-simulations, first runs every requested rating/ZIP case, saves each
GridLAB-D console log, then analyzes the newly generated recorder files.

Expected filenames in --data-dir:
  out_const_Z_10kVA_m1.csv ... out_const_Z_10kVA_xfmr.csv
  out_const_I_10kVA_m1.csv ... out_const_I_10kVA_xfmr.csv
  out_const_P_10kVA_m1.csv ... out_const_P_10kVA_xfmr.csv
  out_ZIP_10kVA_m1.csv     ... out_ZIP_10kVA_xfmr.csv
(and equivalent names for each rating passed with --ratings).

Run from the project root:
  python python_scripts/analyze_transformer_selection.py --ratings 5 10 15 25

Optional:
  --data-dir results
  --output-dir results/transformer_analysis
  --ratings 10
"""

import argparse
import math
import re
import shutil
import subprocess
from pathlib import Path

import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.ticker as mticker

CASES = ("const_Z", "const_I", "const_P", "ZIP")
HOUSES = (1, 2, 3)
EXPECTED_READINGS = 1440
INTERVAL_SECONDS = 60
NOMINAL_LEG_VOLTAGE_V = 120.0
VOLTAGE_MIN_PU = 0.95
VOLTAGE_MAX_PU = 1.05


def arguments():
    parser = argparse.ArgumentParser(
        description="Analyze actual GridLAB-D transformer-rating simulations."
    )
    parser.add_argument(
        "--ratings", nargs="+", type=float, default=[5.0, 10.0, 15.0, 25.0],
        help="Transformer ratings (kVA) for which recorder files exist.",
    )
    parser.add_argument(
        "--data-dir", type=Path, default=Path("results"),
        help="Directory containing GridLAB-D recorder CSV files.",
    )
    parser.add_argument(
        "--output-dir", type=Path, default=Path("results/transformer_analysis"),
        help="Directory for consolidated CSV tables.",
    )
    parser.add_argument(
        "--figure-dir", type=Path, default=Path("figures/transformer_analysis"),
        help="Directory for generated PNG figures.",
    )
    parser.add_argument(
        "--expected-readings", type=int, default=EXPECTED_READINGS,
        help="Expected number of one-minute samples per recorder.",
    )
    parser.add_argument(
        "--run-simulations", action="store_true",
        help="Run all requested rating/ZIP cases before analyzing recorder files.",
    )
    parser.add_argument(
        "--model", type=Path, default=Path("GridLAB-D_models/main.glm"),
        help="GridLAB-D model file, relative to the project directory.",
    )
    parser.add_argument(
        "--log-dir", type=Path, default=Path("results/transformer_run_logs"),
        help="Directory where individual GridLAB-D run logs are saved.",
    )
    parser.add_argument(
        "--gridlabd", default="gridlabd",
        help="GridLAB-D executable name or path (default: gridlabd).",
    )
    return parser.parse_args()


def read_recorder(path):
    if not path.is_file():
        raise FileNotFoundError(f"Missing recorder: {path}")
    frame = pd.read_csv(path, skiprows=8)
    frame.columns = [str(c).lstrip("# ").strip() for c in frame.columns]
    if "timestamp" not in frame:
        raise ValueError(f"{path.name}: timestamp column not found")
    frame["timestamp"] = frame["timestamp"].astype(str).str.strip()
    return frame


def parse_complex(value):
    """Parse GridLAB-D rectangular-j or magnitude-angle-d complex notation."""
    s = str(value).strip()
    if s.endswith("j"):
        return complex(s)
    number = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
    match = re.fullmatch(rf"([+-]?{number})([+-]{number})d", s)
    if match:
        magnitude, degrees = map(float, match.groups())
        return magnitude * complex(
            math.cos(math.radians(degrees)),
            math.sin(math.radians(degrees)),
        )
    raise ValueError(f"Unrecognized complex value: {s!r}")


def timestamps(frame, filename, expected):
    if len(frame) != expected:
        raise ValueError(
            f"{filename}: found {len(frame)} rows; expected {expected}"
        )
    # Remove timezone abbreviations (e.g. PDT) for parsing; preserve displayed
    # timestamps in the original recorder data.
    parsed = pd.to_datetime(
        frame["timestamp"].str.replace(r"\s+[A-Z]{2,5}$", "", regex=True),
        errors="raise",
    )
    steps = parsed.diff().dropna().dt.total_seconds()
    if not steps.eq(INTERVAL_SECONDS).all():
        raise ValueError(f"{filename}: timestamps are not continuous 60-second steps")
    return parsed


def require_columns(frame, filename, required):
    missing = sorted(set(required) - set(frame.columns))
    if missing:
        raise ValueError(f"{filename}: missing columns {missing}")
    if frame[list(required)].isna().any().any():
        raise ValueError(f"{filename}: missing values in required columns")


def analyze_case(case, rating, data_dir, expected):
    stem = f"{case}_{rating:g}kVA"
    meter_frames = {}
    reference_time = None

    for house in HOUSES:
        path = data_dir / f"out_{stem}_m{house}.csv"
        frame = read_recorder(path)
        required = (
            "measured_real_power", "measured_reactive_power",
            "measured_voltage_1", "measured_voltage_2",
        )
        require_columns(frame, path.name, required)
        current_time = timestamps(frame, path.name, expected)
        if reference_time is None:
            reference_time = current_time
        elif not current_time.equals(reference_time):
            raise ValueError(f"{stem}: meter timestamps do not align")
        for col in ("measured_real_power", "measured_reactive_power"):
            frame[col] = pd.to_numeric(frame[col], errors="raise")
        meter_frames[house] = frame

    xfmr_path = data_dir / f"out_{stem}_xfmr.csv"
    xfmr = read_recorder(xfmr_path)
    require_columns(xfmr, xfmr_path.name, ("power_in",))
    xfmr_time = timestamps(xfmr, xfmr_path.name, expected)
    if not xfmr_time.equals(reference_time):
        raise ValueError(f"{stem}: transformer and meter timestamps do not align")

    # Coincident secondary demand: sum P and Q at each synchronized timestamp,
    # then calculate S. Water-heater power is already included in meter totals.
    p_sum = sum(meter_frames[h]["measured_real_power"] for h in HOUSES)
    q_sum = sum(meter_frames[h]["measured_reactive_power"] for h in HOUSES)
    secondary_s_kva = ((p_sum.pow(2) + q_sum.pow(2)) ** 0.5) / 1000.0

    # Nameplate loading is based on measured transformer-input complex power.
    input_complex = xfmr["power_in"].map(parse_complex)
    input_s_kva = input_complex.map(abs) / 1000.0
    loading_pct = input_s_kva / rating * 100.0

    # Check both 120-V service legs for all three meters.
    voltage_rows = []
    for house, frame in meter_frames.items():
        for leg, col in ((1, "measured_voltage_1"), (2, "measured_voltage_2")):
            magnitudes = frame[col].map(lambda x: abs(parse_complex(x)))
            voltage_rows.append(pd.DataFrame({
                "voltage_pu": magnitudes / NOMINAL_LEG_VOLTAGE_V,
                "house": house,
                "leg": leg,
                "time": reference_time,
            }))
    volts = pd.concat(voltage_rows, ignore_index=True)

    sec_idx = secondary_s_kva.idxmax()
    input_idx = input_s_kva.idxmax()
    min_idx = volts["voltage_pu"].idxmin()
    max_idx = volts["voltage_pu"].idxmax()
    vmin, vmax = volts.loc[min_idx], volts.loc[max_idx]

    # Count each violating one-minute record as one minute.
    overload_mask = loading_pct > 100.0
    overload_minutes = int(overload_mask.sum())
    voltage_violation_mask = (
        (volts["voltage_pu"] < VOLTAGE_MIN_PU)
        | (volts["voltage_pu"] > VOLTAGE_MAX_PU)
    )
    voltage_pass = not bool(voltage_violation_mask.any())
    loading_pass = not bool(overload_mask.any())

    # Scan every timestamp in every rating/case; do not restrict this to the
    # smallest candidate. A limiting event is loading >100% or voltage outside
    # 0.95-1.05 p.u. at any of the six monitored service legs.
    first_overload_idx = int(overload_mask.to_numpy().argmax()) if overload_mask.any() else None
    first_overload_time = (
        reference_time.iloc[first_overload_idx] if first_overload_idx is not None else pd.NaT
    )
    first_overload_value_pct = (
        float(loading_pct.iloc[first_overload_idx]) if first_overload_idx is not None else float("nan")
    )

    voltage_by_time = volts.groupby("time")["voltage_pu"].agg(["min", "max"])
    voltage_by_time["violation"] = (
        (voltage_by_time["min"] < VOLTAGE_MIN_PU)
        | (voltage_by_time["max"] > VOLTAGE_MAX_PU)
    )
    first_voltage_violation_time = (
        voltage_by_time.index[voltage_by_time["violation"]][0]
        if voltage_by_time["violation"].any() else pd.NaT
    )
    if pd.notna(first_voltage_violation_time):
        first_voltage_rows = volts[volts["time"] == first_voltage_violation_time]
        below_limit = first_voltage_rows[first_voltage_rows["voltage_pu"] < VOLTAGE_MIN_PU]
        above_limit = first_voltage_rows[first_voltage_rows["voltage_pu"] > VOLTAGE_MAX_PU]
        if not below_limit.empty:
            first_voltage_row = below_limit.loc[below_limit["voltage_pu"].idxmin()]
        else:
            first_voltage_row = above_limit.loc[above_limit["voltage_pu"].idxmax()]
        first_voltage_violation_value_pu = float(first_voltage_row["voltage_pu"])
        first_voltage_violation_location = f"H{int(first_voltage_row['house'])} leg {int(first_voltage_row['leg'])}"
    else:
        first_voltage_violation_value_pu = float("nan")
        first_voltage_violation_location = "None"
    events = []
    if pd.notna(first_overload_time):
        events.append((first_overload_time, "Transformer loading"))
    if pd.notna(first_voltage_violation_time):
        events.append((first_voltage_violation_time, "Service voltage"))
    if events:
        first_limiting_time, first_limiting_type = min(events, key=lambda item: item[0])
        first_limiting_time = first_limiting_time.strftime("%H:%M:%S")
    else:
        first_limiting_time, first_limiting_type = "None", "None"

    return {
        "rating_kva": rating,
        "case": case,
        "samples": len(xfmr),
        "start": reference_time.iloc[0],
        "end": reference_time.iloc[-1],
        "secondary_peak_kva": float(secondary_s_kva.max()),
        "secondary_peak_time": reference_time.iloc[sec_idx].strftime("%H:%M"),
        "transformer_input_peak_kva": float(input_s_kva.max()),
        "transformer_peak_time": reference_time.iloc[input_idx].strftime("%H:%M"),
        "peak_loading_pct": float(loading_pct.max()),
        "overload_minutes": overload_minutes,
        "first_overload_time": first_overload_time.strftime("%H:%M:%S") if pd.notna(first_overload_time) else "None",
        "first_overload_value_pct": first_overload_value_pct,
        "first_voltage_violation_time": first_voltage_violation_time.strftime("%H:%M:%S") if pd.notna(first_voltage_violation_time) else "None",
        "first_voltage_violation_value_pu": first_voltage_violation_value_pu,
        "first_voltage_violation_location": first_voltage_violation_location,
        "first_limiting_time": first_limiting_time,
        "first_limiting_type": first_limiting_type,
        "loading_check": "PASS" if loading_pass else "FAIL",
        "min_voltage_pu": float(volts["voltage_pu"].min()),
        "min_voltage_time": vmin["time"].strftime("%H:%M"),
        "min_voltage_location": f"H{int(vmin['house'])} leg {int(vmin['leg'])}",
        "max_voltage_pu": float(volts["voltage_pu"].max()),
        "max_voltage_time": vmax["time"].strftime("%H:%M"),
        "max_voltage_location": f"H{int(vmax['house'])} leg {int(vmax['leg'])}",
        "voltage_check": "PASS" if voltage_pass else "FAIL",
        "overall_check": "PASS" if loading_pass and voltage_pass else "FAIL",
    }



def make_plots(ratings, data_dir, output_dir):
    """Plot all ZIP cases and all tested transformer ratings."""
    output_dir.mkdir(parents=True, exist_ok=True)
    colors = {5.0: "#D55E00", 10.0: "#0072B2", 15.0: "#009E73", 25.0: "#CC79A7"}
    series = {}
    for rating in ratings:
        for case in CASES:
            stem = f"{case}_{rating:g}kVA"
            xfmr = read_recorder(data_dir / f"out_{stem}_xfmr.csv")
            meters = {h: read_recorder(data_dir / f"out_{stem}_m{h}.csv") for h in HOUSES}
            time = pd.to_datetime(xfmr["timestamp"].str.replace(r"\s+[A-Z]{2,5}$", "", regex=True), errors="raise")
            s_in = xfmr["power_in"].map(parse_complex).map(abs) / 1000.0
            loading = s_in / rating * 100.0
            voltage_columns = []
            for frame in meters.values():
                for col in ("measured_voltage_1", "measured_voltage_2"):
                    voltage_columns.append(frame[col].map(lambda x: abs(parse_complex(x))) / NOMINAL_LEG_VOLTAGE_V)
            voltage_matrix = pd.concat(voltage_columns, axis=1)
            series[(rating, case)] = {"time": time, "s": s_in, "loading": loading,
                                      "vmin": voltage_matrix.min(axis=1), "vmax": voltage_matrix.max(axis=1)}

    # Daily transformer-input apparent power, faceted by ZIP case.
    fig, axes = plt.subplots(2, 2, figsize=(11, 7), sharex=True)
    for ax, case in zip(axes.flat, CASES):
        for rating in ratings:
            d = series[(rating, case)]
            color = colors.get(rating)
            ax.plot(d["time"], d["s"], color=color, lw=1.3, label=f"{rating:g} kVA")
            ax.axhline(rating, color=color, lw=1.25, ls=":", alpha=1.0,
                       label=f"{rating:g} kVA nameplate")
        ax.set_title("ZIP (40% Z, 30% I, 30% P)" if case == "ZIP" else case.replace("_", " "))
        ax.set_ylabel("XFMR-input apparent power (kVA)")
        ax.grid(True, alpha=0.25)
        day_start = d["time"].iloc[0].normalize()
        day_end = day_start + pd.Timedelta(days=1)
        ax.set_xlim(day_start, day_end)
        tick_times = [day_start + pd.Timedelta(hours=h) for h in (0, 6, 12, 18, 24)]
        ax.xaxis.set_major_locator(mticker.FixedLocator(mdates.date2num(tick_times)))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    for ax in axes[1, :]: ax.set_xlabel("Time of day")
    h, l = axes[0, 0].get_legend_handles_labels()
    fig.legend(h, l, loc="upper center", ncols=len(ratings), bbox_to_anchor=(0.5, 0.99))
    fig.suptitle("Transformer-input apparent power (S) — all ZIP cases and ratings", y=1.03)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(output_dir / "transformer_input_daily_profiles_all_cases.png", dpi=300, bbox_inches="tight")
    plt.close(fig)

    # Kersting Chapter 2.3.3 load-duration curves: rank all one-minute values high-to-low.
    fig, axes = plt.subplots(2, 2, figsize=(11, 7), sharex=True, sharey=True)
    for ax, case in zip(axes.flat, CASES):
        for rating in ratings:
            vals = series[(rating, case)]["loading"].sort_values(ascending=False).to_numpy()
            edges = np.linspace(0, 100, len(vals) + 1)
            ax.stairs(vals, edges, color=colors.get(rating), lw=1.5, label=f"{rating:g} kVA")
        ax.axhline(100, color="black", ls="--", lw=1.2, label="100% nameplate")
        ax.set_title("ZIP (40% Z, 30% I, 30% P)" if case == "ZIP" else case.replace("_", " "))
        ax.set_xlim(0, 100)
        ax.margins(x=0)
        ax.grid(True, alpha=0.25)
    for ax in axes[1, :]: ax.set_xlabel("Percentage of day at or above loading (%)")
    for ax in axes[:, 0]: ax.set_ylabel("XFMR loading (%)")
    h, l = axes[0, 0].get_legend_handles_labels()
    fig.legend(h, l, loc="upper center", ncols=len(ratings)+1, bbox_to_anchor=(0.5, 0.99))
    fig.suptitle("Transformer loading-duration curves — all ZIP cases and ratings", y=1.03)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(output_dir / "transformer_loading_duration_all_cases.png", dpi=300, bbox_inches="tight")
    plt.close(fig)

    # Voltage envelope across all six monitored service legs, for every candidate.
    fig, axes = plt.subplots(2, 2, figsize=(11, 7), sharex=True, sharey=True)
    for ax, case in zip(axes.flat, CASES):
        for rating in ratings:
            d = series[(rating, case)]; color = colors.get(rating)
            ax.fill_between(d["time"], d["vmin"], d["vmax"], color=color, alpha=0.10)
            ax.plot(d["time"], d["vmin"], color=color, lw=1.0, label=f"{rating:g} kVA")
            ax.plot(d["time"], d["vmax"], color=color, lw=1.0)
        ax.axhline(VOLTAGE_MIN_PU, color="black", ls="--", lw=1.1, label="0.95/1.05 p.u. limits")
        ax.axhline(VOLTAGE_MAX_PU, color="black", ls="--", lw=1.1)
        ax.set_title("ZIP (40% Z, 30% I, 30% P)" if case == "ZIP" else case.replace("_", " ")); ax.set_ylabel("Service voltage (p.u.)"); ax.grid(True, alpha=0.25)
        day_start = d["time"].iloc[0].normalize()
        day_end = day_start + pd.Timedelta(days=1)
        ax.set_xlim(day_start, day_end)
        tick_times = [day_start + pd.Timedelta(hours=h) for h in (0, 6, 12, 18, 24)]
        ax.xaxis.set_major_locator(mticker.FixedLocator(mdates.date2num(tick_times)))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    for ax in axes[1, :]: ax.set_xlabel("Time of day")
    h, l = axes[0, 0].get_legend_handles_labels()
    fig.legend(h, l, loc="upper center", ncols=3, bbox_to_anchor=(0.5, 0.99))
    fig.suptitle("Service-voltage envelope — all ZIP cases and ratings", y=1.03)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(output_dir / "service_voltage_envelope_all_cases.png", dpi=300, bbox_inches="tight")
    plt.close(fig)

    print("\nSaved plots:")
    for name in ("transformer_input_daily_profiles_all_cases.png", "transformer_loading_duration_all_cases.png", "service_voltage_envelope_all_cases.png"):
        print(f"  {output_dir / name}")


def run_candidate_simulations(ratings, model_path, log_dir, gridlabd_executable):
    """Run all requested candidate cases and save one complete log per run."""
    executable = shutil.which(gridlabd_executable)
    if executable is None:
        raise FileNotFoundError(
            f"Could not find GridLAB-D executable: {gridlabd_executable!r}. "
            "Activate the environment in which GridLAB-D is installed."
        )
    if not model_path.is_file():
        raise FileNotFoundError(f"GridLAB-D model not found: {model_path}")

    log_dir.mkdir(parents=True, exist_ok=True)
    run_records = []

    for rating in ratings:
        for case in CASES:
            fractions = {
                "const_Z": ("1", "0", "0"),
                "const_I": ("0", "1", "0"),
                "const_P": ("0", "0", "1"),
                "ZIP": ("0.4", "0.3", "0.3"),
            }
            z_frac, i_frac, p_frac = fractions[case]
            log_path = log_dir / f"{case}_{rating:g}kVA.log"
            command = [
                executable,
                "--verbose",
                "-D", f"Z_FRAC={z_frac}",
                "-D", f"I_FRAC={i_frac}",
                "-D", f"P_FRAC={p_frac}",
                "-D", f"CASE_NAME={case}",
                "-D", f"XFMR_KVA={rating:g}",
                str(model_path),
            ]

            print(f"Running {case}, {rating:g} kVA ...")
            with log_path.open("w", encoding="utf-8") as log_file:
                log_file.write("COMMAND: " + " ".join(command) + "\n")
                log_file.flush()
                completed = subprocess.run(
                    command,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    text=True,
                    check=False,
                )
                log_file.write(
                    f"\nGRIDLAB-D EXIT STATUS: {completed.returncode}\n"
                )
            run_records.append((case, rating, completed.returncode, log_path))

    # Keep individual log paths out of the terminal summary; the files remain
    # saved and are inspected below.
    return run_records


def scan_nonconvergent_runs(ratings, data_dir, log_dir=None):
    """Summarize run exit statuses and explicit convergence-failure messages."""
    failure_pattern = re.compile(
        r"did not converge|failed to converge|fails to converge|"
        r"not converged|non[- ]?converg(?:ence|ent)?|"
        r"convergence failure|solver.{0,80}(?:failed|failure|diverg)|"
        r"(?:failed|failure|diverg).{0,80}solver|"
        r"newton.?raphson.{0,100}(?:failed|failure|diverg|did not converge)|"
        r"(?:failed|failure|diverg).{0,100}newton.?raphson",
        re.IGNORECASE,
    )
    # A positive NR-solver convergence message may be emitted when verbose
    # solver output is enabled. Missing evidence is not treated as failure.
    success_pattern = re.compile(
        r"power\s*flow\s+calculation\s+converges?\s+at\s+iteration\s+\d+",
        re.IGNORECASE,
    )
    error_pattern = re.compile(r"\b(FATAL|ERROR)\b", re.IGNORECASE)
    log_dirs = [data_dir]
    if log_dir is not None:
        log_dirs.append(log_dir)

    candidates = set()
    for directory in log_dirs:
        if directory.exists():
            candidates.update(
                path for path in directory.rglob("*.log") if path.is_file()
            )

    run_statuses = []
    convergence_evidence = {}
    findings = []
    errors = []
    for path in sorted(candidates):
        try:
            lines = path.read_text(errors="ignore").splitlines()
        except OSError:
            continue

        status_matches = [
            re.search(r"GRIDLAB-D EXIT STATUS:\s*(-?\d+)", line)
            for line in lines
        ]
        status_matches = [match for match in status_matches if match]
        if status_matches:
            status = int(status_matches[-1].group(1))
            run_statuses.append((path, status))

        success_matches = []
        for line_number, line in enumerate(lines, 1):
            if failure_pattern.search(line):
                findings.append((path, line_number, line.strip()))
            if success_pattern.search(line):
                success_matches.append((line_number, line.strip()))
            if error_pattern.search(line):
                errors.append((path, line_number, line.strip()))
        convergence_evidence[path] = success_matches

    print("\nSIMULATION RUN STATUS")
    nonzero = [(path, status) for path, status in run_statuses if status != 0]
    if run_statuses:
        print(
            f"  {len(run_statuses)} log files captured; "
            f"{len(run_statuses) - len(nonzero)}/{len(run_statuses)} "
            "GridLAB-D process(es) exited with status 0."
        )
    else:
        print("  No saved run exit-status records found.")

    print("\nNEWTON-RAPHSON CONVERGENCE CHECK")
    checked_paths = [path for path, _ in run_statuses]
    success_count = sum(
        bool(convergence_evidence.get(path, [])) for path in checked_paths
    )
    failed_paths = {path for path, _, _ in findings}
    not_confirmed = [
        path for path in checked_paths
        if not convergence_evidence.get(path) and path not in failed_paths
    ]

    if checked_paths:
        print(
            f"  Explicit NR convergence-success message: "
            f"{success_count}/{len(checked_paths)} run(s)."
        )
        print(
            f"  Explicit convergence-failure message: "
            f"{len(failed_paths)} run(s)."
        )
        print(
            f"  Convergence not confirmed from log: "
            f"{len(not_confirmed)} run(s)."
        )
    else:
        print("  No run logs with exit-status records were found.")

    if findings:
        print("\nEXPLICIT CONVERGENCE-FAILURE MESSAGES")
        for path, line_number, line in findings:
            print(f"  {path.name}:{line_number}: {line}")

    if nonzero:
        print("\nRUNS WITH NONZERO EXIT STATUS")
        for path, status in nonzero:
            print(f"  {path.name}: exit status {status}")

    if errors:
        print("\nERROR/FATAL MESSAGES IN LOGS")
        for path, line_number, line in errors:
            print(f"  {path.name}:{line_number}: {line}")

    if not run_statuses:
        print(
            "  Exit status and convergence cannot be confirmed because "
            "the logs do not contain the run-status records."
        )


def analyze_400kva_baseline(data_dir, expected, candidate_ratings):
    """Summarize the original 400-kVA simulations and screen candidate ratings.

    Screening uses the 400-kVA transformer-input apparent-power time series;
    it is preliminary and does not replace simulations at each candidate rating.
    """
    baseline_rows = []
    screening_rows = []
    for case in CASES:
        baseline = analyze_case(case, 400.0, data_dir, expected)
        baseline_rows.append({
            "ZIP case": case,
            "XFMR-input peak time": baseline["transformer_peak_time"],
            "S_in_kVA": baseline["transformer_input_peak_kva"],
            "Secondary peak time": baseline["secondary_peak_time"],
            "S_sec_kVA": baseline["secondary_peak_kva"],
            "V_max_pu": baseline["max_voltage_pu"],
            "V_min_pu": baseline["min_voltage_pu"],
        })

        xfmr_path = data_dir / f"out_{case}_400kVA_xfmr.csv"
        xfmr = read_recorder(xfmr_path)
        require_columns(xfmr, xfmr_path.name, ("power_in",))
        timestamps(xfmr, xfmr_path.name, expected)
        input_s = xfmr["power_in"].map(parse_complex).map(abs) / 1000.0
        for rating in candidate_ratings:
            loading = input_s / rating * 100.0
            screening_rows.append({
                "Rating_kVA": rating,
                "ZIP_case": case,
                "Peak_loading_pct": float(loading.max()),
                "Overload_duration_min": int((loading > 100.0).sum()),
            })

    baseline_df = pd.DataFrame(baseline_rows)
    screening_detail = pd.DataFrame(screening_rows)
    summary_rows = []
    for rating, group in screening_detail.groupby("Rating_kVA", sort=False):
        worst = group.loc[group["Peak_loading_pct"].idxmax()]
        summary_rows.append({
            "Rating (kVA)": rating,
            "Peak loading (%)": float(group["Peak_loading_pct"].max()),
            "Overload duration (min)": int(group["Overload_duration_min"].max()),
            "Result": "Pass" if (group["Peak_loading_pct"] <= 100.0).all() else "Fail",
            "Worst ZIP case": worst["ZIP_case"],
        })
    return baseline_df, pd.DataFrame(summary_rows), screening_detail

def print_report(df, ratings, output_dir, data_dir, log_dir):
    """Print compact assignment-focused tables and save full-detail CSVs."""
    pd.set_option("display.width", 150)
    pd.set_option("display.max_columns", None)

    print("\nTRANSFORMER SELECTION — GRIDLAB-D SIMULATIONS")
    print(f"Ratings analyzed: {', '.join(f'{x:g} kVA' for x in ratings)}")
    print("ZIP cases: const_Z, const_I, const_P, ZIP (40% Z, 30% I, 30% P)")
    print("Basis: synchronized one-minute recorder values (1,440 samples per case)")
    print("XFMR loading: |power_in| / XFMR nameplate rating")
    print("Service voltage: both 120-V legs at all three meters; limits 0.95–1.05 p.u.")
    print("Overload duration: each one-minute record above 100% counts as one minute.")
    scan_nonconvergent_runs(ratings, data_dir, log_dir)

    # Stage 1: use the original 400-kVA runs to estimate coincident demand
    # and screen candidate ratings before reviewing candidate-specific runs.
    baseline_df, screening_df, screening_detail = analyze_400kva_baseline(
        data_dir, EXPECTED_READINGS, ratings
    )
    baseline_print = baseline_df.rename(columns={
        "S_in_kVA": "S_in (kVA)", "S_sec_kVA": "S_sec (kVA)",
        "V_max_pu": "Vmax (p.u.)", "V_min_pu": "Vmin (p.u.)",
    })[[
        "ZIP case", "XFMR-input peak time", "S_in (kVA)",
        "Secondary peak time", "S_sec (kVA)", "Vmax (p.u.)", "Vmin (p.u.)",
    ]]
    print("\nTABLE 1. BASELINE COINCIDENT DEMAND AND SERVICE VOLTAGE — 400 kVA")
    print(baseline_print.to_string(index=False, justify="center", formatters={
        "S_in (kVA)": "{:.3f}".format,
        "S_sec (kVA)": "{:.3f}".format,
        "Vmax (p.u.)": "{:.6f}".format,
        "Vmin (p.u.)": "{:.6f}".format,
    }))

    screening_print = screening_df[[
        "Rating (kVA)", "Peak loading (%)",
        "Overload duration (min)", "Result"
    ]].copy()
    print("\nTABLE 2. INITIAL TRANSFORMER RATING SCREENING — 400 kVA BASELINE")
    print(screening_print.to_string(index=False, justify="center", formatters={
        "Rating (kVA)": "{:g}".format,
        "Peak loading (%)": "{:.2f}".format,
    }))
    print("Screening loading = 400-kVA transformer-input apparent power / candidate rating.")

    # Required case-level metrics: peak loading, overload duration, and min/max
    # service voltage for each ZIP case and each tested rating.
    case_table = df[[
        "rating_kva", "case", "transformer_input_peak_kva",
        "peak_loading_pct", "secondary_peak_kva", "overload_minutes",
        "max_voltage_pu", "min_voltage_pu", "overall_check",
    ]].copy()
    case_table.columns = [
        "XFMR (kVA)", "ZIP case", "Peak XFMR-input S (kVA)",
        "Peak XFMR loading (%)", "Peak secondary S (kVA)",
        "Overload (min)", "Max service V (p.u.)",
        "Min service V (p.u.)", "Result",
    ]
    print("\nTABLE 3. RESULTS BY ZIP CASE")
    print(case_table.to_string(index=False, justify="center", formatters={
        "XFMR (kVA)": "{:g}".format,
        "Peak secondary S (kVA)": "{:.3f}".format,
        "Peak XFMR-input S (kVA)": "{:.3f}".format,
        "Peak XFMR loading (%)": "{:.2f}".format,
        "Max service V (p.u.)": "{:.6f}".format,
        "Min service V (p.u.)": "{:.6f}".format,
    }))

    # One row per candidate rating, aggregating the worst outcome across all
    # four ZIP cases. This is the candidate-comparison table for the report.
    comparison = []
    for rating, group in df.groupby("rating_kva", sort=False):
        worst_loading_row = group.loc[group["peak_loading_pct"].idxmax()]
        comparison.append({
            "XFMR rating (kVA)": rating,
            "Worst ZIP case (by peak loading)": worst_loading_row["case"],
            "Worst peak loading (%)": group["peak_loading_pct"].max(),
            "Worst overload (min)": group["overload_minutes"].max(),
            "Highest service V (p.u.)": group["max_voltage_pu"].max(),
            "Lowest service V (p.u.)": group["min_voltage_pu"].min(),
            "Overall": "PASS" if (group["overall_check"] == "PASS").all() else "FAIL",
        })
    comparison_df = pd.DataFrame(comparison)
    print("\nTABLE 4. CANDIDATE XFMR COMPARISON (WORST OF FOUR ZIP CASES)")
    print(comparison_df.to_string(index=False, justify="center", formatters={
        "XFMR rating (kVA)": "{:g}".format,
        "Worst peak loading (%)": "{:.2f}".format,
        "Lowest service V (p.u.)": "{:.6f}".format,
        "Highest service V (p.u.)": "{:.6f}".format,
    }))

    # Show the coincident demand estimate separately for every ZIP case.
    demand_rows = []
    for _, row in df.iterrows():
        demand_rows.append({
            "XFMR (kVA)": row["rating_kva"],
            "ZIP case": row["case"],
            "XFMR-input peak time": row["transformer_peak_time"],
            "Max XFMR-input S (kVA)": row["transformer_input_peak_kva"],
            "Secondary peak time": row["secondary_peak_time"],
            "Max coincident secondary S (kVA)": row["secondary_peak_kva"],
        })
    demand_table = pd.DataFrame(demand_rows)
    print("\nTABLE 5. COINCIDENT DEMAND BY ZIP CASE")
    print(demand_table.to_string(index=False, justify="center", formatters={
        "XFMR (kVA)": "{:g}".format,
        "Max coincident secondary S (kVA)": "{:.3f}".format,
        "Max XFMR-input S (kVA)": "{:.3f}".format,
    }))
    print(
        "Initial sizing estimate uses coincident secondary P and Q. "
        "XFMR nameplate loading uses XFMR-input apparent power."
    )

    passed = comparison_df[comparison_df["Overall"] == "PASS"]
    if not passed.empty:
        smallest = passed.sort_values("XFMR rating (kVA)").iloc[0]["XFMR rating (kVA)"]
        print(f"Smallest tested rating passing both checks: {smallest:g} kVA")
    else:
        print("No tested rating passed both loading and service-voltage checks.")

    limiting = df[[
        "rating_kva", "case", "first_limiting_time", "first_limiting_type",
        "first_overload_time", "first_overload_value_pct",
        "first_voltage_violation_time", "first_voltage_violation_value_pu",
    ]].copy()
    limiting.columns = [
        "XFMR (kVA)", "ZIP case", "1st limiting time", "1st limiting condition",
        "1st loading violation time", "Loading at 1st violation (%)",
        "1st voltage violation time", "Voltage at 1st violation (p.u.)",
    ]
    print("\nTABLE 6. FIRST LIMITING CONDITION — ALL RATINGS AND ZIP CASES")
    # Format a display-only copy so pandas cannot render missing numeric
    # values as NaN (formatters are not consistently applied to nulls).
    limiting_display = limiting.copy()
    limiting_display["XFMR (kVA)"] = limiting_display["XFMR (kVA)"].map(
        lambda x: f"{x:g}" if pd.notna(x) else "None"
    )
    limiting_display["Loading at 1st violation (%)"] = limiting_display[
        "Loading at 1st violation (%)"
    ].map(lambda x: f"{x:.2f}" if pd.notna(x) else "None")
    limiting_display["Voltage at 1st violation (p.u.)"] = limiting_display[
        "Voltage at 1st violation (p.u.)"
    ].map(lambda x: f"{x:.6f}" if pd.notna(x) else "None")
    print(limiting_display.to_string(index=False, justify="center"))

    # Preserve detailed data, including extrema locations and timestamps, for
    # traceability without making the terminal tables too wide.
    output_dir.mkdir(parents=True, exist_ok=True)
    baseline_df.to_csv(output_dir / "baseline_coincident_demand_400kVA.csv", index=False)
    screening_df.to_csv(output_dir / "initial_transformer_rating_screening.csv", index=False)
    screening_detail.to_csv(output_dir / "initial_transformer_rating_screening_by_case.csv", index=False)
    # Export detailed case results with transformer-input metrics first,
    # followed by secondary-side demand and then voltage/violation details.
    csv_column_order = [
        "rating_kva", "case", "transformer_input_peak_kva",
        "transformer_peak_time", "peak_loading_pct", "overload_minutes",
        "secondary_peak_kva", "secondary_peak_time", "min_voltage_pu",
        "min_voltage_time", "min_voltage_location", "max_voltage_pu",
        "max_voltage_time", "max_voltage_location", "samples", "start",
        "end", "first_overload_time", "first_overload_value_pct",
        "first_voltage_violation_time", "first_voltage_violation_value_pu",
        "first_voltage_violation_location", "first_limiting_time",
        "first_limiting_type", "loading_check",
        "voltage_check", "overall_check",
    ]
    df[csv_column_order].to_csv(
        output_dir / "transformer_case_results.csv", index=False
    )
    comparison_df.to_csv(output_dir / "transformer_rating_comparison.csv", index=False)
    print("\nSaved tables:")
    for name in (
        "baseline_coincident_demand_400kVA.csv",
        "initial_transformer_rating_screening.csv",
        "initial_transformer_rating_screening_by_case.csv",
        "transformer_case_results.csv",
        "transformer_rating_comparison.csv",
    ):
        print(f"  {output_dir / name}")


def main():
    args = arguments()
    ratings = sorted(set(args.ratings), reverse=True)
    if not ratings or any(r <= 0 for r in ratings):
        raise ValueError("All transformer ratings must be positive.")
    if args.run_simulations:
        run_candidate_simulations(
            ratings, args.model, args.log_dir, args.gridlabd
        )

    results = []
    for rating in ratings:
        for case in CASES:
            results.append(
                analyze_case(case, rating, args.data_dir, args.expected_readings)
            )
    results_df = pd.DataFrame(results)
    print_report(
        results_df, ratings, args.output_dir, args.data_dir, args.log_dir
    )
    make_plots(ratings, args.data_dir, args.figure_dir)


if __name__ == "__main__":
    main()

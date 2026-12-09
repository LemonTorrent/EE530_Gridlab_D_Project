import argparse
import re
from pathlib import Path

import pandas as pd
import matplotlib.pyplot as plt

# -----------------------------------------------------------------------------
# SOURCE-TO-SERVICE ANALYSIS
# IMPORTANT: Run GridLAB-D first with the same -D settings used for this script.
# This script only reads the recorder CSV files; it does not run the simulation.
# The -D syntax intentionally matches the GridLAB-D command-line syntax.
#
# Default case (constant P, 400 kVA):
#   python python_scripts/analyze_source_service.py
#
# ZIP example (40% Z, 30% I, 30% P, 400 kVA):
#   python python_scripts/analyze_source_service.py \
#       -D Z_FRAC=0.4 -D I_FRAC=0.3 -D P_FRAC=0.3 \
#       -D CASE_NAME=ZIP -D XFMR_KVA=400
#
# Another ZIP example (20% Z, 30% I, 50% P, 500 kVA):
#   python python_scripts/analyze_source_service.py \
#       -D Z_FRAC=0.2 -D I_FRAC=0.3 -D P_FRAC=0.5 \
#       -D CASE_NAME=ZIP -D XFMR_KVA=500
#
# Keep CASE_NAME, XFMR_KVA, Z_FRAC, I_FRAC, and P_FRAC identical to the values
# used in the GridLAB-D command. ZIP fractions must add to 1.0. Recorder CSV
# filenames must match the selected case name and transformer rating.
# -----------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = PROJECT_ROOT / "results"
GLM_FILE = PROJECT_ROOT / "GridLAB-D_models" / "main.glm"
SELECTED_HOUSES = (1, 2, 3)
EXPECTED_READINGS = 1440
SAMPLING_INTERVAL = 60  # seconds

# Defaults match the GridLAB-D model's constant-P, 400-kVA configuration.
DEFAULT_DEFINES = {
    "Z_FRAC": 0.0,
    "I_FRAC": 0.0,
    "P_FRAC": 1.0,
    "CASE_NAME": "const_P",
    "XFMR_KVA": 400.0,
}

STANDARD_CASES = {
    "const_Z": {"Z": 1.00, "I": 0.00, "P": 0.00},
    "const_I": {"Z": 0.00, "I": 1.00, "P": 0.00},
    "const_P": {"Z": 0.00, "I": 0.00, "P": 1.00},
}


def parse_arguments():
    """Accept repeated -D NAME=VALUE arguments, like the GridLAB-D CLI."""
    parser = argparse.ArgumentParser(
        description=(
            "Analyze GridLAB-D sub-meter-to-service recorder data. "
            "Use repeated -D NAME=VALUE arguments, as with gridlabd."
        )
    )
    parser.add_argument(
        "-D", dest="defines", action="append", default=[], metavar="NAME=VALUE",
        help=(
            "Override a model setting. Supported names: Z_FRAC, I_FRAC, "
            "P_FRAC, CASE_NAME, XFMR_KVA. Repeat -D for each setting."
        ),
    )
    args = parser.parse_args()

    settings = DEFAULT_DEFINES.copy()
    supported_names = set(settings)
    for definition in args.defines:
        if "=" not in definition:
            parser.error(f"Invalid -D value {definition!r}; expected NAME=VALUE.")
        name, value = definition.split("=", 1)
        if name not in supported_names:
            parser.error(
                f"Unsupported -D name {name!r}. Supported names: "
                f"{', '.join(sorted(supported_names))}."
            )
        try:
            settings[name] = value if name == "CASE_NAME" else float(value)
        except ValueError:
            parser.error(f"{name} must be numeric; received {value!r}.")

    return settings


SETTINGS = parse_arguments()
SELECTED_CASE = SETTINGS["CASE_NAME"]
TRANSFORMER_RATING_KVA = SETTINGS["XFMR_KVA"]

if SELECTED_CASE in STANDARD_CASES:
    CASE_FRACTIONS = STANDARD_CASES[SELECTED_CASE].copy()
elif SELECTED_CASE == "ZIP":
    CASE_FRACTIONS = {
        "Z": SETTINGS["Z_FRAC"],
        "I": SETTINGS["I_FRAC"],
        "P": SETTINGS["P_FRAC"],
    }
else:
    valid_cases = ", ".join((*STANDARD_CASES, "ZIP"))
    raise ValueError(f"CASE_NAME must be one of: {valid_cases}.")

if any(not 0.0 <= value <= 1.0 for value in CASE_FRACTIONS.values()):
    raise ValueError("Each Z/I/P fraction must be between 0 and 1.")
if abs(sum(CASE_FRACTIONS.values()) - 1.0) > 1e-9:
    raise ValueError("The Z, I, and P fractions must add up to 1.0.")
if TRANSFORMER_RATING_KVA <= 0:
    raise ValueError("Transformer rating must be greater than zero.")

# Recorder filenames use the selected case name and transformer rating.
CASE_NAME = SELECTED_CASE
RECORDER_CASE_NAME = f"{CASE_NAME}_{TRANSFORMER_RATING_KVA:g}kVA"

def read_model_configuration(file_path):
    """Read simulation case settings from the main GridLAB-D model."""
    if not file_path.is_file():
        raise FileNotFoundError(f"GridLAB-D model not found: {file_path}")

    glm_text = file_path.read_text()

    def read_define(name):
        match = re.search(
            rf"(?m)^\s*#define\s+{re.escape(name)}\s*=\s*([^\s/]+)",
            glm_text,
        )
        if not match:
            raise ValueError(f"Could not find #define {name} in {file_path.name}")
        return match.group(1)

    case_name = read_define("CASE_NAME")
    transformer_rating = float(read_define("XFMR_KVA"))
    z_frac = float(read_define("Z_FRAC"))
    i_frac = float(read_define("I_FRAC"))
    p_frac = float(read_define("P_FRAC"))

    clock_match = re.search(r"(?s)clock\s*\{(.*?)\}", glm_text)
    if not clock_match:
        raise ValueError(f"Could not find clock block in {file_path.name}")
    clock_block = clock_match.group(1)

    def read_clock_value(property_name):
        match = re.search(
            rf"(?m)^\s*{re.escape(property_name)}\s+([^;]+);",
            clock_block,
        )
        return match.group(1).strip().strip("'") if match else "Not specified"

    solver_match = re.search(r"(?s)module\s+powerflow\s*\{(.*?)\}", glm_text)
    solver = "Not specified"
    if solver_match:
        method_match = re.search(r"solver_method\s+([^;]+);", solver_match.group(1))
        if method_match:
            solver = method_match.group(1).strip()

    return {
        "case_name": case_name,
        "transformer_rating_kva": transformer_rating,
        "z_frac": z_frac,
        "i_frac": i_frac,
        "p_frac": p_frac,
        "start_time": read_clock_value("starttime"),
        "stop_time": read_clock_value("stoptime"),
        "timezone": read_clock_value("timezone"),
        "solver": solver,
    }


MODEL_CONFIG = read_model_configuration(GLM_FILE)
MODEL_CONFIG.update({
    "case_name": CASE_NAME,
    "transformer_rating_kva": TRANSFORMER_RATING_KVA,
    "z_frac": CASE_FRACTIONS["Z"],
    "i_frac": CASE_FRACTIONS["I"],
    "p_frac": CASE_FRACTIONS["P"],
})

SUB_METER_FILE = RESULTS_DIR / f"out_{RECORDER_CASE_NAME}_submeter.csv"
METER_FILES = {
    house_number: RESULTS_DIR / f"out_{RECORDER_CASE_NAME}_m{house_number}.csv"
    for house_number in SELECTED_HOUSES
}
WATER_HEATER_FILES = {
    house_number: RESULTS_DIR / f"out_{RECORDER_CASE_NAME}_wh{house_number}.csv"
    for house_number in SELECTED_HOUSES
}
POLE_TOP_TRANSFORMER_FILE = RESULTS_DIR / f"out_{RECORDER_CASE_NAME}_xfmr.csv"


def read_recorder(file_path):
    """Read a GridLAB-D recorder CSV after its eight metadata lines."""
    if not file_path.is_file():
        raise FileNotFoundError(f"Recorder file not found: {file_path}")

    df = pd.read_csv(file_path, skiprows=8)
    df.columns = [column.lstrip("# ").strip() for column in df.columns]

    if "timestamp" not in df.columns:
        raise ValueError(f"Could not identify timestamp column in {file_path.name}")

    df["timestamp"] = df["timestamp"].astype(str).str.strip()
    return df


def complex_value(value):
    """Convert GridLAB-D rectangular-j or magnitude-angle-d values to complex."""
    value = str(value).strip()

    if value.endswith("j"):
        return complex(value)

    number = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
    match = re.fullmatch(
        rf"([+-]?{number})([+-]{number})d",
        value,
    )
    if match:
        magnitude = float(match.group(1))
        angle = float(match.group(2))
        return magnitude * complex(
            __import__("math").cos(__import__("math").radians(angle)),
            __import__("math").sin(__import__("math").radians(angle)),
        )

    raise ValueError(f"Unrecognized complex-power value: {value}")


def check_recorder(df, file_name):
    """Check the expected number of readings and required power columns."""
    required_columns = {
        "timestamp", "measured_real_power",
        "measured_reactive_power", "measured_real_energy"
    }
    missing_columns = required_columns.difference(df.columns)
    if missing_columns:
        raise ValueError(
            f"{file_name} is missing columns: {', '.join(sorted(missing_columns))}"
        )

    if len(df) != EXPECTED_READINGS:
        raise ValueError(
            f"{file_name} contains {len(df)} readings; expected {EXPECTED_READINGS}."
        )

    df["measured_real_power"] = pd.to_numeric(
        df["measured_real_power"], errors="raise"
    )
    df["measured_reactive_power"] = pd.to_numeric(
        df["measured_reactive_power"], errors="raise"
    )
    df["measured_real_energy"] = pd.to_numeric(
        df["measured_real_energy"], errors="raise"
    )
    return df


# Read Sub-meter and customer-meter recorders.
sub_meter_df = check_recorder(read_recorder(SUB_METER_FILE), SUB_METER_FILE.name)
meter_dfs = {
    house_number: check_recorder(read_recorder(file_path), file_path.name)
    for house_number, file_path in METER_FILES.items()
}

# Confirm that all recorders refer to the same timestamps in the same order.
sub_meter_timestamps = sub_meter_df["timestamp"].tolist()
for house_number, df in meter_dfs.items():
    if df["timestamp"].tolist() != sub_meter_timestamps:
        raise ValueError(f"House {house_number} timestamps do not match the sub-meter recorder.")

# Convert sub-meter phase voltages to magnitude (V).
sub_meter_voltage_columns = ("voltage_A", "voltage_B", "voltage_C")
missing_submeter_voltage_columns = set(sub_meter_voltage_columns).difference(sub_meter_df.columns)
if missing_submeter_voltage_columns:
    raise ValueError(
        "sub-meter recorder is missing voltage columns: "
        f"{', '.join(sorted(missing_submeter_voltage_columns))}. "
        "Check that the sub-meter recorder includes voltage_A, voltage_B, and voltage_C."
    )
sub_meter_phase_voltage_magnitudes = pd.DataFrame({
    column: sub_meter_df[column].apply(lambda value: abs(complex_value(value)))
    for column in sub_meter_voltage_columns
})
sub_meter_voltage_profile = sub_meter_phase_voltage_magnitudes.mean(axis=1)

# Convert each split-phase service voltage to magnitude (V). The plotted value
# is the average magnitude of the two 120-V legs for each house.
voltage_columns = ("measured_voltage_1", "measured_voltage_2")
house_voltage_profiles = {}
for house_number, df in meter_dfs.items():
    missing_voltage_columns = set(voltage_columns).difference(df.columns)
    if missing_voltage_columns:
        raise ValueError(
            f"House {house_number} recorder is missing voltage columns: "
            f"{', '.join(sorted(missing_voltage_columns))}. "
            "Check that the meter recorder includes measured_voltage_1 "
            "and measured_voltage_2."
        )

    leg_1_voltage = df[voltage_columns[0]].apply(
        lambda value: abs(complex_value(value))
    )
    leg_2_voltage = df[voltage_columns[1]].apply(
        lambda value: abs(complex_value(value))
    )
    house_voltage_profiles[house_number] = (leg_1_voltage + leg_2_voltage) / 2.0

# Calculate average power and cumulative active energy for each measurement point.
sub_meter_power = sub_meter_df["measured_real_power"]
sub_meter_reactive_power = sub_meter_df["measured_reactive_power"]
sub_meter_average_power = sub_meter_power.mean() / 1000.0
sub_meter_average_reactive_power = sub_meter_reactive_power.mean() / 1000.0
sub_meter_energy = sub_meter_df["measured_real_energy"].iloc[-1] / 1000.0

house_results = {}
for house_number, df in meter_dfs.items():
    house_results[house_number] = {
        "average_power": df["measured_real_power"].mean() / 1000.0,
        "average_reactive_power": df["measured_reactive_power"].mean() / 1000.0,
        "energy": df["measured_real_energy"].iloc[-1] / 1000.0,
    }

# Add the three customer-meter readings at each timestamp.
combined_service_power = sum(
    meter_dfs[house_number]["measured_real_power"]
    for house_number in SELECTED_HOUSES
)
combined_reactive_power = sum(
    meter_dfs[house_number]["measured_reactive_power"]
    for house_number in SELECTED_HOUSES
)
combined_average_power = combined_service_power.mean() / 1000.0
combined_average_reactive_power = combined_reactive_power.mean() / 1000.0
combined_energy = sum(
    meter_dfs[house_number]["measured_real_energy"].iloc[-1]
    for house_number in SELECTED_HOUSES
) / 1000.0

interval_hours = SAMPLING_INTERVAL / 3600.0

# Read transformer power and calculate real-power input/output and loss.
transformer_df = read_recorder(POLE_TOP_TRANSFORMER_FILE)
required_transformer_columns = {"timestamp", "power_in", "power_out"}
missing_columns = required_transformer_columns.difference(transformer_df.columns)
if missing_columns:
    raise ValueError(
        f"{POLE_TOP_TRANSFORMER_FILE.name} is missing columns: "
        f"{', '.join(sorted(missing_columns))}"
    )
if len(transformer_df) != EXPECTED_READINGS:
    raise ValueError(
        f"{POLE_TOP_TRANSFORMER_FILE.name} contains {len(transformer_df)} readings; "
        f"expected {EXPECTED_READINGS}."
    )
if transformer_df["timestamp"].astype(str).str.strip().tolist() != sub_meter_timestamps:
    raise ValueError("Transformer timestamps do not match the sub-meter recorder.")

transformer_input_complex = transformer_df["power_in"].apply(complex_value)
transformer_output_complex = transformer_df["power_out"].apply(complex_value)
transformer_input = transformer_input_complex.apply(lambda x: x.real)
transformer_input_q = transformer_input_complex.apply(lambda x: x.imag)
transformer_output = transformer_output_complex.apply(lambda x: x.real)
transformer_output_q = transformer_output_complex.apply(lambda x: x.imag)

# Timestamp-aligned real-power differences for the current case's figure.
# Table 1 separately calculates these boundaries for all four load-model cases.
high_side_difference_w = sub_meter_power - transformer_input
low_side_difference_w = transformer_output - combined_service_power

# Task 2 peak-demand calculations. Household-profile demand excludes the
# water heater; service-meter demand includes both downstream loads.
household_profile_dir = PROJECT_ROOT / "data" / "household_profiles"
household_peak_results = {}
for house_number in SELECTED_HOUSES:
    profile_file = household_profile_dir / f"house_profile_{house_number}.csv"
    if not profile_file.is_file():
        raise FileNotFoundError(
            f"Household profile not found: {profile_file}. "
            "Expected the original house_profile_N.csv input file."
        )
    profile_df = pd.read_csv(profile_file)
    required_profile_columns = {"Time", "house power (kW)"}
    missing_profile_columns = required_profile_columns.difference(profile_df.columns)
    if missing_profile_columns:
        raise ValueError(
            f"{profile_file.name} is missing columns: "
            f"{', '.join(sorted(missing_profile_columns))}"
        )
    profile_power = pd.to_numeric(profile_df["house power (kW)"], errors="raise")
    peak_index = profile_power.idxmax()
    household_peak_results[house_number] = {
        "peak_kw": profile_power.loc[peak_index],
        "timestamp": profile_df.loc[peak_index, "Time"],
    }

service_peak_results = {}
for house_number, df in meter_dfs.items():
    service_power = df["measured_real_power"]
    peak_index = service_power.idxmax()
    service_peak_results[house_number] = {
        "peak_kw": service_power.loc[peak_index] / 1000.0,
        "timestamp": df.loc[peak_index, "timestamp"],
    }

# Water-heater actual_load is recorded in kW. Validate its timestamps against
# the service-meter recorders before extracting each heater's peak.
water_heater_dfs = {}
water_heater_peak_results = {}
for house_number, file_path in WATER_HEATER_FILES.items():
    water_heater_df = read_recorder(file_path)
    required_water_heater_columns = {
        "timestamp", "actual_load", "temperature", "water_demand"
    }
    missing_water_heater_columns = (
        required_water_heater_columns.difference(water_heater_df.columns)
    )
    if missing_water_heater_columns:
        raise ValueError(
            f"{file_path.name} is missing columns: "
            f"{', '.join(sorted(missing_water_heater_columns))}"
        )
    if len(water_heater_df) != EXPECTED_READINGS:
        raise ValueError(
            f"{file_path.name} contains {len(water_heater_df)} readings; "
            f"expected {EXPECTED_READINGS}."
        )
    if water_heater_df["timestamp"].tolist() != sub_meter_timestamps:
        raise ValueError(
            f"House {house_number} water-heater timestamps do not match "
            "the service-meter recorder."
        )

    for column in ("actual_load", "temperature", "water_demand"):
        water_heater_df[column] = pd.to_numeric(
            water_heater_df[column], errors="raise"
        )

    water_heater_dfs[house_number] = water_heater_df
    heater_power = water_heater_df["actual_load"]
    peak_index = heater_power.idxmax()
    water_heater_peak_results[house_number] = {
        "peak_kw": heater_power.loc[peak_index],
        "timestamp": water_heater_df.loc[peak_index, "timestamp"],
    }

# Sum P and Q at each timestamp before calculating apparent power.
# This preserves coincidence and avoids adding non-coincident individual peaks.
combined_service_apparent_power = (
    combined_service_power.pow(2) + combined_reactive_power.pow(2)
).pow(0.5)
secondary_peak_index = combined_service_apparent_power.idxmax()
secondary_peak_kva = combined_service_apparent_power.loc[secondary_peak_index] / 1000.0
secondary_peak_timestamp = sub_meter_timestamps[secondary_peak_index]

transformer_input_apparent_power = transformer_input_complex.apply(abs)
transformer_peak_index = transformer_input_apparent_power.idxmax()
transformer_peak_kva = transformer_input_apparent_power.loc[transformer_peak_index] / 1000.0
transformer_peak_timestamp = transformer_df.loc[transformer_peak_index, "timestamp"]
transformer_real_peak_index = transformer_input.idxmax()
transformer_real_peak_kw = transformer_input.loc[transformer_real_peak_index] / 1000.0
transformer_real_peak_timestamp = transformer_df.loc[transformer_real_peak_index, "timestamp"]

transformer_average_input_q = transformer_input_q.mean() / 1000.0
transformer_average_output_q = transformer_output_q.mean() / 1000.0
transformer_loss = transformer_input - transformer_output
transformer_average_input = transformer_input.mean() / 1000.0
transformer_average_output = transformer_output.mean() / 1000.0
transformer_average_loss_w = transformer_loss.mean()
transformer_loss_percent = (
    transformer_average_loss_w / (transformer_input.mean()) * 100.0
)
transformer_max_loss_index = transformer_loss.idxmax()
transformer_max_loss_w = transformer_loss.loc[transformer_max_loss_index]
transformer_max_loss_time = transformer_df.loc[
    transformer_max_loss_index, "timestamp"
]
transformer_loss_energy = transformer_loss.iloc[:-1].sum() * interval_hours / 1000.0

# Print report-ready results.
print("\nSOURCE-TO-SERVICE POWER AND ENERGY COMPARISON")
print(f"Case name: {MODEL_CONFIG['case_name']}")
print(f"Transformer rating: {MODEL_CONFIG['transformer_rating_kva']:g} kVA")
print(
    "Load composition (Z/I/P fractions): "
    f"{MODEL_CONFIG['z_frac']:.2f} / "
    f"{MODEL_CONFIG['i_frac']:.2f} / "
    f"{MODEL_CONFIG['p_frac']:.2f}"
)
print(f"Simulation start: {MODEL_CONFIG['start_time']}")
print(f"Simulation stop: {MODEL_CONFIG['stop_time']}")
print(f"Time zone: {MODEL_CONFIG['timezone']}")
print(f"Power-flow solver: {MODEL_CONFIG['solver']}")
print(f"Readings per recorder: {len(sub_meter_df)}")
print(f"Sampling interval: {SAMPLING_INTERVAL} seconds\n")


# Report-ready average P/Q and cumulative-energy table.
# All values are displayed to three significant figures.
def fmt_sig(value, significant=3):
    if value is None:
        return "--"
    if isinstance(value, str):
        return value
    if pd.isna(value):
        return "n/a"
    return f"{value:.{significant}g}"


def print_table_first_column_left(df, formatters=None):
    """Print with the first column left-aligned and remaining columns centered."""
    formatters = formatters or {}
    headers = [str(column) for column in df.columns]
    rows = []
    for row in df.itertuples(index=False, name=None):
        rows.append([
            formatters[column](value) if column in formatters else str(value)
            for column, value in zip(df.columns, row)
        ])
    widths = [
        max([len(headers[i])] + [len(row[i]) for row in rows])
        for i in range(len(headers))
    ]
    print("  ".join(headers[i].center(widths[i]) for i in range(len(headers))))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print("  ".join(
            row[i].ljust(widths[i]) if i == 0 else row[i].center(widths[i])
            for i in range(len(row))
        ))


def print_table_with_wrapped_headers(df, header_lines, formatters=None):
    """Print a compact table with centered multi-line headers and a left-aligned first column."""
    formatters = formatters or {}
    headers = [header_lines.get(column, str(column)).split("\n") for column in df.columns]
    rows = []
    for row in df.itertuples(index=False, name=None):
        rows.append([
            formatters[column](value) if column in formatters else str(value)
            for column, value in zip(df.columns, row)
        ])
    widths = [
        max([max(len(line) for line in headers[i])] + [len(row[i]) for row in rows])
        for i in range(len(headers))
    ]
    header_height = max(len(lines) for lines in headers)
    for line_index in range(header_height):
        print("  ".join(
            (headers[i][line_index] if line_index < len(headers[i]) else "").center(widths[i])
            for i in range(len(headers))
        ))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print("  ".join(
            row[i].ljust(widths[i]) if i == 0 else row[i].center(widths[i])
            for i in range(len(row))
        ))

# Compare average P and Q across the source-to-service boundaries for all four
# load-model cases. Each case contributes three rows: high-side network,
# pole-top transformer, and low-side network.
comparison_cases = ("const_Z", "const_I", "const_P", "ZIP")
boundary_rows = []
daily_energy_rows = []
missing_table2_files = []

for comparison_case in comparison_cases:
    case_recorder_name = (
        f"{comparison_case}_{TRANSFORMER_RATING_KVA:g}kVA"
    )
    case_submeter_file = RESULTS_DIR / (
        f"out_{case_recorder_name}_submeter.csv"
    )
    case_transformer_file = RESULTS_DIR / (
        f"out_{case_recorder_name}_xfmr.csv"
    )
    case_service_files = {
        house_number: RESULTS_DIR / (
            f"out_{case_recorder_name}_m{house_number}.csv"
        )
        for house_number in SELECTED_HOUSES
    }
    required_files = [
        case_submeter_file, case_transformer_file,
        *case_service_files.values(),
    ]
    missing = [file.name for file in required_files if not file.is_file()]
    if missing:
        missing_table2_files.extend(missing)
        continue

    case_submeter_df = check_recorder(
        read_recorder(case_submeter_file), case_submeter_file.name
    )
    case_transformer_df = read_recorder(case_transformer_file)
    case_service_dfs = {
        house_number: check_recorder(
            read_recorder(file_path), file_path.name
        )
        for house_number, file_path in case_service_files.items()
    }
    case_timestamps = case_submeter_df["timestamp"].tolist()
    for file_name, case_df in [
        (case_transformer_file.name, case_transformer_df),
        *[(case_service_files[h].name, case_service_dfs[h])
          for h in SELECTED_HOUSES],
    ]:
        if case_df["timestamp"].tolist() != case_timestamps:
            raise ValueError(
                f"{file_name} timestamps do not match the {comparison_case} "
                "sub-meter recorder."
            )

    case_transformer_required = {"power_in", "power_out"}
    missing_columns = case_transformer_required.difference(
        case_transformer_df.columns
    )
    if missing_columns:
        raise ValueError(
            f"{case_transformer_file.name} is missing columns: "
            f"{', '.join(sorted(missing_columns))}"
        )

    case_sub_p = case_submeter_df["measured_real_power"]
    case_sub_q = case_submeter_df["measured_reactive_power"]
    case_xfmr_in = case_transformer_df["power_in"].apply(complex_value)
    case_xfmr_out = case_transformer_df["power_out"].apply(complex_value)
    case_xfmr_in_p = case_xfmr_in.apply(lambda value: value.real)
    case_xfmr_in_q = case_xfmr_in.apply(lambda value: value.imag)
    case_xfmr_out_p = case_xfmr_out.apply(lambda value: value.real)
    case_xfmr_out_q = case_xfmr_out.apply(lambda value: value.imag)
    case_service_p = sum(
        case_service_dfs[h]["measured_real_power"]
        for h in SELECTED_HOUSES
    )
    case_service_q = sum(
        case_service_dfs[h]["measured_reactive_power"]
        for h in SELECTED_HOUSES
    )

    boundaries = [
        (
            "High side: Sub-meter -> Pole-top XFMR input",
            case_sub_p, case_xfmr_in_p, case_sub_q, case_xfmr_in_q,
        ),
        (
            "Transformer: Pole-top XFMR input -> output",
            case_xfmr_in_p, case_xfmr_out_p,
            case_xfmr_in_q, case_xfmr_out_q,
        ),
        (
            "Low side: Pole-top XFMR output -> customer meters",
            case_xfmr_out_p, case_service_p,
            case_xfmr_out_q, case_service_q,
        ),
    ]

    for boundary_name, upstream_p, downstream_p, upstream_q, downstream_q in boundaries:
        p_difference = upstream_p - downstream_p
        q_difference = upstream_q - downstream_q
        energy_loss_kwh = (
            p_difference.iloc[:-1].sum() * interval_hours / 1000.0
        )
        boundary_rows.append((
            comparison_case, boundary_name,
            upstream_p.mean() / 1000.0,
            downstream_p.mean() / 1000.0,
            p_difference.mean(),
            upstream_q.mean() / 1000.0,
            downstream_q.mean() / 1000.0,
            q_difference.mean(),
            energy_loss_kwh,
        ))

    # Compare daily cumulative energy at the substation and customer meters.
    # Recorder energy is stored in Wh, so convert to kWh.
    case_substation_energy_kwh = (
        case_submeter_df["measured_real_energy"].iloc[-1] / 1000.0
    )
    case_customer_energy_kwh = sum(
        case_service_dfs[h]["measured_real_energy"].iloc[-1]
        for h in SELECTED_HOUSES
    ) / 1000.0
    case_energy_loss_kwh = (
        case_substation_energy_kwh - case_customer_energy_kwh
    )
    daily_energy_rows.append((
        comparison_case,
        case_substation_energy_kwh,
        case_customer_energy_kwh,
        case_energy_loss_kwh,
    ))

print("\nTABLE 1. SOURCE-TO-SERVICE POWER AND ENERGY COMPARISON BY CASE")
# Arrange the four load-model cases side by side so each boundary metric can
# be compared directly across cases.
metric_definitions = [
    ("Upstream P (kW)", 2, "{:.3f}"),
    ("Downstream P (kW)", 3, "{:.3f}"),
    ("Delta P (W)", 4, "{:.3f}"),
    ("Upstream Q (kvar)", 5, "{:.3f}"),
    ("Downstream Q (kvar)", 6, "{:.3f}"),
    ("Delta Q (var)", 7, "{:.3f}"),
]
boundary_order = [
    "High side: Sub-meter -> Pole-top XFMR input",
    "Transformer: Pole-top XFMR input -> output",
    "Low side: Pole-top XFMR output -> customer meters",
]
wide_table_rows = []
for boundary_name in boundary_order:
    matching_rows = {
        row[0]: row for row in boundary_rows if row[1] == boundary_name
    }
    for metric_name, value_index, value_format in metric_definitions:
        display_row = {"Boundary / measurement": f"{boundary_name} | {metric_name}"}
        for case_name in comparison_cases:
            value = matching_rows[case_name][value_index] if case_name in matching_rows else None
            display_row[case_name] = (
                value_format.format(value)
                if value is not None else "n/a"
            )
        wide_table_rows.append(display_row)

energy_metric_definitions = [
    ("Substation meter energy (kWh)", 1),
    ("Customer combined meter energy (kWh)", 2),
    ("Energy loss (kWh)", 3),
]
energy_by_case = {row[0]: row for row in daily_energy_rows}
for metric_name, value_index in energy_metric_definitions:
    display_row = {"Boundary / measurement": metric_name}
    for case_name in comparison_cases:
        display_row[case_name] = "{:.3f}".format(
            energy_by_case[case_name][value_index]
        )
    wide_table_rows.append(display_row)

table_2 = pd.DataFrame(wide_table_rows, columns=[
    "Boundary / measurement", *comparison_cases
])
print_table_first_column_left(table_2)
if missing_table2_files:
    print("Table 1 is incomplete. Missing recorder files:")
    for missing_file in sorted(set(missing_table2_files)):
        print(f"  - {missing_file}")
print(
    "Note: Each network boundary is reported separately. P and Q are average "
    "real and reactive power; Delta is upstream minus downstream. The final "
    "three rows compare cumulative daily energy at the substation meter and "
    "the combined customer meters; energy loss is their difference."
)

def format_time(timestamp):
    """Extract the clock time, avoiding the timezone abbreviation."""
    match = re.search(r"\b(\d{2}:\d{2}:\d{2})\b", str(timestamp))
    return match.group(1) if match else str(timestamp)


def extrema_summary(series, timestamps, magnitude=False):
    """Return maximum/minimum values and times, plus the arithmetic mean."""
    values = series.apply(abs) if magnitude else pd.to_numeric(series, errors="raise")
    max_index = values.idxmax()
    min_index = values.idxmin()
    return {
        "Maximum": values.loc[max_index],
        "Time of max": format_time(timestamps.loc[max_index]),
        "Minimum": values.loc[min_index],
        "Time of min": format_time(timestamps.loc[min_index]),
        "Average": values.mean(),
    }


print("\nTABLE 2. HOUSEHOLD, SERVICE, AND WATER-HEATER MEASUREMENTS")
combined_rows = []

for house_number in SELECTED_HOUSES:
    service_result = service_peak_results[house_number]
    household_result = household_peak_results[house_number]
    heater_df = water_heater_dfs[house_number]

    # Service and household demand use the same maximum-value columns as
    # the water-heater summaries, avoiding duplicate peak/max columns.
    combined_rows.append({
        "House": house_number,
        "Measurement": "Service-meter demand (kW)",
        "Time of max": service_result["timestamp"].split()[1],
        "Maximum": service_result["peak_kw"],
        "Peak / XFMR peak (%)": service_result["peak_kw"] / transformer_real_peak_kw * 100.0,
        "Time of min": "--", "Minimum": "--", "Average": "--",
        "Daily energy (kWh)": "--",
    })
    combined_rows.append({
        "House": house_number,
        "Measurement": "Household demand (kW)",
        "Time of max": household_result["timestamp"].split()[1],
        "Maximum": household_result["peak_kw"],
        "Peak / XFMR peak (%)": "--",
        "Time of min": "--", "Minimum": "--", "Average": "--",
        "Daily energy (kWh)": "--",
    })

    power_summary = extrema_summary(heater_df["actual_load"], heater_df["timestamp"])
    combined_rows.append({
        "House": house_number,
        "Measurement": "Water-heater real power (kW)",
        "Time of max": power_summary["Time of max"],
        "Maximum": power_summary["Maximum"],
        "Peak / XFMR peak (%)": "--",
        "Time of min": power_summary["Time of min"],
        "Minimum": power_summary["Minimum"],
        "Average": power_summary["Average"],
        "Daily energy (kWh)": heater_df["actual_load"].sum() * interval_hours,
    })

    for measurement_name, column, unit in (
        ("Tank temperature (°F)", "temperature", "°F"),
        ("Water draw (gpm)", "water_demand", "gpm"),
    ):
        summary = extrema_summary(heater_df[column], heater_df["timestamp"])
        combined_rows.append({
            "House": house_number,
            "Measurement": measurement_name,
            "Time of max": summary["Time of max"],
            "Maximum": summary["Maximum"],
            "Peak / XFMR peak (%)": "--",
            "Time of min": summary["Time of min"],
            "Minimum": summary["Minimum"],
            "Average": summary["Average"],
            "Daily energy (kWh)": "--",
        })

table_2 = pd.DataFrame(combined_rows, columns=[
    "House", "Measurement", "Time of max", "Maximum",
    "Peak / XFMR peak (%)", "Time of min", "Minimum", "Average",
    "Daily energy (kWh)",
])
print_table_first_column_left(table_2, {
    "Maximum": lambda value: "--" if value == "--" else f"{value:.3f}",
    "Peak / XFMR peak (%)": lambda value: "--" if value == "--" else f"{value:.1f}",
    "Minimum": lambda value: "--" if value == "--" else f"{value:.3f}",
    "Average": lambda value: "--" if value == "--" else f"{value:.3f}",
    "Daily energy (kWh)": lambda value: "--" if value == "--" else f"{value:.3f}",
})
print(
    f"XFMR peak real-power input: {transformer_real_peak_kw:.3f} kW "
    f"at {transformer_real_peak_timestamp.split()[1]}. "
    "Service-meter demand includes household and water-heater demand; "
    "household demand is from the supplied profile and excludes water heating. "
    "Water-heater power, tank temperature, and water draw are recorded separately. "
    "Maximum, minimum, and average values use the units stated in each measurement label; "
    "daily energy is in kWh."
)

def format_time(timestamp):
    """Extract the clock time, avoiding the timezone abbreviation."""
    match = re.search(r"\b(\d{2}:\d{2}:\d{2})\b", str(timestamp))
    return match.group(1) if match else str(timestamp)


# Tables 6 and 7 are consolidated into one four-case comparison table.
# The comparison uses coincident apparent power, the lowest individual
# 120-V line-to-neutral service leg, and cumulative daily service-meter energy.
print("\nTABLE 3. FOUR-CASE COINCIDENT DEMAND, MINIMUM SERVICE VOLTAGE, AND DAILY ENERGY")

comparison_cases = ("const_Z", "const_I", "const_P", "ZIP")
four_case_rows = []
report_summary_rows = []
missing_four_case_files = []

for comparison_case in comparison_cases:
    case_recorder_name = (
        f"{comparison_case}_{TRANSFORMER_RATING_KVA:g}kVA"
    )

    case_meter_dfs = {}
    case_water_heater_dfs = {}
    for house_number in SELECTED_HOUSES:
        meter_file = RESULTS_DIR / (
            f"out_{case_recorder_name}_m{house_number}.csv"
        )
        if not meter_file.is_file():
            missing_four_case_files.append(meter_file.name)
            continue

        case_meter_df = check_recorder(
            read_recorder(meter_file), meter_file.name
        )
        if case_meter_df["timestamp"].tolist() != sub_meter_timestamps:
            raise ValueError(
                f"{meter_file.name} timestamps do not match the base-case "
                "sub-meter timestamps."
            )
        required_case_columns = {
            "measured_voltage_1", "measured_voltage_2",
            "measured_current_1", "measured_current_2",
        }
        missing_case_columns = required_case_columns.difference(
            case_meter_df.columns
        )
        if missing_case_columns:
            raise ValueError(
                f"{meter_file.name} is missing columns: "
                f"{', '.join(sorted(missing_case_columns))}"
            )
        case_meter_dfs[house_number] = case_meter_df

        water_heater_file = RESULTS_DIR / (
            f"out_{case_recorder_name}_wh{house_number}.csv"
        )
        if not water_heater_file.is_file():
            missing_four_case_files.append(water_heater_file.name)
            continue
        case_water_heater_df = read_recorder(water_heater_file)
        required_heater_columns = {"timestamp", "actual_load"}
        missing_heater_columns = required_heater_columns.difference(
            case_water_heater_df.columns
        )
        if missing_heater_columns:
            raise ValueError(
                f"{water_heater_file.name} is missing columns: "
                f"{', '.join(sorted(missing_heater_columns))}"
            )
        if case_water_heater_df["timestamp"].tolist() != sub_meter_timestamps:
            raise ValueError(
                f"{water_heater_file.name} timestamps do not match the "
                f"{comparison_case} sub-meter recorder."
            )
        case_water_heater_df["actual_load"] = pd.to_numeric(
            case_water_heater_df["actual_load"], errors="raise"
        )
        case_water_heater_dfs[house_number] = case_water_heater_df

    transformer_file = RESULTS_DIR / f"out_{case_recorder_name}_xfmr.csv"
    if not transformer_file.is_file():
        missing_four_case_files.append(transformer_file.name)
        continue

    case_transformer_df = read_recorder(transformer_file)
    required_case_transformer_columns = {"timestamp", "power_in", "current_in_C"}
    missing_case_transformer_columns = (
        required_case_transformer_columns.difference(
            case_transformer_df.columns
        )
    )
    if missing_case_transformer_columns:
        raise ValueError(
            f"{transformer_file.name} is missing columns: "
            f"{', '.join(sorted(missing_case_transformer_columns))}"
        )
    if case_transformer_df["timestamp"].tolist() != sub_meter_timestamps:
        raise ValueError(
            f"{transformer_file.name} timestamps do not match the "
            "base-case sub-meter timestamps."
        )

    # Substation meter recorder provides upstream cumulative energy.
    case_submeter_file = RESULTS_DIR / f"out_{case_recorder_name}_submeter.csv"
    if not case_submeter_file.is_file():
        missing_four_case_files.append(case_submeter_file.name)
        continue
    case_submeter_df = read_recorder(case_submeter_file)
    required_submeter_columns = {"timestamp", "measured_real_energy"}
    missing_submeter_columns = required_submeter_columns.difference(
        case_submeter_df.columns
    )
    if missing_submeter_columns:
        raise ValueError(
            f"{case_submeter_file.name} is missing columns: "
            f"{', '.join(sorted(missing_submeter_columns))}"
        )
    if case_submeter_df["timestamp"].tolist() != sub_meter_timestamps:
        raise ValueError(
            f"{case_submeter_file.name} timestamps do not match the "
            f"{comparison_case} recorder timestamps."
        )

    if (
        len(case_meter_dfs) != len(SELECTED_HOUSES)
        or len(case_water_heater_dfs) != len(SELECTED_HOUSES)
    ):
        continue

    # Coincident secondary apparent power: sum P and Q at each timestamp,
    # then calculate the magnitude of the resulting complex power.
    total_service_p = sum(
        pd.to_numeric(
            case_meter_dfs[h]["measured_real_power"], errors="raise"
        )
        for h in SELECTED_HOUSES
    )
    total_service_q = sum(
        pd.to_numeric(
            case_meter_dfs[h]["measured_reactive_power"], errors="raise"
        )
        for h in SELECTED_HOUSES
    )
    secondary_apparent_power = (
        total_service_p.pow(2) + total_service_q.pow(2)
    ).pow(0.5)
    secondary_peak_index = secondary_apparent_power.idxmax()

    # Transformer-input apparent power from the recorded complex input.
    transformer_input_complex_case = case_transformer_df["power_in"].apply(
        complex_value
    )
    transformer_apparent_power = transformer_input_complex_case.apply(abs)
    transformer_peak_index = transformer_apparent_power.idxmax()

    # Find the minimum secondary line-to-line voltage across all houses.
    # GridLAB-D's triplex-meter V1 and V2 readings use the same reference-angle
    # convention, so the split-phase line-to-line magnitude is |V1| + |V2|.
    minimum_service_voltage = float("inf")
    minimum_voltage_index = None
    minimum_voltage_house = None

    for house_number, case_meter_df in case_meter_dfs.items():
        voltage_1_magnitude = case_meter_df["measured_voltage_1"].apply(
            lambda value: abs(complex_value(value))
        )
        voltage_2_magnitude = case_meter_df["measured_voltage_2"].apply(
            lambda value: abs(complex_value(value))
        )
        line_to_line_voltage = voltage_1_magnitude + voltage_2_magnitude
        line_to_line_min_index = line_to_line_voltage.idxmin()
        line_to_line_minimum = line_to_line_voltage.loc[line_to_line_min_index]
        if line_to_line_minimum < minimum_service_voltage:
            minimum_service_voltage = line_to_line_minimum
            minimum_voltage_index = line_to_line_min_index
            minimum_voltage_house = house_number

    # Report-ready aggregate metrics, with one column per load-model case.
    # Transformer P and Q are taken at the instant of maximum input apparent power.
    transformer_peak_complex = transformer_input_complex_case.loc[transformer_peak_index]
    transformer_peak_p_kw = transformer_peak_complex.real / 1000.0
    transformer_peak_q_kvar = transformer_peak_complex.imag / 1000.0
    transformer_peak_s_kva = abs(transformer_peak_complex) / 1000.0
    transformer_current = case_transformer_df["current_in_C"].apply(
        lambda value: abs(complex_value(value))
    )
    transformer_peak_current_a = transformer_current.max()

    # Integrate transformer input real power over the 24-hour recording period.
    transformer_input_energy_kwh = (
        transformer_input_complex_case.apply(lambda value: value.real)
        .iloc[:-1].sum() * interval_hours / 1000.0
    )
    substation_meter_energy_kwh = (
        pd.to_numeric(case_submeter_df["measured_real_energy"], errors="raise")
        .iloc[-1] / 1000.0
    )
    customer_combined_energy_kwh = sum(
        pd.to_numeric(
            case_meter_dfs[h]["measured_real_energy"], errors="raise"
        ).iloc[-1]
        for h in SELECTED_HOUSES
    ) / 1000.0
    system_losses_kwh = substation_meter_energy_kwh - customer_combined_energy_kwh

    coincident_meter_peak_kva = (
        secondary_apparent_power.loc[secondary_peak_index] / 1000.0
    )
    total_water_heater_energy_kwh = sum(
        case_water_heater_dfs[h]["actual_load"].sum() * interval_hours
        for h in SELECTED_HOUSES
    )
    report_summary_rows.append({
        "Case": comparison_case,
        "Transformer peak Pin (kW)": transformer_peak_p_kw,
        "Transformer peak Qin (kvar)": transformer_peak_q_kvar,
        "Transformer peak Sin (kVA)": transformer_peak_s_kva,
        "Peak primary current (A)": transformer_peak_current_a,
        "Transformer input energy (kWh)": transformer_input_energy_kwh,
        "Coincident meter peak (kVA)": coincident_meter_peak_kva,
        "Substation meter energy (kWh)": substation_meter_energy_kwh,
        "Customer combined energy (kWh)": customer_combined_energy_kwh,
        "System losses (kWh)": system_losses_kwh,
        "Minimum service voltage (V)": minimum_service_voltage,
        "Minimum service voltage (pu)": minimum_service_voltage / 240.0,
        "Total water-heater energy (kWh)": total_water_heater_energy_kwh,
    })

    # Daily energy is the final cumulative real-energy reading from each
    # service meter, matching the convention used in Table 1.
    daily_energy_kwh = sum(
        case_meter_dfs[h]["measured_real_energy"].iloc[-1]
        for h in SELECTED_HOUSES
    ) / 1000.0

    # Case-level transformer and coincident secondary peaks are repeated for
    # each house; house-level metrics are calculated from that house's meter.
    for house_number, case_meter_df in case_meter_dfs.items():
        house_p = pd.to_numeric(
            case_meter_df["measured_real_power"], errors="raise"
        )
        house_q = pd.to_numeric(
            case_meter_df["measured_reactive_power"], errors="raise"
        )
        house_apparent_power = (house_p.pow(2) + house_q.pow(2)).pow(0.5)
        house_peak_index = house_apparent_power.idxmax()

        house_min_voltage = float("inf")
        house_min_voltage_leg = None
        for leg_number, voltage_column in (
            (1, "measured_voltage_1"),
            (2, "measured_voltage_2"),
        ):
            voltage_magnitudes = case_meter_df[voltage_column].apply(
                lambda value: abs(complex_value(value))
            )
            leg_minimum = voltage_magnitudes.min()
            if leg_minimum < house_min_voltage:
                house_min_voltage = leg_minimum
                house_min_voltage_leg = leg_number

        # GridLAB-D triplex-meter V1 and V2 use the same reference-angle
        # convention; for the split-phase service, V12 = |V1| + |V2|.
        # The per-unit base is the nominal 240-V line-to-line voltage.
        voltage_1_magnitude = case_meter_df["measured_voltage_1"].apply(
            lambda value: abs(complex_value(value))
        )
        voltage_2_magnitude = case_meter_df["measured_voltage_2"].apply(
            lambda value: abs(complex_value(value))
        )
        line_to_line_voltage = voltage_1_magnitude + voltage_2_magnitude
        house_min_line_to_line_voltage = line_to_line_voltage.min()

        house_daily_energy_kwh = (
            pd.to_numeric(
                case_meter_df["measured_real_energy"], errors="raise"
            ).iloc[-1] / 1000.0
        )
        house_water_heater_energy_kwh = (
            case_water_heater_dfs[house_number]["actual_load"].sum()
            * interval_hours
        )

        # Maximum service current is the greatest recorded magnitude across
        # both 120-V meter legs and all timestamps for this house and case.
        house_current_max_a = max(
            case_meter_df[column].apply(
                lambda value: abs(complex_value(value))
            ).max()
            for column in ("measured_current_1", "measured_current_2")
        )

        four_case_rows.append({
            "Case": comparison_case,
            "House": house_number,
            "XFMR input peak (kVA)": (
                transformer_apparent_power.loc[transformer_peak_index] / 1000.0
            ),
            "XFMR peak loading (%)": (
                transformer_apparent_power.loc[transformer_peak_index]
                / (TRANSFORMER_RATING_KVA * 1000.0) * 100.0
            ),
            "Coincident secondary peak (kVA)": (
                secondary_apparent_power.loc[secondary_peak_index] / 1000.0
            ),
            "House peak (kVA)": (
                house_apparent_power.loc[house_peak_index] / 1000.0
            ),
            "House maximum current (A)": house_current_max_a,
            "Minimum service voltage (V)": house_min_voltage,
            "Minimum line-to-line voltage (V)": house_min_line_to_line_voltage,
            "Daily energy (kWh)": house_daily_energy_kwh,
            "Water-heater energy (kWh)": house_water_heater_energy_kwh,
        })

if missing_four_case_files:
    print("Four-case comparison is incomplete. Missing recorder files:")
    for missing_file in sorted(set(missing_four_case_files)):
        print(f"  - {missing_file}")
    print(
        "Run the missing GridLAB-D cases, then rerun this analysis "
        "to populate the complete comparison table."
    )

if four_case_rows:
    four_case_table = pd.DataFrame(four_case_rows, columns=[
        "Case", "House", "XFMR input peak (kVA)",
        "XFMR peak loading (%)", "Coincident secondary peak (kVA)",
        "House peak (kVA)", "House maximum current (A)",
        "Minimum service voltage (V)", "Daily energy (kWh)",
        "Water-heater energy (kWh)",
    ])
    # Group all four load-model cases for House 1, then House 2, then House 3.
    four_case_table["Case"] = pd.Categorical(
        four_case_table["Case"],
        categories=comparison_cases,
        ordered=True,
    )
    four_case_table = four_case_table.sort_values(
        ["House", "Case"]
    ).reset_index(drop=True)
    print_table_with_wrapped_headers(
        four_case_table,
        {
            "Case": "Case",
            "House": "House",
            "XFMR input peak (kVA)": "XFMR input peak\n(kVA)",
            "XFMR peak loading (%)": "XFMR peak\nloading (%)",
            "Coincident secondary peak (kVA)": "Coincident secondary\npeak (kVA)",
            "House peak (kVA)": "House peak\n(kVA)",
            "House maximum current (A)": "House maximum\ncurrent (A)",
            "Minimum service voltage (V)": "Minimum service\nvoltage (V / pu)",
            "Daily energy (kWh)": "Daily energy\n(kWh)",
            "Water-heater energy (kWh)": "Water-heater energy\n(kWh)",
        },
        {
            "XFMR input peak (kVA)": "{:.3f}".format,
            "XFMR peak loading (%)": "{:.2f}".format,
            "Coincident secondary peak (kVA)": "{:.3f}".format,
            "House peak (kVA)": "{:.3f}".format,
            "House maximum current (A)": "{:.3f}".format,
            "Minimum service voltage (V)": lambda value: f"{value:.3f} / {value / 120.0:.4f}",
            "Daily energy (kWh)": "{:.3f}".format,
            "Water-heater energy (kWh)": "{:.3f}".format,
        },
    )
    print(
        "Note: Each row reports one house within one load-model case. "
        "Transformer input peak, transformer loading, and coincident "
        "secondary peak are case-level values repeated for the three houses. "
        "House peak is the maximum timestamp-aligned apparent power at that "
        "service meter; house maximum current is the maximum magnitude "
        "recorded across both service-meter legs; minimum voltage is the "
        "lower of that house's two 120-V line-to-neutral legs. Daily energy "
        "is that house's cumulative service-meter real energy, and water-heater "
        "energy is calculated from its recorded actual_load over the day."
    )
else:
    print("No complete four-case comparison data were available.")

# -----------------------------------------------------------------------------
# GENERATE SOURCE-TO-SERVICE DIFFERENCE AND VOLTAGE FIGURE
# -----------------------------------------------------------------------------

FIGURES_DIR = PROJECT_ROOT / "figures"
FIGURES_DIR.mkdir(parents=True, exist_ok=True)
FIGURE_FILE = FIGURES_DIR / f"source_service_power_voltage_{CASE_NAME}.png"

# All series use the same elapsed simulation-time axis.
time_hours = [
    index * SAMPLING_INTERVAL / 3600.0
    for index in range(len(sub_meter_df))
]

# The boundary-difference series were calculated above and are reused here.

# The real-power profile panel has been removed. More figure height is allocated
# to the voltage panel so its four customer-service profiles are easier to read.
fig, (ax_difference, ax_voltage) = plt.subplots(
    2,
    1,
    figsize=(8.4, 8.0),
    sharex=True,
    gridspec_kw={"height_ratios": [1.0, 3.0]},
)

fig.suptitle(
    "Source-to-Service Power and Voltage Comparison",
    fontsize=13,
    fontweight="bold",
    y=0.985,
)
fig.text(
    0.5,
    0.95,
    (
        f"Case: {MODEL_CONFIG['case_name']}  |  "
        f"Transformer: {MODEL_CONFIG['transformer_rating_kva']:g} kVA  |  "
        f"Z/I/P: {MODEL_CONFIG['z_frac']:.0%}/"
        f"{MODEL_CONFIG['i_frac']:.0%}/"
        f"{MODEL_CONFIG['p_frac']:.0%}"
    ),
    ha="center",
    fontsize=9,
)

# Upper panel: show the high-side and low-side transformer boundaries.
ax_difference.plot(
    time_hours,
    high_side_difference_w,
    label="High side: Sub-meter − pole-top XFMR input",
    color="tab:blue",
    linewidth=1.1,
)
ax_difference.plot(
    time_hours,
    low_side_difference_w,
    label="Low side: Pole-top XFMR output − combined customer meters",
    color="tab:orange",
    linestyle="--",
    linewidth=1.1,
)
ax_difference.axhline(0.0, color="black", linewidth=0.7, alpha=0.7)
ax_difference.set_ylabel("Difference (W)")
ax_difference.set_title("High-side and low-side real-power differences", fontsize=10, loc="left")
ax_difference.grid(True, linestyle=":", linewidth=0.7, alpha=0.7)
ax_difference.legend(frameon=False, loc="upper right", fontsize=8)

# Lower panel: house service voltages on the left axis and sub-meter
# phase-voltage magnitude on a separately scaled right axis.
for house_number in SELECTED_HOUSES:
    ax_voltage.plot(
        time_hours,
        house_voltage_profiles[house_number],
        label=f"House {house_number}",
        linewidth=1.35,
    )

combined_house_voltage_profile = pd.concat(
    [house_voltage_profiles[number] for number in SELECTED_HOUSES], axis=1
).mean(axis=1)
ax_voltage.plot(
    time_hours,
    combined_house_voltage_profile,
    label="Average of houses",
    color="black",
    linestyle="--",
    linewidth=1.7,
)

ax_submeter_voltage = ax_voltage.twinx()
ax_submeter_voltage.plot(
    time_hours,
    sub_meter_voltage_profile,
    label="Sub-meter (average phase magnitude)",
    color="tab:red",
    linewidth=1.35,
    alpha=0.9,
)

ax_voltage.set_xlabel("Simulation time (hours)", fontsize=10)
ax_voltage.set_ylabel("House service voltage (V)", fontsize=10)
ax_submeter_voltage.set_ylabel("Sub-meter phase voltage (V)", fontsize=10)
ax_submeter_voltage.ticklabel_format(axis="y", style="plain", useOffset=False)
ax_voltage.set_title(
    "Daily voltage profiles: customer service and sub-meter",
    fontsize=10,
    loc="left",
)
ax_voltage.grid(True, linestyle=":", linewidth=0.7, alpha=0.7)

# Place the voltage legend inside the lower-right corner of the voltage axes.
# Keep the two-column organization, but remove the legend frame/background.
voltage_lines = ax_voltage.get_lines() + ax_submeter_voltage.get_lines()
ax_voltage.legend(
    voltage_lines,
    [line.get_label() for line in voltage_lines],
    loc="lower right",
    frameon=False,
    fontsize=8,
    ncol=2,
    columnspacing=1.2,
    handlelength=2.0,
)

ax_difference.set_xlim(time_hours[0], time_hours[-1])
for axis in (ax_difference, ax_voltage):
    axis.set_xticks(range(0, 24, 2))
    axis.tick_params(axis="both", labelsize=8.5)

# Because the two panels share the time axis, Matplotlib hides the upper
# panel's tick labels by default. Show them and restore its x-axis label.
ax_difference.tick_params(axis="x", labelbottom=True)
ax_difference.set_xlabel("Simulation time (hours)", fontsize=10)
ax_submeter_voltage.tick_params(axis="y", labelsize=8.5)

fig.text(
    0.5,
    0.015,
    (
        "Pole-top-XFMR-to-service is the primary assignment boundary; "
        "Sub-meter-to-service represents the wider network boundary. "
        "House service voltage is the average magnitude of the two 120-V legs; "
        "sub-meter voltage is the average magnitude of phases A, B, and C. "
        "The left and right voltage axes use independent scales."
    ),
    ha="center",
    fontsize=7.5,
)
fig.tight_layout(rect=(0, 0.17, 1, 0.92), h_pad=2.0)
fig.savefig(FIGURE_FILE, format="png", dpi=300, bbox_inches="tight")
plt.close(fig)


# -----------------------------------------------------------------------------
# TASK 2: CURRENT AND WATER-HEATER MEASUREMENT SUMMARY TABLES
# -----------------------------------------------------------------------------

print("\nTABLE 4. TRANSFORMER AND SERVICE-METER CURRENT MEASUREMENTS")
current_rows = []
comparison_cases = ("const_Z", "const_I", "const_P", "ZIP")
missing_current_files = []

# Read the transformer and service-meter current recorders for each case.
# These are the same GridLAB-D output CSV files used in the four-case tables.
for comparison_case in comparison_cases:
    case_recorder_name = (
        f"{comparison_case}_{TRANSFORMER_RATING_KVA:g}kVA"
    )
    transformer_file = RESULTS_DIR / f"out_{case_recorder_name}_xfmr.csv"
    submeter_file = RESULTS_DIR / f"out_{case_recorder_name}_submeter.csv"
    meter_files = {
        house_number: RESULTS_DIR / f"out_{case_recorder_name}_m{house_number}.csv"
        for house_number in SELECTED_HOUSES
    }
    required_files = [transformer_file, submeter_file, *meter_files.values()]
    missing_current_files.extend(
        file.name for file in required_files if not file.is_file()
    )
    if any(not file.is_file() for file in required_files):
        continue

    case_submeter_df = read_recorder(submeter_file)
    case_timestamps = case_submeter_df["timestamp"].tolist()

    case_transformer_df = read_recorder(transformer_file)
    if "current_in_C" not in case_transformer_df.columns:
        raise ValueError(
            f"{transformer_file.name} is missing current_in_C. "
            "Check the transformer recorder properties in main.glm."
        )
    if case_transformer_df["timestamp"].tolist() != case_timestamps:
        raise ValueError(
            f"{transformer_file.name} timestamps do not match the "
            f"{comparison_case} sub-meter recorder."
        )

    transformer_current = case_transformer_df["current_in_C"].apply(
        complex_value
    )
    summary = extrema_summary(
        transformer_current, case_transformer_df["timestamp"], magnitude=True
    )
    current_rows.append((
        comparison_case, "--", "Transformer input", "Phase C",
        summary["Time of max"], summary["Maximum"], summary["Time of min"],
        summary["Minimum"], summary["Average"],
    ))

    for house_number, meter_file in meter_files.items():
        meter_df = check_recorder(
            read_recorder(meter_file), meter_file.name
        )
        if meter_df["timestamp"].tolist() != case_timestamps:
            raise ValueError(
                f"{meter_file.name} timestamps do not match the "
                f"{comparison_case} sub-meter recorder."
            )

        leg_columns = ("measured_current_1", "measured_current_2")
        for column in leg_columns:
            if column not in meter_df.columns:
                raise ValueError(
                    f"{meter_file.name} is missing {column}. "
                    "Check the meter recorder properties in main.glm."
                )

        leg_1 = meter_df[leg_columns[0]].apply(complex_value).apply(abs)
        leg_2 = meter_df[leg_columns[1]].apply(complex_value).apply(abs)

        # Combine the leg label only when the complete recorded time series match.
        if leg_1.equals(leg_2):
            summary = extrema_summary(leg_1, meter_df["timestamp"])
            current_rows.append((
                comparison_case, house_number,
                f"House {house_number} service meter", "Legs 1 & 2",
                summary["Time of max"], summary["Maximum"],
                summary["Time of min"], summary["Minimum"],
                summary["Average"],
            ))
        else:
            for leg_number, current in ((1, leg_1), (2, leg_2)):
                summary = extrema_summary(current, meter_df["timestamp"])
                current_rows.append((
                    comparison_case, house_number,
                    f"House {house_number} service meter", f"Leg {leg_number}",
                    summary["Time of max"], summary["Maximum"],
                    summary["Time of min"], summary["Minimum"],
                    summary["Average"],
                ))

if missing_current_files:
    print("Table 4 is incomplete. Missing recorder files:")
    for missing_file in sorted(set(missing_current_files)):
        print(f"  - {missing_file}")

if current_rows:
    table_4 = pd.DataFrame(current_rows, columns=[
        "Case", "House", "Measurement point", "Phase / leg",
        "Time of max", "Maximum (A)", "Time of min", "Minimum (A)",
        "Average (A)",
    ])
    table_4["Case"] = pd.Categorical(
        table_4["Case"], categories=comparison_cases, ordered=True
    )
    table_4 = table_4.sort_values(
        ["House", "Case"], na_position="first"
    ).reset_index(drop=True)
    print_table_first_column_left(table_4, {
        "Maximum (A)": "{:.3f}".format,
        "Minimum (A)": "{:.3f}".format,
        "Average (A)": "{:.3f}".format,
    })
    print(
        "Note: Current values are magnitudes. Transformer input current is "
        "phase C; service-meter current is reported for both legs together "
        "when their complete time series are identical, otherwise each leg "
        "is listed separately. Each case is calculated from its own recorder files."
    )
else:
    print("No complete current-measurement data were available.")

# Report-ready summary: metrics are rows and the four load-model cases are columns.
if len(report_summary_rows) == len(comparison_cases):
    report_summary_df = pd.DataFrame(report_summary_rows).set_index("Case").T
    report_summary_df = report_summary_df[["const_Z", "const_I", "const_P", "ZIP"]]
    report_summary_df.index.name = "Metric (units)"
    report_summary_df = report_summary_df.reset_index()
    report_summary_df.loc[
        report_summary_df["Metric (units)"] == "Minimum service voltage (V)",
        "Metric (units)",
    ] = "Minimum secondary line-to-line voltage (V12, V)"
    print("\n" + "-" * 100)
    print("SUMMARIZED TABLES FOR THE REPORT")
    print("-" * 100)
    print("\nTABLE 5. FOUR-CASE SUMMARY OF AGGREGATE DEMAND, ENERGY, LOSSES, AND MINIMUM SERVICE VOLTAGE")
    print_table_with_wrapped_headers(
        report_summary_df,
        {
            "Metric (units)": "Metric (units)",
            "const_Z": "const_Z",
            "const_I": "const_I",
            "const_P": "const_P",
            "ZIP": "ZIP",
        },
        {
            "const_P": "{:.3f}".format,
            "const_I": "{:.3f}".format,
            "const_Z": "{:.3f}".format,
            "ZIP": "{:.3f}".format,
        },
    )
    print(
        "Note: Transformer peak P, Q, and S are evaluated at the instant of "
        "maximum transformer input apparent power. Peak primary current is "
        "the maximum magnitude of recorded phase-C transformer input current. "
        "Transformer input energy is integrated from real input power; substation "
        "and customer energies use cumulative meter readings. System losses are "
        "the difference between substation-meter and combined customer-meter "
        "energy. Coincident meter peak is calculated from timestamp-aligned "
        "aggregate P and Q. Minimum secondary line-to-line voltage is the "
        "lowest value among the three houses. For each split-phase service, "
        "V12 is calculated as |V1| + |V2| from the two recorded 120-V "
        "line-to-neutral voltage magnitudes; per-unit voltage uses the nominal "
        "240-V line-to-line base. Water-heater energy is summed across the "
        "three houses."
    )
elif report_summary_rows:
    print("Table 5 not printed because the four-case summary is incomplete.")

# Report-ready per-house comparison, formatted like the supplied reference table.
if four_case_rows:
    table_6_df = pd.DataFrame(four_case_rows, columns=[
        "House", "Case", "House peak (kVA)", "Daily energy (kWh)",
        "Minimum line-to-line voltage (V)", "House maximum current (A)",
    ])
    table_6_df["Case"] = pd.Categorical(
        table_6_df["Case"], categories=comparison_cases, ordered=True
    )
    table_6_df = table_6_df.sort_values(
        ["House", "Case"]
    ).reset_index(drop=True)

    print("\nTABLE 6. INDIVIDUAL SERVICE-METER PEAK APPARENT POWER, DAILY ENERGY, "
          "MINIMUM LINE-TO-LINE VOLTAGE, AND PEAK CURRENT")
    print_table_with_wrapped_headers(
        table_6_df,
        {
            "House": "House",
            "Case": "ZIP case",
            "House peak (kVA)": "Peak S (kVA)",
            "Daily energy (kWh)": "Energy (kWh)",
            "Minimum line-to-line voltage (V)": "V12,min (V / pu)",
            "House maximum current (A)": "I12,max (A)",
        },
        {
            "House peak (kVA)": "{:.3f}".format,
            "Daily energy (kWh)": "{:.3f}".format,
            "Minimum line-to-line voltage (V)": (
                lambda value: f"{value:.2f} / {value / 240.0:.4f}"
            ),
            "House maximum current (A)": "{:.2f}".format,
        },
    )
    print(
        "Note: Each house is grouped across the four load-model cases. "
        "Peak S is the maximum apparent power calculated from timestamp-aligned "
        "service-meter real and reactive power. Energy is the final cumulative "
        "service-meter real-energy reading. V12,min is calculated for each "
        "split-phase service as |V1| + |V2|, using the two recorded 120-V "
        "line-to-neutral voltage magnitudes; per-unit voltage uses a nominal "
        "240-V line-to-line base. I12,max is the maximum recorded current "
        "magnitude on either of the two service-meter legs."
    )

print("\nSAVED FILES")
print(f"Figure: {FIGURE_FILE}")
print("\nAnalysis completed successfully.")

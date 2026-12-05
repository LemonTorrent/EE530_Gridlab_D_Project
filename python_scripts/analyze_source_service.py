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
    if pd.isna(value):
        return "n/a"
    return f"{value:.{significant}g}"

table_rows = [
    ("Sub-meter", sub_meter_average_power, sub_meter_average_reactive_power, sub_meter_energy),
    ("Pole-top XFMR input", transformer_average_input, transformer_average_input_q, None),
    ("Pole-top XFMR output", transformer_average_output, transformer_average_output_q, None),
]
for house_number in SELECTED_HOUSES:
    result = house_results[house_number]
    table_rows.append((
        f"House {house_number}", result["average_power"],
        result["average_reactive_power"], result["energy"]
    ))
table_rows.append((
    "Combined customer meters", combined_average_power,
    combined_average_reactive_power, combined_energy
))

print("AVERAGE POWER AND CUMULATIVE ACTIVE ENERGY")
print(
    f"{'Measurement point':<27}{'P (kW)':>12}{'Q (kvar)':>12}"
    f"{'Energy (kWh)':>15}"
)
print("-" * 66)
for name, p_kw, q_kvar, energy in table_rows:
    print(
        f"{name:<27}{fmt_sig(p_kw):>12}{fmt_sig(q_kvar):>12}"
        f"{fmt_sig(energy):>15}"
    )

# Compare average P and Q across the two transformer boundaries.
# Positive differences indicate that the upstream measurement exceeds the
# downstream measurement. The low-side customer values are the sum of all
# three customer meters at each timestamp, averaged over the simulation.
# Instantaneous active-power differences across each boundary (W).
# Integrate the first 1439 one-minute samples, matching the interval convention
# already used for the shared-transformer loss-energy calculation above.
high_side_difference_w = sub_meter_power - transformer_input
low_side_difference_w = transformer_output - combined_service_power
high_side_loss_energy_kwh = (
    high_side_difference_w.iloc[:-1].sum() * interval_hours / 1000.0
)
low_side_loss_energy_kwh = (
    low_side_difference_w.iloc[:-1].sum() * interval_hours / 1000.0
)

boundary_rows = [
    (
        "High side: Sub-meter -> Pole-top XFMR input",
        sub_meter_average_power,
        transformer_average_input,
        (sub_meter_average_power - transformer_average_input) * 1000.0,
        sub_meter_average_reactive_power,
        transformer_average_input_q,
        (sub_meter_average_reactive_power - transformer_average_input_q) * 1000.0,
    ),
    (
        "Low side: Pole-top XFMR output -> customer meters",
        transformer_average_output,
        combined_average_power,
        (transformer_average_output - combined_average_power) * 1000.0,
        transformer_average_output_q,
        combined_average_reactive_power,
        (transformer_average_output_q - combined_average_reactive_power) * 1000.0,
    ),
]

print("\nSOURCE-TO-SERVICE POWER COMPARISON")
print(
    f"{'Boundary':<50}"
    f"{'Upstream P':>12}{'Downstream P':>14}{'Delta P (W)':>13}"
    f"{'Upstream Q':>12}{'Downstream Q':>14}{'Delta Q (var)':>15}"
)
print("-" * 130)
for boundary, upstream_p, downstream_p, delta_p, upstream_q, downstream_q, delta_q in boundary_rows:
    print(
        f"{boundary:<50}"
        f"{fmt_sig(upstream_p):>12}{fmt_sig(downstream_p):>14}{fmt_sig(delta_p):>13}"
        f"{fmt_sig(upstream_q):>12}{fmt_sig(downstream_q):>14}{fmt_sig(delta_q):>15}"
    )
print("\nACTIVE-ENERGY DIFFERENCES ACROSS TRANSFORMER BOUNDARIES")
energy_rows = [
    ("High side: Sub-meter -> Pole-top XFMR input", high_side_loss_energy_kwh),
    ("Transformer: Pole-top XFMR input -> Pole-top XFMR output", transformer_loss_energy),
    ("Low side: Pole-top XFMR output -> customer meters", low_side_loss_energy_kwh),
]
print(f"{'Boundary':<57}{'Energy difference (kWh)':>25}")
print("-" * 82)
for boundary, energy_kwh in energy_rows:
    print(f"{boundary:<57}{energy_kwh:>25.6f}")
print("Note: Values are active-energy differences calculated from real-power differences.")


print("\nSHARED TRANSFORMER CHECK")
print(f"Average real-power input: {transformer_average_input:.6f} kW")
print(f"Average real-power output: {transformer_average_output:.6f} kW")
print(f"Average real-power loss: {transformer_average_loss_w:.6f} W")
print(f"Average loss as percentage of input: {transformer_loss_percent:.5f} %")
print(f"Maximum recorded loss: {transformer_max_loss_w:.6f} W")
print(f"Maximum-loss timestamp: {transformer_max_loss_time}")
print(f"Estimated transformer loss energy: {transformer_loss_energy:.6f} kWh")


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

print(f"Updated difference-and-voltage figure saved to: {FIGURE_FILE}")

# -----------------------------------------------------------------------------
# FOUR-CASE HOUSE POWER AND VOLTAGE COMPARISON
# This section reads the existing meter CSVs for all four load compositions.
# It does not rerun GridLAB-D. The constant-P case is the percentage baseline.
# -----------------------------------------------------------------------------

print("\nFOUR-CASE HOUSE POWER AND VOLTAGE COMPARISON")
comparison_cases = ("const_Z", "const_I", "const_P", "ZIP")
comparison_results = {}
missing_case_files = []

for comparison_case in comparison_cases:
    comparison_recorder_name = (
        f"{comparison_case}_{TRANSFORMER_RATING_KVA:g}kVA"
    )
    for house_number in SELECTED_HOUSES:
        comparison_file = RESULTS_DIR / (
            f"out_{comparison_recorder_name}_m{house_number}.csv"
        )
        if not comparison_file.is_file():
            missing_case_files.append(comparison_file.name)
            continue

        comparison_df = read_recorder(comparison_file)
        required_comparison_columns = {
            "measured_real_power", "measured_reactive_power",
            "measured_voltage_1", "measured_voltage_2",
        }
        missing_comparison_columns = (
            required_comparison_columns.difference(comparison_df.columns)
        )
        if missing_comparison_columns:
            raise ValueError(
                f"{comparison_file.name} is missing columns: "
                f"{', '.join(sorted(missing_comparison_columns))}"
            )
        if len(comparison_df) != EXPECTED_READINGS:
            raise ValueError(
                f"{comparison_file.name} contains {len(comparison_df)} readings; "
                f"expected {EXPECTED_READINGS}."
            )

        real_power = pd.to_numeric(
            comparison_df["measured_real_power"], errors="raise"
        )
        reactive_power = pd.to_numeric(
            comparison_df["measured_reactive_power"], errors="raise"
        )
        voltage_1 = comparison_df["measured_voltage_1"].apply(
            lambda value: abs(complex_value(value))
        )
        voltage_2 = comparison_df["measured_voltage_2"].apply(
            lambda value: abs(complex_value(value))
        )
        service_voltage = (voltage_1 + voltage_2) / 2.0

        comparison_results[(comparison_case, house_number)] = {
            "average_p_kw": real_power.mean() / 1000.0,
            "average_q_kvar": reactive_power.mean() / 1000.0,
            "average_voltage": service_voltage.mean(),
            "minimum_voltage": service_voltage.min(),
            "maximum_voltage": service_voltage.max(),
        }

if missing_case_files:
    print(
        "Comparison is incomplete. The following recorder files are missing:"
    )
    for missing_file in missing_case_files:
        print(f"  - {missing_file}")
    print(
        "Run the missing GridLAB-D cases, then rerun this analysis to obtain "
        "the complete four-case comparison."
    )

if comparison_results:
    print(
        f"{'Case':<10}{'House':>7}{'P avg (kW)':>14}{'Q avg (kvar)':>15}"
        f"{'V avg (V)':>14}{'V min (V)':>12}{'V max (V)':>12}"
        f"{'V avg - 120V':>15}"
        f"{'P change vs const_P (%)':>25}{'V change vs const_P (%)':>25}"
    )
    print("-" * 154)

    for comparison_case in comparison_cases:
        for house_number in SELECTED_HOUSES:
            key = (comparison_case, house_number)
            if key not in comparison_results:
                continue
            result = comparison_results[key]
            baseline = comparison_results.get(("const_P", house_number))
            if baseline and baseline["average_p_kw"] != 0:
                delta_p_percent = (
                    (result["average_p_kw"] - baseline["average_p_kw"])
                    / baseline["average_p_kw"] * 100.0
                )
            else:
                delta_p_percent = float("nan")
            if baseline and baseline["average_voltage"] != 0:
                delta_voltage_percent = (
                    (result["average_voltage"] - baseline["average_voltage"])
                    / baseline["average_voltage"] * 100.0
                )
            else:
                delta_voltage_percent = float("nan")

            voltage_deviation_from_nominal = result["average_voltage"] - 120.0

            print(
                f"{comparison_case:<10}{house_number:>7}"
                f"{result['average_p_kw']:>14.6f}"
                f"{result['average_q_kvar']:>15.6f}"
                f"{result['average_voltage']:>14.6f}"
                f"{result['minimum_voltage']:>12.3f}"
                f"{result['maximum_voltage']:>12.3f}"
                f"{voltage_deviation_from_nominal:>15.6f}"
                f"{delta_p_percent:>25.4f}"
                f"{delta_voltage_percent:>25.6f}"
            )

    print(
        "\nP and V percentage changes are relative to the same house in "
        "the const_P case. 'V avg - 120V' is the average service-voltage "
        "difference from the 120-V nominal value; positive means above 120 V "
        "and negative means below 120 V."
    )
else:
    print("No comparison recorder files were available.")

print("\nAnalysis completed successfully.")

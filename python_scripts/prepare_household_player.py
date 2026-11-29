# Prepare a GridLAB-D player input from a household demand profile.
#
# Input: Household real-power demand in kW.
# Conversion:
#   1. Convert kW to W.
#   2. Convert real power to apparent power using the assumed lagging
#      power factor: S (VA) = P (kW) * 1000 / PF.
#
# Output:
#   Timestamp and apparent power (VA), suitable for the GridLAB-D
#   base_power_12 player property.
#
# Usage examples:
#   python python_scripts/prepare_household_player.py --house 1 --profile 5
#   python python_scripts/prepare_household_player.py --house 2 --profile 6
#   python python_scripts/prepare_household_player.py --house 3 --profile 7

import argparse
import csv
from pathlib import Path

# Study assumption: common lagging power factor for all household profiles.
POWER_FACTOR = 0.95


def parse_args():
    parser = argparse.ArgumentParser(
        description="Create a GridLAB-D player file from a household profile."
    )
    parser.add_argument(
        "--house",
        type=int,
        required=True,
        choices=(1, 2, 3),
        help="House number (1, 2, or 3).",
    )
    parser.add_argument(
        "--profile",
        type=int,
        required=True,
        help="Household profile number (for example, 5, 6, or 7).",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    input_file = Path(
        f"data/household_profiles/house_profile_{args.profile}.csv"
    )
    output_file = Path(
        "results/output_data/"
        f"profile_player_h{args.profile}_h{args.house}.csv"
    )

    if not input_file.exists():
        raise FileNotFoundError(f"Input file not found: {input_file}")

    output_file.parent.mkdir(parents=True, exist_ok=True)

    count = 0

    with input_file.open("r", newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)

        expected_columns = {"Time", "house power (kW)"}
        if not expected_columns.issubset(reader.fieldnames or []):
            raise ValueError(
                f"Unexpected CSV columns: {reader.fieldnames}"
            )

        with output_file.open("w", newline="", encoding="utf-8") as target:
            writer = csv.writer(target)

            for row in reader:
                timestamp = row["Time"]
                real_power_kw = float(row["house power (kW)"])

                # Convert real power from kW to W.
                real_power_w = real_power_kw * 1000

                # Convert real power to apparent power in VA.
                apparent_power_va = real_power_w / POWER_FACTOR

                writer.writerow([
                    timestamp,
                    f"{apparent_power_va:.6f}",
                ])

                count += 1

    print(f"Input profile: {input_file}")
    print(f"Player file created: {output_file}")
    print(f"Number of readings processed: {count}")
    print(f"Assumed power factor: {POWER_FACTOR}")


if __name__ == "__main__":
    main()

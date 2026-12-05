Planned contents:
    - Data processing.
    - Demand analysis.
    - ZIP model comparisons.
    - Plotting and visualization.

This folder contains Python scripts used for processing data, analyzing simulation results, and generating plots.

## Preparing GridLAB-D profiles

Run `python python_scripts/prepare_players.py` from the project root (or invoke the script by absolute path). It uses `house_profile_1.csv`, `house_profile_2.csv`, and `house_profile_3.csv` to generate the three load players and `GridLAB-D_models/generated_houses.glm` with the corresponding three houses, shared water-draw input, and recorders. Other profile files in the folder are ignored.

The running model follows the upstream Node 1-to-Node 4 feeder topology and center-tapped service-transformer structure in `GridLAB-D_models/IEEE_Node_4_Feeder.glm`. The generated houses connect to the service transformer's split-phase secondary.

Run the model after preparing the files:

```powershell
gridlabd -D Z_FRAC=0.0 -D I_FRAC=0.0 -D P_FRAC=1.0 -D CASE_NAME=const_P -D XFMR_KVA=25 GridLAB-D_models/three_house_base.glm
```

Run the preparation script again whenever one of the three selected profiles changes.

## Plotting simulation results

Run `python python_scripts/plot_results.py` from the project root after a simulation. The script discovers complete household meter result sets in `results/` and saves daily household, water-heater, combined-service, and transformer demand plots in `figures/`. It plots real power in kW, includes individual house curves and totals where applicable, and writes separate figures for each case and simulated date. Household demand is calculated as each service meter's real power minus its separately recorded water-heater real power.

## Comparing transformer source and service power

After running a model that records `power_in` on `shared_xfmr` and
`measured_real_power` on each of the three service meters, run:

```powershell
python python_scripts/source_to_service.py
```

The script aligns the transformer and service recorder timestamps, compares
transformer input real power with the sum of the three service-meter real
powers, and integrates each one-minute sample over its recorder interval to
calculate kWh. It checks power and energy balance arithmetic and reports
whether transformer input covers combined service demand at every sample
(allowing a 1 W rounding tolerance) and over the full energy interval. The
source-to-service difference includes losses between the recorded
transformer input and the service meters, as well as any measurement/model
balance difference.

It saves per-sample power and cumulative energy to
`results/source_to_service_<case>_<rating>kVA.csv`, run summaries to
`results/source_to_service_summary.csv`, and an SVG comparison view to `figures/`.
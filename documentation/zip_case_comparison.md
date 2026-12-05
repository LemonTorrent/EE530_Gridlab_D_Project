# Four-case ZIP load comparison

All cases use the same one-day household profiles, explicit water-heater objects and water draws, model initial conditions, and feeder/service configuration. Transformer rating: 400 kVA.

The ZIP model is applied only to the three `triplex_load` objects. Water heaters remain explicit residential objects and their electrical demand is included in the service-meter measurements; their operation can respond to voltage changes.

The household input profile is converted from real kW to base VA as `P_kW * 1000 / 0.95` for `base_power_12`. This gives the same nominal real-power profile at 120 V across cases. ZIP component power factors are all set to 0.95 lagging as a study assumption, not inferred from the profile data.

## Comparison

| ZIP case | Z / I / P fractions | Peak coincident apparent power (kVA) | Minimum service voltage (V) | Daily service energy (kWh) |
|---|---:|---:|---:|---:|
| Constant power | 0 / 0 / 1 | 16.599 | 119.676 | 88.185 |
| Constant current | 0 / 1 / 0 | 16.596 | 119.677 | 88.172 |
| Constant impedance | 1 / 0 / 0 | 16.584 | 119.677 | 88.156 |
| Mixed ZIP | 0.4 / 0.3 / 0.3 | 16.592 | 119.677 | 88.169 |

Peak coincident apparent power is the maximum over the day of `sqrt((sum service real power)^2 + (sum service reactive power)^2)`. Minimum voltage is the lowest magnitude across both measured service legs for all three houses. Daily energy is the integrated real power from all three service meters over the 1,440 one-minute samples.

## Observed differences and voltage dependence

- **Peak apparent power:** Constant power is highest at 16.599 kVA; Constant impedance is lowest at 16.584 kVA (-0.09% from the highest case).
- **Minimum service voltage:** Constant current has the highest minimum at 119.677 V, while Constant power has the lowest at 119.676 V.
- **Daily service energy:** Constant power is highest at 88.185 kWh; Constant impedance is lowest at 88.156 kWh (-0.03% from the highest case).
- **Why the differences are small:** minimum service voltage spans only 0.001 V across cases. The lowest value is 0.324 V below the 120 V nominal level, so the voltage-dependent portions of the ZIP loads remain close to their nominal-voltage demand.
- At nominal voltage, all four ZIP compositions represent the same input real-power profile and 0.95 lagging power factor. Their measured results differ because the ZIP components respond differently to voltage: constant-power demand holds real power approximately fixed and draws more current as voltage falls; constant-current demand changes real power roughly in proportion to voltage; constant-impedance demand changes real power roughly with voltage squared. The mixed case combines these effects in the specified 40/30/30 fractions.
- These voltage responses alter coincident demand, voltage drop, and daily energy. The direction and size of the observed differences depend on the operating voltages and feeder impedances. The table measures total service-meter load, including explicit water heaters; any water-heater output change is a response of the fixed heater model, not a replacement by ZIP loads.

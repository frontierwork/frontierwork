# vibclean

Cleans accelerometer recordings from the bearing test rigs before they go to
the wear estimator and the weekly spectrum report.

    python -m vibclean clean --config configs/rig_a.toml --in data/rig_a/run_0412.csv --out cleaned.csv
    python -m vibclean spectrum --config configs/rig_a.toml --in cleaned.csv --freqs 25,120,310

A recording is a CSV file with the header `t,x`: time in seconds, acceleration
in g. `clean` writes the same rows with the same `t` values. `spectrum` prints
`freq_hz,amplitude`, one row per requested frequency.

## What reads the cleaned files

- The wear estimator reads the amplitude of the bearing line at 120 Hz. It was
  calibrated on cleaned files and tolerates an error of ±5 % on that amplitude.
  The bearing line sits at 120 Hz on every rig: same bearing, same shaft speed.
- The weekly report plots the shaft line (25 Hz) and the gear-mesh line (310 Hz).

## Cleaning steps

Each rig has a config under `configs/`. Its `[clean]` table lists the steps.

- `detrend = "linear"` removes the sensor's offset and slow drift by
  subtracting the least-squares line.
- `mains_hz = 50.0` removes mains hum: the least-squares sinusoid at that
  frequency is fitted over the whole recording and subtracted. Leave the key
  out and the step is skipped.
- `mains_harmonics = [1, 3]` lists which multiples of `mains_hz` to remove
  (default `[1]`). List only the harmonics that are hum on that rig: on a
  60 Hz rig the second harmonic is 120 Hz, the bearing line.

## Tests

    python -m unittest discover -s tests

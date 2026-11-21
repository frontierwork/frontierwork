# Bearing rig measurements

`runsheet.csv` lists every run taken on the rigs, one row per run. It is kept
by hand in a text editor.

| Column | Holds |
|---|---|
| `run` | Run number |
| `rig` | Rig letter |
| `date` | Day of the run, `YYYY-MM-DD` |
| `sample_rate_hz` | Sample rate of the accelerometer channel |
| `duration_s` | Length of the record |
| `status` | `accepted`, `rejected` or `planned` |
| `note` | Free text |

The weekly summary is printed from the sheet and pasted into the Friday
report; `reports/` keeps the earlier ones.

    python3 tools/summarise.py runsheet.csv

The script stops with an error at a row it cannot read.

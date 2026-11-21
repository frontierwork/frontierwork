import csv
import sys

COLUMNS = ["run", "rig", "date", "sample_rate_hz", "duration_s", "status", "note"]
STATUSES = ("accepted", "rejected", "planned")


def read(path):
    rows = []
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        if next(reader, None) != COLUMNS:
            sys.exit(f"{path}: the first line must be {','.join(COLUMNS)}")
        for number, fields in enumerate(reader, start=2):
            if not fields:
                continue
            if len(fields) != len(COLUMNS):
                sys.exit(f"{path}:{number}: expected {len(COLUMNS)} fields, found {len(fields)}")
            row = dict(zip(COLUMNS, fields))
            for column in ("run", "sample_rate_hz", "duration_s"):
                if not row[column].isdigit():
                    sys.exit(f"{path}:{number}: {column} must be a whole number, found {row[column]!r}")
            if row["status"] not in STATUSES:
                sys.exit(f"{path}:{number}: status must be one of {', '.join(STATUSES)}, found {row['status']!r}")
            rows.append(row)
    return rows


def main(argv):
    if len(argv) != 2:
        sys.exit("usage: summarise.py runsheet.csv")
    rows = read(argv[1])
    for rig in sorted({row["rig"] for row in rows}):
        mine = [row for row in rows if row["rig"] == rig]
        count = {status: sum(row["status"] == status for row in mine) for status in STATUSES}
        seconds = sum(int(row["duration_s"]) for row in mine if row["status"] == "accepted")
        print(f"rig {rig}: {count['accepted']} accepted, {count['rejected']} rejected, "
              f"{count['planned']} planned, {seconds} s accepted")


if __name__ == "__main__":
    main(sys.argv)

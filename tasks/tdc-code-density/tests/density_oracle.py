import csv
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import random

CHANNELS = ('START', 'STOP')
FIELDS = ('dataset_id', 'channel', 'event_id', 'dataset_split', 'sample_status', 'raw_taps_hex')


def round_half_up(value):
    return (value.numerator * 2 + value.denominator) // (2 * value.denominator)


def centers(counts, total, period):
    cumulative = 0
    result = []
    for index, count in enumerate(counts):
        if 0 < index < len(counts) - 1:
            result.append(round_half_up(Fraction(period * (2 * cumulative + count), 2 * total)))
        cumulative += count
    return result


def _collision_histogram(taps):
    return [40, 5, 5] + [60] * (taps - 3) + [40]


def _alternating_invalid(taps):
    value = 0
    for bit in range(0, taps, 2):
        value |= 1 << bit
    return value


def _interior_bubble(taps):
    if taps < 8:
        return ((1 << 1) - 1) ^ (1 << 3)
    return ((1 << 3) - 1) ^ (1 << 5)


def make_case(folder, *, seed=71329, taps=8, period=20000, fault='', validation_seed=7, hist_override=None):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    if hist_override is not None:
        if set(hist_override) != set(CHANNELS) or any(
                len(hist_override[c]) != taps + 1 or any(type(v) is not int or v < 0 for v in hist_override[c])
                for c in CHANNELS):
            raise ValueError('hist_override must map both channels to taps+1 nonnegative ints')
        hist = {c: list(hist_override[c]) for c in CHANNELS}
    elif fault == 'integer-collision':
        period = max(16, taps * 2)
        base_hist = _collision_histogram(taps)
        hist = {c: list(base_hist) for c in CHANNELS}
    else:
        hist = {c: [rng.randint(8, 25) for _ in range(taps + 1)] for c in CHANNELS}
    held = random.Random(validation_seed)
    validation = {c: [held.randint(2, 13) for _ in range(taps + 1)] for c in CHANNELS}
    if fault == 'missing-bin':
        hist['START'][3] = 0
    elif fault == 'missing-bin-stop':
        hist['STOP'][3] = 0
    elif fault == 'low-bin-count':
        hist['START'][2] = 4
    elif fault == 'integer-collision' and hist_override is not None:
        period = max(16, taps * 2)

    hex_width = taps // 4
    rows = []
    totals = {c: {'calibration': sum(hist[c]), 'validation': sum(validation[c])} for c in CHANNELS}
    for c in CHANNELS:
        for split, counts in [('calibration', hist[c]), ('validation', validation[c])]:
            index = 0
            for code, count in enumerate(counts):
                raw_hex = f'{(1 << code) - 1:0{hex_width}x}'
                for _ in range(count):
                    rows.append(dict(
                        dataset_id=f'density-{seed}',
                        channel=c,
                        event_id=f'{split}-{c}-{index}',
                        dataset_split=split,
                        sample_status='CAPTURED',
                        raw_taps_hex=raw_hex,
                    ))
                    index += 1

    manifest = dict(
        schema_version=1,
        dataset_id=f'density-{seed}',
        source_kind='SYNTHETIC_NOT_HARDWARE',
        rows_file='samples.csv',
        taps=taps,
        period_units=period,
        time_unit_ps='1',
        table_version=seed + 1,
        context=dict(
            device_id='SOFTWARE_FIXTURE',
            implementation_sha256='',
            conditions='No physical acquisition',
            clock_reference='Synthetic clock period',
        ),
        acquisition=dict(
            mode='FIRST_CLOCK_AFTER_EVENT_UNFILTERED',
            uniform_phase_confirmed=True,
            all_attempts_recorded_confirmed=True,
            sampling_definition_confirmed=True,
            notes='Synthetic complete event population',
        ),
        expected_events=totals,
        min_counts_per_interior_bin=5,
        evidence=[],
    )
    for role in ('implementation', 'acquisition', 'phase'):
        path = folder / (role + '.txt')
        path.write_text(f'{role}: synthetic fixture {seed}; no hardware evidence\n', encoding='utf-8')
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest['evidence'].append(dict(role=role, file=path.name, sha256=sha))
        if role == 'implementation':
            manifest['context']['implementation_sha256'] = sha

    def _channel_cal_indices(ch):
        return [i for i, r in enumerate(rows) if r['channel'] == ch and r['dataset_split'] == 'calibration']

    if fault == 'missing-evidence':
        manifest['evidence'].pop()
    elif fault == 'biased-mode':
        manifest['acquisition']['mode'] = 'FIRST_NONZERO_TRANSACTION'
    elif fault == 'unconfirmed-phase':
        manifest['acquisition']['uniform_phase_confirmed'] = False
    elif fault == 'unconfirmed-attempts':
        manifest['acquisition']['all_attempts_recorded_confirmed'] = False
    elif fault == 'unconfirmed-sampling':
        manifest['acquisition']['sampling_definition_confirmed'] = False
    elif fault == 'missing-event':
        rows.pop(_channel_cal_indices('START')[1])
    elif fault == 'missing-event-stop':
        rows.pop(_channel_cal_indices('STOP')[1])
    elif fault == 'invalid-code':
        rows[_channel_cal_indices('START')[2]]['raw_taps_hex'] = f'{_alternating_invalid(taps):0{hex_width}x}'
    elif fault == 'invalid-code-stop':
        rows[_channel_cal_indices('STOP')[2]]['raw_taps_hex'] = f'{_alternating_invalid(taps):0{hex_width}x}'
    elif fault == 'interior-bubble':
        rows[_channel_cal_indices('START')[2]]['raw_taps_hex'] = f'{_interior_bubble(taps):0{hex_width}x}'
    elif fault == 'near-rails':
        bit = 1 << (taps - 3)
        for channel in CHANNELS:
            selected = [rows[i] for i in _channel_cal_indices(channel)]
            for row, raw in zip(selected, (bit, ((1 << taps) - 1) ^ bit)):
                row['raw_taps_hex'] = f'{raw:0{hex_width}x}'
    elif fault == 'duplicate-event':
        idxs = _channel_cal_indices('START')
        rows[idxs[3]] = dict(rows[idxs[2]])
    elif fault == 'duplicate-event-stop':
        idxs = _channel_cal_indices('STOP')
        rows[idxs[3]] = dict(rows[idxs[2]])
    elif fault == 'validation-leak':
        src = rows[_channel_cal_indices('START')[2]]
        val = next(r for r in rows if r['channel'] == 'STOP' and r['dataset_split'] == 'validation')
        val['event_id'] = src['event_id']
    elif fault == 'validation-leak-same-ch':
        src = rows[_channel_cal_indices('START')[2]]
        val = next(r for r in rows if r['channel'] == 'START' and r['dataset_split'] == 'validation')
        val['event_id'] = src['event_id']
    elif fault == 'non-captured-status':
        rows[_channel_cal_indices('START')[2]]['sample_status'] = 'DROPPED'

    with (folder / 'samples.csv').open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    if fault == 'evidence-tamper':
        (folder / 'phase.txt').write_text('changed evidence\n', encoding='utf-8')
    elif fault == 'path-traversal-rows':
        escape_csv = folder.parent / 'escape_samples.csv'
        escape_csv.write_bytes((folder / 'samples.csv').read_bytes())
        manifest['rows_file'] = '../escape_samples.csv'
    elif fault == 'path-traversal-evidence':
        escape_ev = folder.parent / 'escape_evidence.txt'
        escape_ev.write_text('outside bundle evidence\n', encoding='utf-8')
        manifest['evidence'][2]['file'] = '../escape_evidence.txt'
        manifest['evidence'][2]['sha256'] = hashlib.sha256(escape_ev.read_bytes()).hexdigest()

    (folder / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    expected = {c: centers(hist[c], totals[c]['calibration'], period) for c in CHANNELS}
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.is_file()}
    return dict(
        manifest=manifest,
        values=expected,
        histograms=hist,
        input_hashes=hashes,
        fault=fault,
        generation_allowed=not bool(fault),
    )


def read_values(folder, expected):
    path = Path(folder) / 'table.json'
    if not path.is_file():
        return None
    table = json.loads(path.read_text(encoding='utf-8'))
    values = table['values']
    for channel in CHANNELS:
        if not isinstance(values.get(channel), list) or any(type(x) is not int for x in values[channel]):
            raise ValueError('calibration entries are not integers')
    return values

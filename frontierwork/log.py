from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import csv
import fcntl
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import statistics
import time
import uuid

SCHEMA = 'benchmark-log/v1'
TOKEN_FIELDS = ('input_tokens', 'cache_read_tokens', 'cache_write_tokens',
                'output_tokens', 'reasoning_tokens', 'total_tokens',
                'cache_write_5m_tokens', 'cache_write_1h_tokens')
SECRET = re.compile(r'^(?:.*[-_])?(authorization|api[-_]?key|access[-_]?token|refresh[-_]?token|'
                    r'auth[-_]?token|password|passwd|secret|client[-_]?secret|token)$', re.I)
try:
    CLOCK = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
except OSError:
    CLOCK = str(uuid.uuid4())


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def clean(value):
    if isinstance(value, dict):
        return {str(k): '[REDACTED]' if SECRET.fullmatch(str(k)) else clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    return value


def encode(value):
    return json.dumps(clean(value), ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            stream.write(json.dumps(clean(value), ensure_ascii=False, allow_nan=False, indent=2) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def number(value, *, integer=False):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError('Metric must be a nonnegative number or null')
    if not math.isfinite(float(value)) or value < 0 or (integer and int(value) != value):
        raise ValueError('Invalid metric value')
    return int(value) if integer else float(value)


def _nested(value, *keys):
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def normalize_usage(usage=None, provider='canonical'):
    if hasattr(usage, 'model_dump'):
        usage = usage.model_dump()
    u = usage or {}
    if not isinstance(u, dict):
        raise ValueError('Usage must be a mapping')
    out = dict.fromkeys(TOKEN_FIELDS)
    if provider == 'openai':
        out.update(input_tokens=u.get('input_tokens', u.get('prompt_tokens')),
                   output_tokens=u.get('output_tokens', u.get('completion_tokens')),
                   cache_read_tokens=_nested(u, 'input_tokens_details', 'cached_tokens')
                       if 'input_tokens_details' in u else _nested(u, 'prompt_tokens_details', 'cached_tokens'),
                   reasoning_tokens=_nested(u, 'output_tokens_details', 'reasoning_tokens')
                       if 'output_tokens_details' in u else _nested(u, 'completion_tokens_details', 'reasoning_tokens'))
        out['cache_write_tokens'] = 0 if u else None
    elif provider == 'anthropic':
        cache_read = number(u.get('cache_read_input_tokens', 0), integer=True) if u else None
        cache_write = number(u.get('cache_creation_input_tokens', 0), integer=True) if u else None
        fresh = number(u.get('input_tokens'), integer=True)
        out.update(input_tokens=fresh + cache_read + cache_write if fresh is not None else None,
                   cache_read_tokens=cache_read, cache_write_tokens=cache_write,
                   output_tokens=u.get('output_tokens'),
                   cache_write_5m_tokens=_nested(u, 'cache_creation', 'ephemeral_5m_input_tokens'),
                   cache_write_1h_tokens=_nested(u, 'cache_creation', 'ephemeral_1h_input_tokens'))
    elif provider == 'gemini':
        prompt = u.get('prompt_token_count', u.get('promptTokenCount'))
        cached = u.get('cached_content_token_count', u.get('cachedContentTokenCount'))
        candidates = number(u.get('candidates_token_count', u.get('candidatesTokenCount')), integer=True)
        thoughts = number(u.get('thoughts_token_count', u.get('thoughtsTokenCount')), integer=True)
        output_tokens = candidates + (thoughts or 0) if candidates is not None else thoughts
        out.update(input_tokens=prompt,
                   cache_read_tokens=cached if cached is not None else (0 if u else None),
                   cache_write_tokens=0 if u else None,
                   output_tokens=output_tokens,
                   reasoning_tokens=thoughts)
    elif provider == 'canonical':
        out.update({k: u.get(k) for k in TOKEN_FIELDS})
    else:
        raise ValueError('Unknown usage provider; use canonical, openai, anthropic or gemini')
    out = {k: number(v, integer=True) for k, v in out.items()}
    inp, read, write, output, reasoning = (out[k] for k in TOKEN_FIELDS[:5])
    if inp is not None and (read or 0) + (write or 0) > inp:
        raise ValueError('Cache subsets exceed total input tokens')
    if output is not None and reasoning is not None and reasoning > output:
        raise ValueError('Reasoning tokens exceed total output tokens')
    if write is not None and (out['cache_write_5m_tokens'] or 0) + (out['cache_write_1h_tokens'] or 0) > write:
        raise ValueError('TTL cache subsets exceed cache writes')
    if inp is not None and output is not None:
        total = inp + output
        if out['total_tokens'] is not None and out['total_tokens'] != total:
            raise ValueError('Total tokens disagree with input plus output')
        out['total_tokens'] = total
    return out


def pricing_file(path=None):
    if path is None:
        return None
    value = json.loads(Path(path).read_text())
    return validate_prices(value)


def validate_prices(value):
    if value is None:
        return None
    if not isinstance(value, dict) or value.get('currency') != 'USD' or not value.get('version') or not isinstance(value.get('models'), dict):
        raise ValueError('Pricing requires currency=USD, version and an exact-model models mapping')
    for rates in value['models'].values():
        if not isinstance(rates, dict):
            raise ValueError('Each model price must be a rate mapping')
        if set(rates) - {'input_per_million', 'output_per_million', 'cache_read_per_million',
                         'cache_write_per_million', 'cache_write_5m_per_million', 'cache_write_1h_per_million'}:
            raise ValueError('Unsupported price field')
        for rate in rates.values():
            try:
                number(Decimal(str(rate)))
            except ArithmeticError as error:
                raise ValueError('Invalid price') from error
    return value


def estimate_cost(usage, model, prices=None):
    rates = (prices or {}).get('models', {}).get(model)
    if rates is None or usage['input_tokens'] is None or usage['output_tokens'] is None:
        return None
    inp, read, write = (usage[k] for k in ('input_tokens', 'cache_read_tokens', 'cache_write_tokens'))
    if read is None or write is None:
        values = [rates.get(k) for k in ('input_per_million', 'cache_read_per_million', 'cache_write_per_million')]
        if None in values or len({Decimal(str(x)) for x in values}) != 1:
            return None
        read = write = 0
    total = Decimal(0)
    one_hour = usage.get('cache_write_1h_tokens') or 0
    five_min = usage.get('cache_write_5m_tokens') or 0
    for count, key in ((inp - read - write, 'input_per_million'), (read, 'cache_read_per_million'),
                       (write - one_hour - five_min, 'cache_write_per_million'),
                       (five_min, 'cache_write_5m_per_million'), (one_hour, 'cache_write_1h_per_million'),
                       (usage['output_tokens'], 'output_per_million')):
        if count:
            if key not in rates:
                return None
            total += Decimal(count) * Decimal(str(rates[key])) / Decimal(1_000_000)
    return float(total)


def strict_sum(values):
    values = list(values)
    return sum(values) if values and all(v is not None for v in values) else None


def money_sum(values):
    return float(sum((Decimal(str(v)) for v in values), Decimal(0)))


def merge_usage(rows):
    return {k: strict_sum(row.get(k) for row in rows) for k in TOKEN_FIELDS}


def iso_duration(start, end):
    if not start or not end:
        return None
    a, b = (datetime.fromisoformat(t.replace('Z', '+00:00')) for t in (start, end))
    if a.tzinfo is None or b.tzinfo is None:
        raise ValueError('Timezone required for trial timestamps')
    return number((b - a).total_seconds())


def event_duration(start, end):
    if 'duration_s' in end:
        return number(end['duration_s'])
    if start.get('clock_id') == end.get('clock_id'):
        return number((end['monotonic_ns'] - start['monotonic_ns']) / 1e9)
    return iso_duration(start['timestamp'], end['timestamp'])


class EventStore:

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / 'events.jsonl'

    @contextmanager
    def locked(self):
        with (self.directory / '.lock').open('a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _read(self):
        data = self.path.read_bytes() if self.path.exists() else b''
        lines = data.splitlines(keepends=True)
        rows, issues = [], []
        for index, line in enumerate(lines):
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or 'event' not in row:
                    raise ValueError('Invalid event envelope')
                rows.append(row)
            except (ValueError, UnicodeDecodeError):
                if not line.endswith(b'\n') and index == len(lines) - 1:
                    issues.append('ignored_torn_final_event')
                else:
                    raise ValueError(f'Corrupt event at line {index + 1}: {self.path}')
        return rows, issues

    def _tail(self):
        if not self.path.exists():
            return b'', 0
        with self.path.open('rb') as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            length = min(size, 4096)
            while length:
                stream.seek(size - length)
                data = stream.read()
                if length == size or data.rstrip(b'\n').count(b'\n') >= 2:
                    return data, size - length
                length = min(size, length * 2)
        return b'', 0

    def _last(self):
        data, offset = self._tail()
        lines = data.splitlines(keepends=True)
        if offset:
            lines = lines[1:]
        for line in reversed(lines):
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or 'event' not in row:
                    raise ValueError('Invalid event envelope')
                return row
            except (ValueError, UnicodeDecodeError):
                if line.endswith(b'\n'):
                    raise ValueError('Corrupt completed event')
        return None

    def _append(self, event, payload):
        if {'schema_version', 'event_id', 'event', 'timestamp', 'monotonic_ns', 'clock_id'} & payload.keys():
            raise ValueError('Reserved event envelope field')
        data, offset = self._tail()
        if data and not data.endswith(b'\n'):
            cut = data.rfind(b'\n') + 1
            tail = data[cut:]
            try:
                parsed = json.loads(tail)
                if not isinstance(parsed, dict) or 'event' not in parsed:
                    raise ValueError('Invalid event envelope')
            except (ValueError, UnicodeDecodeError):
                recovery = self.directory / ('torn-event-' + uuid.uuid4().hex + '.bin')
                with recovery.open('xb') as stream:
                    stream.write(tail)
                    stream.flush()
                    os.fsync(stream.fileno())
                with self.path.open('r+b') as stream:
                    stream.truncate(offset + cut)
                    stream.flush()
                    os.fsync(stream.fileno())
                self._append('log.recovery', {'bytes': len(tail), 'artifact': recovery.name})
            else:
                with self.path.open('ab') as stream:
                    stream.write(b'\n')
                    stream.flush()
                    os.fsync(stream.fileno())
        row = {'schema_version': SCHEMA, 'event_id': str(uuid.uuid4()), 'event': event,
               'timestamp': now(), 'monotonic_ns': time.monotonic_ns(), 'clock_id': CLOCK, **payload}
        with self.path.open('ab') as stream:
            stream.write((encode(row) + '\n').encode())
            stream.flush()
            os.fsync(stream.fileno())
        return row

    def snapshot(self):
        with self.locked():
            rows, issues = self._read()
            value = summarize_events(rows, issues)
            atomic_json(self.directory / 'summary.json', value)
        return value


def _cost_summary(rows, prices=None):
    costs = [r.get('cost_usd') for r in rows]
    return {'llm_cost_usd': money_sum(costs) if costs and all(c is not None for c in costs) else None,
            'known_llm_cost_usd': money_sum(c for c in costs if c is not None),
            'costed_records': sum(c is not None for c in costs), 'records': len(rows),
            'coverage': 'complete' if rows and all(c is not None for c in costs) else 'partial' if any(c is not None for c in costs) else 'unreported',
            'sources': sorted({r['cost_source'] for r in rows if r.get('cost_source')}),
            'compute_cost_usd': None, 'total_cost_usd': None, 'currency': 'USD', 'pricing': prices}


def summarize_events(rows, issues=()):
    starts = [r for r in rows if r['event'] == 'run.start']
    if len(starts) != 1:
        raise ValueError('Expected one run.start event')
    first = starts[0]
    last = next((r for r in reversed(rows) if r['event'] == 'run.finish'), None)
    opened = {r['span_id']: r for r in rows if r['event'] == 'span.start'}
    ended = {r['span_id']: r for r in rows if r['event'] == 'span.end'}
    calls, tools, phases = [], [], {}
    for ident, start in opened.items():
        end = ended.get(ident)
        if start['kind'] == 'phase':
            phases.setdefault(start['name'], []).append(event_duration(start, end) if end else None)
            continue
        row = {**start, **(end or {}), 'status': end.get('status', 'ok') if end else 'unfinished',
               'duration_s': event_duration(start, end) if end else None}
        if start['kind'] == 'llm':
            row['usage'] = (end or {}).get('usage', normalize_usage())
            calls.append(row)
        else:
            tools.append(row)
    usage = merge_usage([r['usage'] for r in calls])
    attempts_known = bool(calls) and all(r.get('attempt') is not None for r in calls)
    costs = _cost_summary(calls, first.get('pricing'))
    compute = [r['cost_usd'] for r in rows if r['event'] == 'compute.cost']
    if compute:
        costs['compute_cost_usd'] = money_sum(compute)
        costs['compute_cost_components'] = [{k: r[k] for k in ('cost_usd', 'source', 'component')}
                                           for r in rows if r['event'] == 'compute.cost']
    if costs['llm_cost_usd'] is not None and costs['compute_cost_usd'] is not None:
        costs['total_cost_usd'] = money_sum([costs['llm_cost_usd'], costs['compute_cost_usd']])
    resources = [r['metrics'] for r in rows if r['event'] == 'resource.sample']
    resource_max = {key: max(r[key] for r in resources if r.get(key) is not None)
                    for key in {k for r in resources for k in r} if any(r.get(key) is not None for r in resources)}
    return {'schema_version': SCHEMA, 'run_id': first['run_id'], 'metadata': first['metadata'],
            'status': last['status'] if last else 'open',
            'result': last['result'] if last else {'score': None, 'scorable': False, 'reason': 'not_finalized'},
            'timing': {'started_at': first['timestamp'], 'finished_at': last['timestamp'] if last else None,
                       'is_final': last is not None,
                       'end_to_end_s': event_duration(first, last) if last else None,
                       'phases_s': {k: strict_sum(v) for k, v in phases.items()},
                       'llm_request_sum_s': strict_sum(r['duration_s'] for r in calls),
                       'tool_sum_s': strict_sum(r['duration_s'] for r in tools),
                       'llm_latency_samples': sum(r['duration_s'] is not None for r in calls),
                       'llm_latency_p50_s': percentile([r['duration_s'] for r in calls if r['duration_s'] is not None], .5),
                       'llm_latency_p95_s': percentile([r['duration_s'] for r in calls if r['duration_s'] is not None], .95),
                       'ttft_samples': sum(r.get('ttft_s') is not None for r in calls),
                       'ttft_p50_s': percentile([r['ttft_s'] for r in calls if r.get('ttft_s') is not None], .5)},
            'tokens': usage, 'cost': costs,
            'activity': {'llm_records': len(calls), 'llm_attempts': len(calls) if attempts_known else None,
                         'llm_logical_calls': len({r.get('logical_call_id', r['span_id']) for r in calls}),
                         'llm_retries': sum(r['attempt'] > 1 for r in calls) if attempts_known else None,
                         'llm_errors': sum(r['status'] == 'error' for r in calls),
                         'tool_calls': len(tools), 'tool_errors': sum(r['status'] == 'error' for r in tools),
                         'unfinished_spans': len(set(opened) - set(ended)), 'scope': 'instrumented_calls_only',
                         'max_request_input_tokens': max((r['usage']['input_tokens'] for r in calls if r['usage']['input_tokens'] is not None), default=None)},
            'resources': resource_max,
            'data_quality': {'usage_source': 'instrumented_calls',
                             'usage_coverage': 'complete' if calls and all(r['usage']['total_tokens'] is not None for r in calls) else 'partial' if any(r['usage']['total_tokens'] is not None for r in calls) else 'unreported',
                             'issues': list(issues) + (['recovered_torn_event'] if any(r['event'] == 'log.recovery' for r in rows) else [])},
            'artifacts': [r['artifact'] for r in rows if r['event'] == 'artifact'],
            'updated_at': rows[-1]['timestamp']}


class Span:
    def __init__(self, logger, kind, name, **metadata):
        self.logger, self.kind = logger, kind
        self.id = str(uuid.uuid4())
        self.start = logger._append('span.start', {'span_id': self.id, 'kind': kind, 'name': name, **metadata})
        self.payload = {}

    def result(self, *, usage=None, provider='canonical', cost_usd=None, ttft_s=None, **metrics):
        if set(metrics) - {'status', 'exit_code', 'output_bytes', 'metrics'}:
            raise ValueError('Use metrics={...} for additional call metrics')
        self.payload.update(metrics)
        if self.kind == 'llm':
            tokens = normalize_usage(usage, provider)
            reported = number(cost_usd)
            estimated = estimate_cost(tokens, self.start.get('model', self.start['name']), self.logger.prices)
            self.payload.update(usage=tokens, usage_source=provider, cost_reported_usd=reported,
                                cost_estimated_usd=estimated, cost_usd=reported if reported is not None else estimated,
                                cost_source='reported' if reported is not None else 'estimated' if estimated is not None else None,
                                ttft_s=number(ttft_s))
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.logger._append('span.end', {'span_id': self.id, **self.payload,
            'status': 'error' if exc_type else self.payload.get('status', 'ok'),
            'error_type': exc_type.__name__ if exc_type else None})
        return False


class RunLogger:
    def __init__(self, directory, *, task=None, model=None, agent=None, kind=None, prices=None, metadata=None, resume=False):
        self.store = EventStore(directory)
        self.prices = validate_prices(prices)
        with self.store.locked():
            rows, _ = self.store._read()
            if rows:
                if not resume or rows[0]['event'] != 'run.start':
                    raise ValueError('Log already exists; use RunLogger.attach(directory)')
                if any(r['event'] == 'run.finish' for r in rows):
                    raise ValueError('Run is already finalized')
                self.prices = rows[0].get('pricing')
            else:
                meta = {'kind': 'model', **(metadata or {})}
                if kind is not None:
                    meta['kind'] = kind
                for key, value in (('task', task), ('model', model), ('agent', agent)):
                    if value is not None or key not in meta:
                        meta[key] = value
                self.store._append('run.start', {'run_id': str(uuid.uuid4()), 'pricing': self.prices, 'metadata': meta})

    @classmethod
    def attach(cls, directory):
        if not (Path(directory) / 'events.jsonl').is_file():
            raise ValueError('No existing run to attach')
        return cls(directory, resume=True)

    def _append(self, event, payload):
        with self.store.locked():
            last = self.store._last()
            if last and last['event'] == 'run.finish':
                raise ValueError('Run is already finalized')
            return self.store._append(event, payload)

    def span(self, kind, name, **metadata):
        if kind not in ('phase', 'llm', 'tool'):
            raise ValueError('Span kind must be phase, llm or tool')
        if 'attempt' in metadata and (number(metadata['attempt'], integer=True) or 0) < 1:
            raise ValueError('Attempt starts at one')
        if {'span_id', 'kind', 'name'} & metadata.keys():
            raise ValueError('Reserved span identity')
        return Span(self, kind, name, **metadata)

    def resource_sample(self, **metrics):
        allowed = {'cpu_seconds', 'memory_bytes', 'workspace_bytes', 'network_tx_bytes', 'gpu_seconds', 'gpu_memory_bytes'}
        if set(metrics) - allowed:
            raise ValueError('Unsupported resource metric')
        self._append('resource.sample', {'metrics': {k: number(v) for k, v in metrics.items()}})

    def compute_cost(self, cost_usd, *, source, component):
        if cost_usd is None:
            raise ValueError('Compute cost is unknown; omit it instead of recording null')
        self._append('compute.cost', {'cost_usd': number(cost_usd), 'source': source, 'component': component})

    def artifact(self, path, *, kind='file'):
        path = Path(path)
        self._append('artifact', {'artifact': {'path': str(path), 'sha256': digest(path), 'bytes': path.stat().st_size, 'kind': kind}})

    def finish(self, *, score=None, scorable=False, reason=None, status='completed', constraints=None):
        if not isinstance(scorable, bool) or (scorable and (isinstance(score, bool) or score not in (0, 1))):
            raise ValueError('A scorable run requires a binary numeric score')
        if not scorable and score is not None:
            raise ValueError('An unscorable run has score=null, not zero')
        self._append('run.finish', {'status': status, 'result': {'score': score, 'scorable': scorable,
            'reason': reason, 'constraints': constraints}})
        return self.store.snapshot()

    def snapshot(self):
        return self.store.snapshot()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        with self.store.locked():
            rows, _ = self.store._read()
            finished = any(r['event'] == 'run.finish' for r in rows)
        if not finished:
            self.finish(status='interrupted' if exc_type else 'completed_unscored',
                        reason=exc_type.__name__ if exc_type else 'no_verdict_supplied')
        return False


def percentile(values, q):
    if not values:
        return None
    values = sorted(values)
    index = (len(values) - 1) * q
    lower = math.floor(index)
    return values[lower] + (values[math.ceil(index)] - values[lower]) * (index - lower)


def aggregate(summaries):
    valid = [r for r in summaries if r['result']['scorable']]
    success = [r for r in valid if r['result']['score'] == 1]
    costs = [r['cost']['llm_cost_usd'] for r in summaries]
    paid = money_sum(costs) if costs and all(c is not None for c in costs) else None
    success_costs = [r['cost']['llm_cost_usd'] for r in success]
    success_cost = money_sum(success_costs) if success_costs and all(c is not None for c in success_costs) else None
    wall = [r['timing']['end_to_end_s'] for r in summaries if r['timing'].get('is_final', bool(r['timing'].get('finished_at'))) and r['timing']['end_to_end_s'] is not None]
    inp = [r['tokens']['input_tokens'] for r in summaries if r['tokens']['input_tokens'] is not None]
    out = [r['tokens']['output_tokens'] for r in summaries if r['tokens']['output_tokens'] is not None]
    cache_rows = [r for r in summaries if r['tokens']['input_tokens'] is not None and r['tokens']['cache_read_tokens'] is not None]
    cache_input = sum(r['tokens']['input_tokens'] for r in cache_rows)
    agent_times = [r['timing'].get('phases_s', {}).get('agent_execution', r['timing'].get('phases_s', {}).get('agent')) for r in summaries]
    agent_times = [t for t in agent_times if t is not None]
    calls = [r['activity']['llm_logical_calls'] for r in summaries if r['activity']['llm_logical_calls'] is not None]
    tools = [r['activity']['tool_calls'] for r in summaries if r['activity']['tool_calls'] is not None]
    return {'runs': len(summaries), 'scorable_runs': len(valid), 'successes': len(success),
        'pass_rate': len(success) / len(valid) if valid else None,
        'scorable_rate': len(valid) / len(summaries) if summaries else None,
        'tasks': len({r['metadata'].get('task') for r in summaries}),
        'wall_time_samples': len(wall), 'wall_time_p50_s': percentile(wall, .5), 'wall_time_p95_s': percentile(wall, .95),
        'input_token_samples': len(inp), 'mean_input_tokens': statistics.mean(inp) if inp else None,
        'output_token_samples': len(out), 'mean_output_tokens': statistics.mean(out) if out else None,
        'cache_ratio_samples': len(cache_rows), 'cache_read_ratio': sum(r['tokens']['cache_read_tokens'] for r in cache_rows) / cache_input if cache_input else None,
        'agent_time_samples': len(agent_times), 'agent_time_p50_s': percentile(agent_times, .5),
        'agent_time_p95_s': percentile(agent_times, .95),
        'llm_call_samples': len(calls), 'mean_llm_calls': statistics.mean(calls) if calls else None,
        'tool_call_samples': len(tools), 'mean_tool_calls': statistics.mean(tools) if tools else None,
        'fully_costed_runs': sum(c is not None for c in costs),
        'cost_sources': sorted({s for r in summaries for s in r['cost'].get('sources', [])}),
        'price_versions': sorted({r['cost']['pricing']['version'] for r in summaries if r['cost'].get('pricing')}),
        'known_llm_cost_usd': money_sum(r['cost']['known_llm_cost_usd'] for r in summaries),
        'total_llm_cost_usd': paid, 'mean_llm_cost_per_run_usd': paid / len(summaries) if paid is not None else None,
        'mean_llm_cost_success_usd': success_cost / len(success) if success_cost is not None else None,
        'amortized_llm_cost_per_success_usd': paid / len(success) if paid is not None and success else None,
        'cost_scope': 'All selected attempts, including failures and infrastructure errors; no-success or incomplete prices produce null.'}


def export_report(paths, output, *, include_controls=False):
    records = {}
    for value in paths:
        root = Path(value)
        directories = [root] if (root / 'events.jsonl').is_file() else sorted(p.parent for p in root.rglob('events.jsonl'))
        for directory in directories:
            row = EventStore(directory).snapshot()
            old = records.get(row['run_id'])
            if old is None or row['updated_at'] > old['updated_at']:
                records[row['run_id']] = row
    all_rows = sorted(records.values(), key=lambda r: r['run_id'])
    if not all_rows:
        raise ValueError('No run logs found')
    selected = [r for r in all_rows if include_controls or r['metadata'].get('kind') != 'control']
    groups = {}
    for row in selected:
        key = encode({'model': row['metadata'].get('model'), 'agent': row['metadata'].get('agent')})
        groups.setdefault(key, []).append(row)
    report = {'schema_version': SCHEMA, 'all_runs': len(all_rows), 'excluded_controls': len(all_rows) - len(selected),
              'overall': aggregate(selected), 'by_model': [{'identity': json.loads(k), **aggregate(v)} for k, v in groups.items()],
              'note': 'Check task coverage and pricing basis before comparing models. Tokens/costs are measured only for instrumented or reported calls.'}
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    atomic_json(output / 'report.json', report)
    columns = ('run_id', 'task', 'model', 'agent', 'kind', 'status', 'scorable', 'score', 'end_to_end_s',
               'agent_s', 'verifier_s', *TOKEN_FIELDS, 'llm_cost_usd', 'known_llm_cost_usd', 'cost_coverage',
               'usage_coverage', 'llm_calls', 'tool_calls')
    buffer = io.StringIO(newline='')
    writer = csv.DictWriter(buffer, fieldnames=columns)
    writer.writeheader()
    for r in selected:
        phases = r['timing'].get('phases_s', {})
        flat = {'run_id': r['run_id'], **{k: r['metadata'].get(k) for k in ('task', 'model', 'agent', 'kind')},
            'status': r['status'], 'scorable': r['result']['scorable'], 'score': r['result']['score'],
            'end_to_end_s': r['timing']['end_to_end_s'], 'agent_s': phases.get('agent_execution', phases.get('agent')),
            'verifier_s': phases.get('verifier'), **r['tokens'], 'llm_cost_usd': r['cost']['llm_cost_usd'],
            'known_llm_cost_usd': r['cost']['known_llm_cost_usd'], 'cost_coverage': r['cost']['coverage'],
            'usage_coverage': r['data_quality']['usage_coverage'], 'llm_calls': r['activity']['llm_logical_calls'],
            'tool_calls': r['activity']['tool_calls']}
        writer.writerow({k: "'" + v if isinstance(v, str) and v.startswith(('=', '+', '-', '@', '\t', '\r')) else v
                         for k, v in flat.items()})
    temporary = output / ('.runs-' + uuid.uuid4().hex + '.csv')
    temporary.write_text(buffer.getvalue(), encoding='utf-8')
    os.replace(temporary, output / 'runs.csv')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='Record benchmark metrics with RunLogger; summarize events or export JSON/CSV reports.')
    commands = parser.add_subparsers(dest='command', required=True)
    report = commands.add_parser('report', help='Write report.json and runs.csv')
    report.add_argument('paths', nargs='+', type=Path)
    report.add_argument('--out', required=True, type=Path)
    report.add_argument('--include-controls', action='store_true')
    summary = commands.add_parser('summary', help='Rebuild summary from the durable log, including after an interruption')
    summary.add_argument('directory', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'report':
            print(json.dumps(export_report(args.paths, args.out, include_controls=args.include_controls), indent=2))
        else:
            print(json.dumps(EventStore(args.directory).snapshot(), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, f'{type(error).__name__}: {error}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

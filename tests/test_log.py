from __future__ import annotations

import csv
from decimal import Decimal
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout

from frontierwork import log


class LogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fw-log-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_clean_redacts_secrets_and_preserves_metrics(self):
        payload = {
            'api_key': 'secret-1',
            'OPENAI_API_KEY': 'secret-2',
            'authorization': 'Bearer xyz',
            'nested': [{'refresh_token': 'secret-3', 'input_tokens': 42, 'path': Path('/a/b'), 'cost': Decimal('1.25')}],
        }
        cleaned = log.clean(payload)
        self.assertEqual(cleaned['api_key'], '[REDACTED]')
        self.assertEqual(cleaned['OPENAI_API_KEY'], '[REDACTED]')
        self.assertEqual(cleaned['authorization'], '[REDACTED]')
        self.assertEqual(cleaned['nested'][0]['refresh_token'], '[REDACTED]')
        self.assertEqual(cleaned['nested'][0]['input_tokens'], 42)
        self.assertEqual(cleaned['nested'][0]['path'], '/a/b')
        self.assertEqual(cleaned['nested'][0]['cost'], 1.25)

    def test_normalize_usage_providers_and_invariants(self):
        openai = log.normalize_usage({
            'input_tokens': 1000,
            'output_tokens': 250,
            'input_tokens_details': {'cached_tokens': 400},
            'output_tokens_details': {'reasoning_tokens': 100},
        }, provider='openai')
        self.assertEqual(openai['input_tokens'], 1000)
        self.assertEqual(openai['cache_read_tokens'], 400)
        self.assertEqual(openai['cache_write_tokens'], 0)
        self.assertEqual(openai['output_tokens'], 250)
        self.assertEqual(openai['reasoning_tokens'], 100)
        self.assertEqual(openai['total_tokens'], 1250)

        anthropic = log.normalize_usage({
            'input_tokens': 200,
            'cache_read_input_tokens': 500,
            'cache_creation_input_tokens': 300,
            'output_tokens': 150,
            'cache_creation': {'ephemeral_5m_input_tokens': 100, 'ephemeral_1h_input_tokens': 200},
        }, provider='anthropic')
        self.assertEqual(anthropic['input_tokens'], 1000)
        self.assertEqual(anthropic['cache_read_tokens'], 500)
        self.assertEqual(anthropic['cache_write_tokens'], 300)
        self.assertEqual(anthropic['cache_write_5m_tokens'], 100)
        self.assertEqual(anthropic['cache_write_1h_tokens'], 200)
        self.assertEqual(anthropic['total_tokens'], 1150)

        gemini = log.normalize_usage({
            'prompt_token_count': 800,
            'cached_content_token_count': 300,
            'candidates_token_count': 120,
            'thoughts_token_count': 80,
        }, provider='gemini')
        self.assertEqual(gemini['input_tokens'], 800)
        self.assertEqual(gemini['cache_read_tokens'], 300)
        self.assertEqual(gemini['cache_write_tokens'], 0)
        self.assertEqual(gemini['output_tokens'], 200)
        self.assertEqual(gemini['reasoning_tokens'], 80)
        self.assertEqual(gemini['total_tokens'], 1000)

        gemini_camel = log.normalize_usage({
            'promptTokenCount': 500,
            'candidatesTokenCount': 50,
        }, provider='gemini')
        self.assertEqual(gemini_camel['input_tokens'], 500)
        self.assertEqual(gemini_camel['cache_read_tokens'], 0)
        self.assertEqual(gemini_camel['output_tokens'], 50)
        self.assertEqual(gemini_camel['total_tokens'], 550)

        with self.assertRaises(ValueError):
            log.normalize_usage({'input_tokens': 100, 'cache_read_tokens': 120})
        with self.assertRaises(ValueError):
            log.normalize_usage({'output_tokens': 50, 'reasoning_tokens': 60})
        with self.assertRaises(ValueError):
            log.normalize_usage({'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 20})
        with self.assertRaises(ValueError):
            log.normalize_usage({}, provider='unknown')

    def test_pricing_validation_and_cost_estimation(self):
        prices = log.validate_prices({
            'currency': 'USD',
            'version': '2026-12-01',
            'models': {
                'm1': {
                    'input_per_million': '2.0',
                    'cache_read_per_million': '0.5',
                    'cache_write_per_million': '2.5',
                    'cache_write_5m_per_million': '2.5',
                    'cache_write_1h_per_million': '4.0',
                    'output_per_million': '10.0',
                },
                'flat': {
                    'input_per_million': '1.0',
                    'cache_read_per_million': '1.0',
                    'cache_write_per_million': '1.0',
                    'output_per_million': '2.0',
                },
            },
        })
        usage = log.normalize_usage({
            'input_tokens': 1_000_000,
            'cache_read_tokens': 400_000,
            'cache_write_tokens': 200_000,
            'cache_write_1h_tokens': 100_000,
            'output_tokens': 100_000,
        })
        expected = 0.4 * 2.0 + 0.4 * 0.5 + 0.1 * 2.5 + 0.1 * 4.0 + 0.1 * 10.0
        self.assertAlmostEqual(log.estimate_cost(usage, 'm1', prices), expected, places=9)

        no_cache = log.normalize_usage({'input_tokens': 1_000_000, 'output_tokens': 500_000})
        self.assertIsNone(log.estimate_cost(no_cache, 'm1', prices))
        self.assertAlmostEqual(log.estimate_cost(no_cache, 'flat', prices), 2.0, places=9)
        self.assertIsNone(log.estimate_cost(no_cache, 'missing', prices))

        with self.assertRaises(ValueError):
            log.validate_prices({'currency': 'EUR', 'version': '1', 'models': {}})
        with self.assertRaises(ValueError):
            log.validate_prices({'currency': 'USD', 'version': '1', 'models': {'m': {'bogus': 1}}})

    def test_run_logger_lifecycle_attach_and_controls(self):
        prices = {
            'currency': 'USD',
            'version': 'v1',
            'models': {'gpt': {'input_per_million': 1, 'cache_read_per_million': 1,
                               'cache_write_per_million': 1, 'output_per_million': 2}},
        }
        run_dir = self.tmp / 'jobs' / 'batch-a' / 'run-1'
        artifact = self.tmp / 'out.txt'
        artifact.write_text('hello\n', encoding='utf-8')

        logger = log.RunLogger(run_dir, task='slime-cua-rl', model='gpt', agent='codex', prices=prices)
        with logger.span('phase', 'agent_execution'):
            with logger.span('llm', 'gpt', attempt=1) as call:
                call.result(usage={'input_tokens': 1000, 'output_tokens': 500}, provider='openai', ttft_s=0.2)
            with logger.span('tool', 'bash') as tool:
                tool.result(exit_code=0, output_bytes=12)
        logger.resource_sample(cpu_seconds=1.5, memory_bytes=1024)
        logger.compute_cost(0.05, source='docker', component='container')
        logger.artifact(artifact, kind='report')

        attached = log.RunLogger.attach(run_dir)
        summary = attached.finish(score=1, scorable=True)
        self.assertEqual(summary['status'], 'completed')
        self.assertEqual(summary['result']['score'], 1)
        self.assertTrue(summary['result']['scorable'])
        self.assertEqual(summary['tokens']['total_tokens'], 1500)
        self.assertEqual(summary['activity']['llm_logical_calls'], 1)
        self.assertEqual(summary['activity']['tool_calls'], 1)
        self.assertEqual(summary['resources']['cpu_seconds'], 1.5)
        self.assertEqual(len(summary['artifacts']), 1)
        self.assertAlmostEqual(summary['cost']['compute_cost_usd'], 0.05, places=9)
        self.assertAlmostEqual(summary['cost']['llm_cost_usd'], 0.002, places=9)
        self.assertAlmostEqual(summary['cost']['total_cost_usd'], 0.052, places=9)

        with self.assertRaises(ValueError):
            attached.finish(score=1, scorable=True)
        with self.assertRaises(ValueError):
            log.RunLogger.attach(run_dir)

        ctrl_meta_dir = self.tmp / 'jobs' / 'batch-a' / 'ctrl-meta'
        with log.RunLogger(ctrl_meta_dir, task='slime-cua-rl', metadata={'kind': 'control'}) as ctrl:
            s_ctrl = ctrl.finish(score=0, scorable=True)
        self.assertEqual(s_ctrl['metadata']['kind'], 'control')

        ctrl_kw_dir = self.tmp / 'jobs' / 'batch-b' / 'ctrl-kw'
        with log.RunLogger(ctrl_kw_dir, task='=SUM(1,2)', kind='control', model='gpt', agent='codex') as ctrl2:
            s_ctrl2 = ctrl2.finish(score=1, scorable=True)
        self.assertEqual(s_ctrl2['metadata']['kind'], 'control')

        out_dir = self.tmp / 'report'
        rep = log.export_report([self.tmp / 'jobs'], out_dir)
        self.assertEqual(rep['all_runs'], 3)
        self.assertEqual(rep['excluded_controls'], 2)
        self.assertEqual(rep['overall']['runs'], 1)
        self.assertEqual(rep['overall']['pass_rate'], 1.0)

        rep_all = log.export_report([self.tmp / 'jobs'], out_dir, include_controls=True)
        self.assertEqual(rep_all['overall']['runs'], 3)
        with (out_dir / 'runs.csv').open(newline='', encoding='utf-8') as handle:
            rows = list(csv.DictReader(handle))
        tasks = {row['task'] for row in rows}
        self.assertIn("'=SUM(1,2)", tasks)

    def test_torn_event_recovery_and_interruption(self):
        run_dir = self.tmp / 'torn'
        logger = log.RunLogger(run_dir, task='t1', model='m1', agent='agy')
        events_file = run_dir / 'events.jsonl'
        with events_file.open('ab') as handle:
            handle.write(b'{"event": "partial')
        snap = log.EventStore(run_dir).snapshot()
        self.assertIn('ignored_torn_final_event', snap['data_quality']['issues'])

        resumed = log.RunLogger.attach(run_dir)
        final = resumed.finish(score=0, scorable=True)
        self.assertIn('recovered_torn_event', final['data_quality']['issues'])
        self.assertEqual(len(list(run_dir.glob('torn-event-*.bin'))), 1)

        bad_tail = self.tmp / 'bad-tail'
        log.RunLogger(bad_tail, task='t2')
        with (bad_tail / 'events.jsonl').open('ab') as handle:
            handle.write(b'123')
        resumed2 = log.RunLogger.attach(bad_tail)
        final2 = resumed2.finish(score=None, scorable=False, status='infra_error', reason='oom')
        self.assertIn('recovered_torn_event', final2['data_quality']['issues'])

        interrupted_dir = self.tmp / 'interrupted'
        with self.assertRaises(RuntimeError):
            with log.RunLogger(interrupted_dir, task='t3'):
                raise RuntimeError('boom')
        interrupted = log.EventStore(interrupted_dir).snapshot()
        self.assertEqual(interrupted['status'], 'interrupted')
        self.assertFalse(interrupted['result']['scorable'])
        self.assertIsNone(interrupted['result']['score'])

    def test_cli_summary_and_report(self):
        run_dir = self.tmp / 'cli-run'
        with log.RunLogger(run_dir, task='t-cli', model='m1', agent='agy') as logger:
            logger.finish(score=1, scorable=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = log.main(['summary', str(run_dir)])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())['metadata']['task'], 't-cli')

        out_dir = self.tmp / 'cli-out'
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = log.main(['report', str(run_dir), '--out', str(out_dir)])
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(buf2.getvalue())['overall']['pass_rate'], 1.0)
        self.assertTrue((out_dir / 'report.json').is_file())
        self.assertTrue((out_dir / 'runs.csv').is_file())


if __name__ == '__main__':
    unittest.main()

import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

spec=importlib.util.spec_from_file_location('budget',Path(__file__).resolve().parents[1]/'deployment/run_4h.py')
budget=importlib.util.module_from_spec(spec);spec.loader.exec_module(budget)

class BudgetTests(unittest.TestCase):
    def test_one_attempt_and_nonoverridable_phase_limits(self):
        root=Path(__file__).resolve().parents[1]
        cfg=budget.config_for(root/'tasks/ingolstadt-gtfs-peak',Path('/tmp/jobs'),'probe','oracle',None,Path('/tmp/overlay.json'))
        self.assertEqual(cfg['n_attempts'],1)
        self.assertEqual(cfg['n_concurrent_trials'],1)
        self.assertEqual(cfg['retry']['max_retries'],0)
        self.assertEqual(cfg['agents'][0]['max_timeout_sec'],9000)
        self.assertEqual(cfg['verifier']['max_timeout_sec'],4200)
        self.assertLess(9000+4200+600+300+budget.CLEANUP,budget.TOTAL)
    def test_completed_process(self):
        with tempfile.TemporaryFile() as log:
            r=budget.supervise([sys.executable,'-c','pass'],log,time.monotonic()+5,cleanup_reserve=1)
        self.assertEqual(r['state'],'completed');self.assertEqual(r['returncode'],0)
    def test_whole_budget_kills_process_group_with_descendant(self):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as log:
            pidfile=Path(folder)/'pid'
            child='import time; time.sleep(60)'
            code=f'import subprocess,sys,time; p=subprocess.Popen([sys.executable,"-c",{child!r}]); open({str(pidfile)!r},"w").write(str(p.pid)); time.sleep(60)'
            start=time.monotonic()
            r=budget.supervise([sys.executable,'-c',code],log,start+2,cleanup_reserve=1)
            self.assertEqual(r['state'],'total_budget_exhausted')
            self.assertLess(time.monotonic()-start,2)
            pid=int(pidfile.read_text())
            for _ in range(20):
                p=Path('/proc')/str(pid)/'status'
                if not p.exists() or any(line.startswith('State:') and 'Z' in line for line in p.read_text().splitlines()):break
                time.sleep(.01)
            else:
                os.kill(pid,signal.SIGKILL)
                self.fail('descendant survived the total trial deadline')

class ScoringAndCleanupTests(unittest.TestCase):
    def report(self,valid,exception=None):
        return {'state':'completed','returncode':0,'elapsed_sec':100,
                'phases':[{'reward_valid':valid,'exception':exception}]}
    def test_agent_budget_exhaustion_can_still_be_graded(self):
        self.assertTrue(budget.is_scorable(self.report(True,'AgentTimeoutError'),1))
    def test_verifier_and_api_errors_have_no_score(self):
        for error in ('VerifierTimeoutError','RewardFileNotFoundError','ApiRateLimitError'):
            self.assertFalse(budget.is_scorable(self.report(False,error),1))
    def test_whole_trial_deadline_wins_over_existing_reward(self):
        r=self.report(True);r['state']='total_budget_exhausted'
        self.assertFalse(budget.is_scorable(r,1))
        r['state']='completed';r['elapsed_sec']=14400.1
        self.assertFalse(budget.is_scorable(r,1))
    def test_partial_harbor_result_is_not_scored(self):
        with tempfile.TemporaryDirectory() as folder:
            trial=Path(folder)/'trial';trial.mkdir();(trial/'result.json').write_text('{')
            rows=budget.phase_durations(Path(folder))
            self.assertFalse(rows[0]['reward_valid'])
            self.assertIn('result_read_error',rows[0])
    def test_cleanup_includes_only_this_trials_compose_sidecars(self):
        from unittest.mock import patch
        calls=[];label_queries=0
        def docker(args,**kwargs):
            nonlocal label_queries
            calls.append(args)
            if args[1:3]==['ps','-aq']:
                if 'label=frontierwork.trial-budget=abc' in args:
                    label_queries+=1;out='main\n' if label_queries==1 else ''
                else:
                    self.assertIn('label=com.docker.compose.project=own-trial',args);out='main\nsidecar\n'
            elif args[1]=='inspect':out=json.dumps([{'Config':{'Labels':{'com.docker.compose.project':'own-trial'}}}])
            elif args[1:3]==['network','ls']:out='own-net\n'
            else:out=''
            return subprocess.CompletedProcess(args,0,stdout=out)
        with patch.object(budget.subprocess,'run',side_effect=docker):
            r=budget.docker_cleanup('abc',time.monotonic()+10)
        self.assertEqual(r['removed_containers'],['main','sidecar'])
        self.assertIn(['docker','rm','-f','main','sidecar'],calls)
        self.assertIn(['docker','network','rm','own-net'],calls)

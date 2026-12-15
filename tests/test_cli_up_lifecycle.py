"""Run the real npm launcher with fake transport and fake child processes only."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]

BOOTSTRAP = r'''
const fs = require("node:fs");
const {EventEmitter} = require("node:events");
const {syncBuiltinESMExports} = require("node:module");
const spec = JSON.parse(process.env.STARLIGHT_UP_FIXTURE);
const calls = {fetches: [], spawned: [], killed: []};
const timers = [];
let next = 0;
global.fetch = async (url) => {
  calls.fetches.push(url);
  if (url.includes(":8760")) await new Promise(done => setTimeout(done, 30));
  const ok = !!spec.reuse || url.includes(":8760");
  return {ok, status: ok ? 200 : 503};
};
require("node:child_process").spawn = (command, args, options) => {
  const id = next++, child = new EventEmitter(), job = (spec.jobs || [])[id] || {code: 0};
  calls.spawned.push({command, args, cwd: options.cwd});
  child.pid = 9000 + id; child.exitCode = null; child.signalCode = null;
  child.kill = (signal) => {
    calls.killed.push({id, signal});
    if (child.exitCode === null && child.signalCode === null) {
      child.signalCode = signal;
      setImmediate(() => child.emit("exit", null, signal));
    }
    return true;
  };
  if (!job.waitForSignal) timers.push(setTimeout(() => {
    if (job.error) child.emit("error", new Error("fixture spawn failure"));
    else {child.exitCode = job.code; child.emit("exit", job.code, null);}
  }, job.delay || 1));
  return child;
};
syncBuiltinESMExports();
if (spec.signal) timers.push(setTimeout(() => process.emit(spec.signal), 70));
process.on("exit", () => fs.writeFileSync(process.env.STARLIGHT_UP_RECEIPT, JSON.stringify(calls)));
'''


def launch(tmp_path, spec, *args):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is not installed')
    root = tmp_path / 'checkout'
    (root / 'cli').mkdir(parents=True)
    (root / 'packages/hud/dist').mkdir(parents=True)
    (root / 'main.py').write_text('# fixture marker only\n')
    (root / 'cli/switchboard.py').write_text('# fixture marker only\n')
    (root / 'packages/hud/dist/index.html').write_text('<!doctype html>fixture')
    bootstrap = tmp_path / 'bootstrap.cjs'; bootstrap.write_text(BOOTSTRAP)
    receipt = tmp_path / 'receipt.json'
    env = {'PATH': os.environ['PATH'], 'HOME': str(tmp_path), 'XDG_CONFIG_HOME': str(tmp_path / 'config'),
           'STARLIGHT_ROOT': str(root), 'STARLIGHT_PYTHON': 'fixture-python',
           'STARLIGHT_UP_FIXTURE': json.dumps(spec), 'STARLIGHT_UP_RECEIPT': str(receipt)}
    result = subprocess.run([node, '--require', str(bootstrap), str(ROOT / 'packages/cli/bin/starlight.mjs'), *args],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=5)
    return result, json.loads(receipt.read_text())


@pytest.mark.parametrize('code', [0, 23])
def test_up_remembers_early_child_exit_before_later_probe_finishes(tmp_path, code):
    result, calls = launch(tmp_path, {'jobs': [{'code': code}, {'code': 0}]}, 'up')
    assert result.returncode == code, result.stdout + result.stderr
    assert len(calls['spawned']) == 2
    assert calls['spawned'][0]['args'] == ['main.py', 'engine']
    assert not calls['killed']


@pytest.mark.parametrize('failed_child', [0, 1])
def test_up_reports_spawn_error_once_without_replaying_children(tmp_path, failed_child):
    jobs = [{'code': 0}, {'code': 0}]; jobs[failed_child] = {'error': True}
    result, calls = launch(tmp_path, {'jobs': jobs}, 'up')
    assert result.returncode == 127, result.stdout + result.stderr
    assert result.stderr.count('fixture spawn failure') == 1
    assert len(calls['spawned']) == 2


def test_up_returns_normal_owned_child_exit_status(tmp_path):
    result, calls = launch(tmp_path, {'jobs': [{'code': 0, 'delay': 65}, {'code': 9, 'delay': 20}]}, 'up')
    assert result.returncode == 9, result.stdout + result.stderr
    assert 'HUD exited with status 9' in result.stderr
    assert len(calls['spawned']) == 2


def test_up_reuses_existing_services_without_spawning_or_stopping_them(tmp_path):
    result, calls = launch(tmp_path, {'reuse': True}, 'up')
    assert result.returncode == 0, result.stderr
    assert calls['spawned'] == [] and calls['killed'] == []
    assert len(calls['fetches']) == 3


@pytest.mark.parametrize('signal', ['SIGINT', 'SIGTERM'])
def test_up_shutdown_signals_only_owned_children_once(tmp_path, signal):
    result, calls = launch(tmp_path, {'jobs': [{'waitForSignal': True}, {'waitForSignal': True}], 'signal': signal}, 'up')
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls['killed'] == [{'id': 0, 'signal': 'SIGTERM'}, {'id': 1, 'signal': 'SIGTERM'}]
    assert len(calls['spawned']) == 2


@pytest.mark.parametrize('args,code', [(('up', '--help'), 0), (('up', '--invalid'), 2)])
def test_up_help_and_invalid_arguments_have_no_probes_or_children(tmp_path, args, code):
    result, calls = launch(tmp_path, {}, *args)
    assert result.returncode == code, result.stderr
    assert calls == {'fetches': [], 'spawned': [], 'killed': []}

'use strict';

const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const YAML = require('yaml');

const action = YAML.parse(fs.readFileSync('behat-test/action.yml', 'utf8'));
const steps = action.runs.steps;
const parallelValidation = steps.find(step => step.id === 'behat-parallel');

test('validates Behat parallel workers before starting services', () => {
  assert.ok(parallelValidation);
  assert.ok(steps.indexOf(parallelValidation) < steps.findIndex(step => step.name === 'Start Selenium service'));
  assert.equal(parallelValidation.env.BEHAT_PARALLEL, '${{ inputs.behat_parallel }}');

  const outputFile = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'behat-parallel-')), 'output');
  try {
    execFileSync('bash', ['-e', '-c', parallelValidation.run], {
      env: {...process.env, BEHAT_PARALLEL: '3', GITHUB_OUTPUT: outputFile},
    });
    assert.equal(fs.readFileSync(outputFile, 'utf8'), 'workers=3\n');
    assert.throws(() => execFileSync('bash', ['-e', '-c', parallelValidation.run], {
      env: {...process.env, BEHAT_PARALLEL: '0', GITHUB_OUTPUT: outputFile},
      stdio: 'pipe',
    }));
  } finally {
    fs.rmSync(path.dirname(outputFile), {recursive: true, force: true});
  }
});

test('uses the validated worker count for Selenium sessions and Moodle initialization', () => {
  const selenium = steps.find(step => step.name === 'Start Selenium service');
  const initialize = steps.find(step => step.name === 'Initialize Behat');

  assert.equal(selenium.env.SE_NODE_MAX_SESSIONS, '${{ steps.behat-parallel.outputs.workers }}');
  assert.match(selenium.run, /SE_NODE_MAX_SESSIONS=\$SE_NODE_MAX_SESSIONS/);
  assert.match(selenium.run, /SE_NODE_OVERRIDE_MAX_SESSIONS=true/);
  assert.equal(initialize.env.BEHAT_PARALLEL, '${{ steps.behat-parallel.outputs.workers }}');
  assert.match(initialize.run, /--parallel=\$BEHAT_PARALLEL/);
});

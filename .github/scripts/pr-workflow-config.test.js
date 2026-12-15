'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { parsePrWorkflow, resolvePrConfig } = require('./pr-workflow-config');
const { legacyRows } = require('./resolve-matrix');

test('Behat worker and retry defaults match for workflows, actions and on-demand runs', () => {
  const fs = require('node:fs');
  const YAML = require('yaml');
  const read = path => YAML.parse(fs.readFileSync(path, 'utf8'));
  const inputs = [read('.github/workflows/ci.yml').on.workflow_call.inputs,
    read('action.yml').inputs, read('behat-test/action.yml').inputs];
  for (const [name, value] of Object.entries({behat_workers: '2', behat_retries: '1'})) {
    assert.equal(resolvePrConfig({})[name], value);
    for (const source of inputs) assert.equal(source[name].default, value);
  }
});

test('on-demand Behat respects serial and parallel overrides and rejects invalid counts', () => {
  for (const count of ['1', '4']) {
    const pr = parsePrWorkflow(caller(`    with:\n      behat_workers: '${count}'\n`));
    assert.equal(resolvePrConfig(pr).behat_workers, count);
  }
  for (const count of ['0', '-1', '1.5', 'many', '1000']) {
    assert.throws(() => resolvePrConfig({ behat_workers: count }), /behat_workers/);
  }
});

test('on-demand Behat preserves retry overrides and rejects invalid values', () => {
  for (const count of ['0', '1']) {
    const pr = parsePrWorkflow(caller(`    with:\n      behat_retries: ${count}\n`));
    assert.equal(resolvePrConfig(pr).behat_retries, count);
  }
  for (const count of ['', '-1', '2', '1.5', 'many']) {
    assert.throws(() => resolvePrConfig({ behat_retries: count }), /behat_retries/);
  }
});

test('repository product variable is respected and explicit PR input overrides it', () => {
  assert.equal(resolvePrConfig({}, {products: '["moodle"]'}).products, '["moodle"]');
  assert.equal(resolvePrConfig({products: '["workplace"]'}, {products: '["moodle"]'}).products, '["workplace"]');
  assert.equal(resolvePrConfig({}).products, '');
});

test('normal CI and comment CI wire the repository product variable', () => {
  const fs = require('node:fs');
  const YAML = require('yaml');
  const workflow = YAML.parse(fs.readFileSync('.github/workflows/ci.yml', 'utf8'));
  const step = workflow.jobs.setup.steps.find(step => step.id === 'matrix');
  assert.equal(step.env.PRODUCTS, "${{ inputs.products || vars.MOODLE_PRODUCTS || '' }}");
  assert.equal(step.env.VAR_PRODUCTS, "${{ vars.MOODLE_PRODUCTS || '' }}");
  assert.match(step.with.script, /products: process\.env\.VAR_PRODUCTS/);
});

test('normal CI and comment CI wire the dependency matrix variable', () => {
  const fs = require('node:fs');
  const YAML = require('yaml');
  const workflow = YAML.parse(fs.readFileSync('.github/workflows/ci.yml', 'utf8'));
  const step = workflow.jobs.setup.steps.find(step => step.id === 'matrix');
  assert.equal(step.env.DEPENDENCY_MATRIX, "${{ vars.MOODLE_PLUGIN_DEPENDENCY_MATRIX || '' }}");
  assert.match(step.with.script, /parseDependencyMatrix\(process\.env\.DEPENDENCY_MATRIX\)/);
  assert.match(step.with.script, /branch: process\.env\.BASE_BRANCH, dbTypes, suites, dependencies, dependencyMatrix/);
});

const caller = withBlock => `name: Moodle CI
on: [pull_request, issue_comment]
jobs:
  unrelated:
    runs-on: ubuntu-latest
    steps:
      - run: echo hi
  ci:
    uses: praxisdigital/moodle-test-action/.github/workflows/ci.yml@master
    secrets: inherit
${withBlock}`;

test('reads folded JSON dependencies and literal matrix overrides from the PR workflow', () => {
  const values = parsePrWorkflow(caller(`    with:
      dependencies: >-
        [
          "praxisdigital/local_praxislib@MOODLE_44_STABLE",
          "praxisdigital/local_pxllogger@MOODLE_50_STABLE"
        ]
      db_types: '["mysqli", "pgsql"]'
      automatic: 'true'
      products: '["moodle", "workplace"]'
      target_releases: '["5.0", "5.2", "5.3"]'
      run_behat: 'true'
`));
  assert.deepEqual(JSON.parse(values.dependencies), [
    'praxisdigital/local_praxislib@MOODLE_44_STABLE',
    'praxisdigital/local_pxllogger@MOODLE_50_STABLE',
  ]);
  assert.equal(values.db_types, '["mysqli", "pgsql"]');
  assert.equal(values.products, '["moodle", "workplace"]');
  assert.equal(values.target_releases, '["5.0", "5.2", "5.3"]');
});

test('normal CI and comment CI pass target releases to the automatic resolver', () => {
  const fs = require('node:fs');
  const YAML = require('yaml');
  const workflow = YAML.parse(fs.readFileSync('.github/workflows/ci.yml', 'utf8'));
  const step = workflow.jobs.setup.steps.find(step => step.id === 'matrix');
  assert.equal(step.env.TARGET_RELEASES, '${{ inputs.target_releases }}');
  assert.match(step.with.script, /prConfig\?\.target_releases \?\? process\.env\.TARGET_RELEASES/);
  assert.equal(resolvePrConfig({ target_releases: '["5.0","5.2"]' }).target_releases, '["5.0","5.2"]');
  assert.equal(resolvePrConfig({}).target_releases, '');
});

test('supports whitespace-separated dependencies and absent with block', () => {
  assert.equal(parsePrWorkflow(caller('    with:\n      dependencies: org/one@main org/two@main\n')).dependencies,
    'org/one@main org/two@main');
  assert.deepEqual(parsePrWorkflow(caller('')), {});
});

test('rejects ambiguous, dynamic or malformed PR workflow configuration', () => {
  assert.throws(() => parsePrWorkflow('jobs: {}'), /exactly one/);
  assert.throws(() => parsePrWorkflow(caller('    with:\n      dependencies: ${{ vars.PLUGIN_DEPENDENCIES }}\n')), /cannot evaluate/);
  assert.throws(() => parsePrWorkflow(caller('    with:\n      dependencies:\n        - org/one@main\n')), /literal/);
  assert.throws(() => parsePrWorkflow(caller('    with:\n      dependencies: a\n      dependencies: b\n')), /keys must be unique/i);
});

test('comment uses PR inputs ahead of org variables and ignores default-branch caller inputs', () => {
  const pr = parsePrWorkflow(caller(`    with:
      dependencies: '["org/first@MOODLE_500_STABLE", "org/second@master"]'
      db_types: '["pgsql"]'
      products: '["workplace"]'
      target_releases: '["5.0", "5.2", "5.3"]'
      php_versions: '["8.3", "8.4"]'
      additional_behat_arguments: '--dry-run'
`));
  const config = resolvePrConfig(pr, {
    dependencies: 'org/default@master', db_types: '["mysqli"]', php_versions: '["7.4"]', products: '["moodle"]',
    additional_behat_arguments: '--verbose',
  }, 'org');
  assert.equal(config.dependencies, 'org/first@MOODLE_500_STABLE org/second@master');
  assert.deepEqual(config.db_types, ['pgsql']);
  assert.deepEqual(config.php_versions, ['8.3', '8.4']);
  assert.equal(config.products, '["workplace"]');
  assert.equal(config.target_releases, '["5.0", "5.2", "5.3"]');
  assert.equal(config.additional_behat_arguments, '--dry-run');
  assert.equal(config.run_behat, 'true');
});

test('missing PR inputs use variable or reusable-workflow defaults, never old caller with', () => {
  const config = resolvePrConfig({}, { dependencies: 'org/variable@main', db_types: '["pgsql"]',
    php_versions: '["7.4"]', products: '["workplace"]' }, 'org');
  assert.equal(config.automatic, 'true');
  assert.deepEqual(config.php_versions, []);
  assert.equal(config.dependencies, 'org/variable@main');
  assert.deepEqual(config.db_types, ['pgsql']);
  assert.equal(config.products, '["workplace"]');
  assert.equal(resolvePrConfig({}, {}, 'org').products, '');
  assert.equal(resolvePrConfig({}, {}, 'org').dependencies, '');
});

test('legacy PR matrix and disabled Behat stay explicit', () => {
  const config = resolvePrConfig({ automatic: 'false', run_behat: 'false', moodle_versions: '["MOODLE_405_STABLE"]',
    php_versions: '["8.2"]' }, {}, 'org');
  assert.deepEqual(config.moodle_versions, ['MOODLE_405_STABLE']);
  assert.deepEqual(config.php_versions, ['8.2']);
  assert.equal(config.run_behat, 'false');
  assert.throws(() => resolvePrConfig({ org: 'other' }, {}, 'org'), /with.org differs/);
});

test('PR dependencies and database choice reach the Behat matrix row', () => {
  const pr = parsePrWorkflow(caller(`    with:
      automatic: 'false'
      dependencies: '["org/one@MOODLE_44_STABLE", "org/two@master"]'
      db_types: '["pgsql"]'
      moodle_versions: '["MOODLE_404_STABLE"]'
      moodle_repositories: '["moodle/moodle"]'
      php_versions: '["8.3"]'
`));
  const config = resolvePrConfig(pr, { dependencies: 'org/default@main' }, 'org');
  const result = legacyRows({
    phpVersions: config.php_versions, moodleVersions: config.moodle_versions,
    repositories: config.moodle_repositories, os: config.os, dbTypes: config.db_types,
    experimental: config.experimental, excludes: config.exclude_matrix,
    suites: ['behat'], dependencies: config.dependencies,
  });
  assert.equal(result.rows.length, 1);
  assert.equal(result.rows[0].dbtype, 'pgsql');
  assert.equal(result.rows[0].dependencies, 'org/one@MOODLE_44_STABLE org/two@master');
});

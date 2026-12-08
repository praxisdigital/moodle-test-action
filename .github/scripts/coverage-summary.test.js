'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const {execFileSync} = require('node:child_process');
const YAML = require('yaml');
const reports = require('../../coverage-summary/reports');
const {targetName, expectedTargets} = require('../../coverage-summary/targets');
const action = YAML.parse(fs.readFileSync('coverage-summary/action.yml', 'utf8'));
const metadata = JSON.stringify({pluginPath: 'local/mxsdk'});
const report = lines => JSON.stringify({version: 1, files: {'/runner/moodle/public/local/mxsdk/classes/example.php': lines}});
const scratch = () => fs.mkdtempSync(path.join(os.tmpdir(), 'coverage-test-'));
const targetA = 'coverage-target-a';
const targetB = 'coverage-target-b';

function manifest(dir, targets) {
  fs.mkdirSync(path.join(dir, 'coverage-expected-targets'), {recursive: true});
  fs.writeFileSync(path.join(dir, 'coverage-expected-targets/expected-targets.json'), JSON.stringify({version: 1, targets}));
}

function artifact(dir, lines, meta = metadata) {
  fs.mkdirSync(dir, {recursive: true});
  fs.writeFileSync(path.join(dir, 'metadata.json'), meta);
  fs.writeFileSync(path.join(dir, 'lines.json'), lines);
}

test('merges complementary coverage exactly once per executable line', () => {
  const dir = scratch();
  try {
    artifact(path.join(dir, 'a'), report({1: true, 2: false, 3: false}));
    artifact(path.join(dir, 'b'), report({1: false, 2: true, 3: false}));
    const result = reports.mergeReports(reports.findReports(dir));
    assert.equal(result.total, 3);
    assert.equal(result.covered, 2);
    assert.equal(result.artifactCount, 2);
  } finally { fs.rmSync(dir, {recursive: true, force: true}); }
});

test('rejects invalid metadata, empty maps and non-plugin paths using the same parser', () => {
  for (const meta of ['{}', 'null', '{', JSON.stringify({pluginPath: '../local/mxsdk'}), JSON.stringify({pluginPath: 5})]) {
    assert.throws(() => reports.parseReport(meta, report({1: true})));
  }
  for (const lines of [report({}), JSON.stringify({version: 1, files: {'/runner/moodle/lib/core.php': {1: true}}})]) {
    assert.throws(() => reports.parseReport(metadata, lines));
  }
  const files = reports.parseReport(metadata, JSON.stringify({version: 1, files: {
    '/runner/moodle/public/local/mxsdk/classes/example.php': {1: true},
    '/runner/moodle/public/local/dependency/foo.php': {1: false},
    '/runner/moodle/public/local/mxsdk_extra/foo.php': {1: false},
    '/runner/moodle/public/local/mxsdk/../../core.php': {1: false},
  }}));
  assert.deepEqual(files, {'classes/example.php': {1: true}});
});

test('baseline discovery skips missing/invalid metadata, empty and out-of-plugin reports before a usable run', async () => {
  const dir = scratch();
  const downloads = [];
  let selected = '';
  try {
    const candidates = [
      {'clover.xml': '<coverage><file/></coverage>'},
      {'lines.json': report({1: true})},
      {'metadata.json': '{', 'lines.json': report({1: true})},
      {'metadata.json': metadata, 'lines.json': report({})},
      {'metadata.json': metadata, 'lines.json': JSON.stringify({version: 1, files: {'/runner/moodle/lib/core.php': {1: true}}})},
      {'metadata.json': metadata, 'lines.json': report({1: false})},
    ];
    for (const [index, files] of candidates.entries()) {
      const folder = path.join(dir, String(index));
      fs.mkdirSync(folder);
      for (const [name, content] of Object.entries(files)) fs.writeFileSync(path.join(folder, name), content);
      execFileSync('zip', ['-q', path.join(dir, `${index}.zip`), ...Object.keys(files)], {cwd: folder});
    }
    fs.writeFileSync(path.join(dir, 'expected-targets.json'), JSON.stringify({version: 1, targets: [targetA]}));
    execFileSync('zip', ['-q', path.join(dir, 'manifest.zip'), 'expected-targets.json'], {cwd: dir});
    manifest(path.join(dir, 'coverage-summary/pr'), [targetA]);
    await vm.runInNewContext(`(async () => {${action.runs.steps.find(s => s.name === 'Finding base branch coverage run').with.script}\n})()`, {
      Buffer,
      require: name => name === 'fs' ? {...fs, appendFileSync: (file, value) => { selected += value; }} : require(name),
      process: {env: {GITHUB_WORKSPACE: dir, BASELINE_MODULE: path.resolve('coverage-summary/baseline.js'), BASELINE_WAIT_MINUTES: '0', REPORTS_MODULE: path.resolve('coverage-summary/reports.js'), ARTIFACT_PREFIX: 'coverage-', GITHUB_ENV: '/env'}},
      context: {repo: {owner: 'test', repo: 'plugin'}, payload: {pull_request: {base: {ref: 'main'}}}},
      core: {notice: () => {}, warning: () => {}},
      github: {
        paginate: async (method, params) => method === 'runs' ? candidates.map((_, id) => ({id, status: 'completed', conclusion: 'success'}))
          : [{id: 'manifest', name: 'coverage-expected-targets', expired: false}, {id: params.run_id, name: targetA, expired: false}],
        rest: {actions: {
          getWorkflowRun: async () => ({data: {workflow_id: 7}}),
          listWorkflowRuns: 'runs', listWorkflowRunArtifacts: 'artifacts',
          downloadArtifact: async ({artifact_id}) => { if (artifact_id !== 'manifest') downloads.push(artifact_id); return {data: fs.readFileSync(path.join(dir, `${artifact_id}.zip`))}; },
        }},
      },
    });
    assert.deepEqual(downloads, [0, 1, 2, 3, 4, 5]);
    assert.match(selected, /base_coverage_run_id=5\n/);
    // The same run selected by discovery is actually consumable by the merger.
    assert.equal(reports.mergeReports(reports.findReports(path.join(dir, '5'))).total, 1);
  } finally { fs.rmSync(dir, {recursive: true, force: true}); }
});

test('summary updates the existing bot comment using exact line reports', async () => {
  const dir = scratch();
  let comment;
  try {
    artifact(path.join(dir, 'coverage-summary/pr', targetA), report({1: true, 2: true}));
    artifact(path.join(dir, 'coverage-summary/base', targetA), report({1: true, 2: false}));
    for (const side of ['base', 'pr']) manifest(path.join(dir, 'coverage-summary', side), [targetA]);
    await vm.runInNewContext(`(async () => {${action.runs.steps.find(s => s.name === 'Commenting combined PR coverage diff').with.script}\n})()`, {
      require, process: {env: {GITHUB_WORKSPACE: dir, REPORTS_MODULE: path.resolve('coverage-summary/reports.js'), BASE_ARTIFACTS_FOUND: 'true'}},
      context: {repo: {owner: 'test', repo: 'plugin'}, payload: {pull_request: {number: 4}}},
      core: {warning: assert.fail},
      github: {paginate: async () => [{id: 7, user: {type: 'Bot'}, body: '<!-- moodle-test-action-coverage-summary -->'}], rest: {issues: {
        listComments: () => {}, createComment: assert.fail, updateComment: async value => { comment = value; },
      }}},
    });
    assert.equal(comment.comment_id, 7);
    assert.match(comment.body, /50\.00% \(1\/2\).*100\.00% \(2\/2\).*\+50\.00%/);
  } finally { fs.rmSync(dir, {recursive: true, force: true}); }
});

test('producer skips artifacts with missing or empty exact line reports', () => {
  const producer = YAML.parse(fs.readFileSync('phpunit-test/action.yml', 'utf8'));
  const script = producer.runs.steps.find(s => s.name === 'Resolve coverage artifact metadata').run;
  const dir = scratch();
  try {
    fs.mkdirSync(path.join(dir, 'coverage'));
    fs.writeFileSync(path.join(dir, 'coverage/clover.xml'), '<coverage/>');
    for (const empty of [false, true]) {
      if (empty) fs.writeFileSync(path.join(dir, 'coverage/lines.json'), '');
      execFileSync('bash', ['-e', '-c', script], {env: {...process.env, GITHUB_WORKSPACE: dir, GITHUB_ENV: path.join(dir, 'env')}});
      assert.equal(fs.existsSync(path.join(dir, 'coverage/metadata.json')), false);
    }
  } finally { fs.rmSync(dir, {recursive: true, force: true}); }
});

test('large current and diff reports explain the display limit while counting all files', async () => {
  for (const baseline of [false, true]) {
    const dir = scratch();
    let body;
    try {
      const files = Object.fromEntries(Array.from({length: 160}, (_, index) => [
        `/runner/moodle/local/mxsdk/classes/file${String(index).padStart(3, '0')}.php`, {1: index < 100},
      ]));
      const lines = JSON.stringify({version: 1, files});
      for (const side of baseline ? ['pr', 'base'] : ['pr']) {
        const root = path.join(dir, 'coverage-summary', side);
        artifact(path.join(root, targetA), lines);
        manifest(root, [targetA]);
      }
      await vm.runInNewContext(`(async () => {${action.runs.steps.find(s => s.name === 'Commenting combined PR coverage diff').with.script}\n})()`, {
        require, process: {env: {GITHUB_WORKSPACE: dir, REPORTS_MODULE: path.resolve('coverage-summary/reports.js'), BASE_ARTIFACTS_FOUND: String(baseline)}},
        context: {repo: {owner: 'test', repo: 'plugin'}, payload: {pull_request: {number: 4}}}, core: {warning: assert.fail},
        github: {paginate: async () => [], rest: {issues: {listComments: () => {}, createComment: async value => { body = value.body; }}}},
      });
      assert.match(body, /Showing 100 of 160 files to keep this comment manageable/);
      assert.match(body, /remaining 60 file rows are not displayed; all files are included in the overall coverage totals above/);
      assert.match(body, /62\.50% \(100\/160/);
      assert.equal((body.match(/^\| `classes\//gm) || []).length, 100);
    } finally { fs.rmSync(dir, {recursive: true, force: true}); }
  }
});

test('baseline timeout posts complete current coverage with run link but no deltas', async () => {
  const dir = scratch();
  let body;
  try {
    artifact(path.join(dir, 'coverage-summary/pr', targetA), report({1: true}));
    manifest(path.join(dir, 'coverage-summary/pr'), [targetA]);
    await vm.runInNewContext(`(async () => {${action.runs.steps.find(s => s.name === 'Commenting combined PR coverage diff').with.script}\n})()`, {
      require, process: {env: {GITHUB_WORKSPACE: dir, REPORTS_MODULE: path.resolve('coverage-summary/reports.js'),
        BASE_ARTIFACTS_FOUND: 'false', BASE_COVERAGE_REASON: 'Coverage comparison pending: base run https://github.com/test/plugin/actions/runs/2'}},
      context: {repo: {owner: 'test', repo: 'plugin'}, payload: {pull_request: {number: 4}}},
      core: {warning: assert.fail},
      github: {paginate: async () => [], rest: {issues: {listComments: () => {}, createComment: async value => { body = value.body; }}}},
    });
    assert.match(body, /Coverage comparison pending/);
    assert.match(body, /actions\/runs\/2/);
    assert.match(body, /Current PR coverage: 100\.00% \(1\/1 executable lines\)/);
    assert.doesNotMatch(body, /not comparable|\| Statements \||\| Diff \|/);
  } finally { fs.rmSync(dir, {recursive: true, force: true}); }
});

test('complete PR shows current totals and per-file coverage for unavailable or unusable baselines', async () => {
  for (const baseline of ['absent', 'failed', 'empty-download', 'invalid-metadata', 'incomplete']) {
    const dir = scratch();
    let comment;
    try {
      const prRoot = path.join(dir, 'coverage-summary/pr');
      artifact(path.join(prRoot, targetA), report({1: true, 2: false}));
      manifest(prRoot, [targetA]);
      if (['invalid-metadata', 'incomplete'].includes(baseline)) {
        const baseRoot = path.join(dir, 'coverage-summary/base');
        artifact(path.join(baseRoot, targetA), report({1: true, 2: true}), baseline === 'invalid-metadata' ? '{}' : metadata);
        manifest(baseRoot, baseline === 'incomplete' ? [targetA, targetB] : [targetA]);
      }
      await vm.runInNewContext(`(async () => {${action.runs.steps.find(s => s.name === 'Commenting combined PR coverage diff').with.script}\n})()`, {
        require, process: {env: {GITHUB_WORKSPACE: dir, REPORTS_MODULE: path.resolve('coverage-summary/reports.js'),
          BASE_ARTIFACTS_FOUND: ['absent', 'failed'].includes(baseline) ? 'false' : 'true',
          BASE_COVERAGE_REASON: baseline === 'failed' ? 'Coverage comparison unavailable: base workflow failed.' : ''}},
        context: {repo: {owner: 'test', repo: 'plugin'}, payload: {pull_request: {number: 4}}}, core: {warning: () => {}},
        github: {paginate: async () => [{id: 7, user: {type: 'Bot'}, body: '<!-- moodle-test-action-coverage-summary -->'}], rest: {issues: {
          listComments: () => {}, createComment: assert.fail, updateComment: async value => { comment = value; },
        }}},
      });
      assert.equal(comment.comment_id, 7);
      assert.match(comment.body, /## Code Coverage/);
      assert.match(comment.body, /Current PR coverage: 50\.00% \(1\/2 executable lines\)/);
      assert.match(comment.body, /`classes\/example.php` \| 50\.00% \| 1\/2/);
      assert.match(comment.body, /subsequent PRs can show a diff/);
      assert.doesNotMatch(comment.body, /\| Diff \||\| Base \||\| removed \||\| added \||[+-]\d+\.\d+%/);
    } finally { fs.rmSync(dir, {recursive: true, force: true}); }
  }
});

test('no baseline does not allow an incomplete or invalid PR to present a current percentage', async () => {
  for (const invalid of ['missing-target', 'rejected-report', 'missing-manifest']) {
    const dir = scratch();
    let body;
    try {
      const root = path.join(dir, 'coverage-summary/pr');
      artifact(path.join(root, targetA), invalid === 'rejected-report' ? '{' : report({1: true}));
      if (invalid !== 'missing-manifest') manifest(root, invalid === 'missing-target' ? [targetA, targetB] : [targetA]);
      await vm.runInNewContext(`(async () => {${action.runs.steps.find(s => s.name === 'Commenting combined PR coverage diff').with.script}\n})()`, {
        require, process: {env: {GITHUB_WORKSPACE: dir, REPORTS_MODULE: path.resolve('coverage-summary/reports.js'), BASE_ARTIFACTS_FOUND: 'false'}},
        context: {repo: {owner: 'test', repo: 'plugin'}, payload: {pull_request: {number: 4}}}, core: {warning: () => {}},
        github: {paginate: async () => [], rest: {issues: {listComments: () => {}, createComment: async value => { body = value.body; }}}},
      });
      assert.match(body, /Coverage incomplete \/ not comparable/);
      assert.doesNotMatch(body, /Current PR coverage:|\d+\.\d+%/);
    } finally { fs.rmSync(dir, {recursive: true, force: true}); }
  }
});

test('incomplete or rejected target sets never produce numeric deltas or removed-file rows', async () => {
  const cases = [
    {base: {a: report({1: true, 2: false}), b: report({1: false, 2: true})}, pr: {a: report({1: true, 2: false})}, prExpected: ['a', 'b'], expected: /PR missing expected targets: coverage-target-b/},
    {base: {a: report({1: true})}, pr: {b: report({1: true})}, currentOnly: true, expected: /Base missing usable targets: coverage-target-b/},
    {base: {a: report({1: true}), b: '{'}, pr: {a: report({1: true})}, currentOnly: true, expected: /Base rejected target coverage-target-b/},
    {base: {a: report({1: true})}, pr: {a: report({1: true}), b: '{'}, expected: /PR rejected target coverage-target-b/},
    {base: {a: report({1: true})}, pr: {a: '{'}, expected: /PR has no usable coverage targets/},
    {base: {a: report({1: true})}, pr: {}, expected: /did not produce any coverage artifacts/},
  ];
  for (const fixture of cases) {
    const dir = scratch();
    let body;
    try {
      for (const side of ['base', 'pr']) {
        const root = path.join(dir, 'coverage-summary', side);
        for (const [target, lines] of Object.entries(fixture[side])) artifact(path.join(root, `coverage-target-${target}`), lines);
        const expected = side === 'pr' && fixture.prExpected ? fixture.prExpected : Object.keys(fixture[side]);
        if (expected.length) manifest(root, expected.map(target => `coverage-target-${target}`));
      }
      await vm.runInNewContext(`(async () => {${action.runs.steps.find(s => s.name === 'Commenting combined PR coverage diff').with.script}\n})()`, {
        require, process: {env: {GITHUB_WORKSPACE: dir, REPORTS_MODULE: path.resolve('coverage-summary/reports.js'), BASE_ARTIFACTS_FOUND: 'true'}},
        context: {repo: {owner: 'test', repo: 'plugin'}, payload: {pull_request: {number: 4}}},
        core: {warning: () => {}},
        github: {paginate: async () => [], rest: {issues: {
          listComments: () => {}, createComment: async value => { body = value.body; },
        }}},
      });
      assert.match(body, fixture.currentOnly ? /Current PR coverage:/ : /Coverage incomplete \/ not comparable/);
      assert.match(body, fixture.expected);
      assert.doesNotMatch(body, /\| Statements \||\| Diff \||\| removed \|/);
      if (!fixture.currentOnly) assert.doesNotMatch(body, /\d+\.\d+%/);
    } finally { fs.rmSync(dir, {recursive: true, force: true}); }
  }
});

test('discovers metadata-only artifacts as rejected targets instead of silently losing them', () => {
  const dir = scratch();
  try {
    artifact(path.join(dir, 'a'), report({1: true}));
    fs.mkdirSync(path.join(dir, 'b'));
    fs.writeFileSync(path.join(dir, 'b/metadata.json'), metadata);
    const merged = reports.mergeReports(reports.findReports(dir));
    assert.deepEqual(merged.targets, ['a']);
    assert.equal(merged.rejected[0].target, 'b');
    assert.ok(reports.comparisonIssues(merged, merged).some(issue => issue.includes('rejected target b')));
  } finally { fs.rmSync(dir, {recursive: true, force: true}); }
});

test('expected A,B with only A on both sides blocks the numeric PR comment', async () => {
  const dir = scratch();
  let body;
  try {
    for (const side of ['base', 'pr']) {
      const root = path.join(dir, 'coverage-summary', side);
      artifact(path.join(root, targetA), report({1: true}));
      manifest(root, [targetA, targetB]);
    }
    await vm.runInNewContext(`(async () => {${action.runs.steps.find(s => s.name === 'Commenting combined PR coverage diff').with.script}\n})()`, {
      require, process: {env: {GITHUB_WORKSPACE: dir, REPORTS_MODULE: path.resolve('coverage-summary/reports.js'), BASE_ARTIFACTS_FOUND: 'true'}},
      context: {repo: {owner: 'test', repo: 'plugin'}, payload: {pull_request: {number: 4}}}, core: {warning: assert.fail},
      github: {paginate: async () => [], rest: {issues: {listComments: () => {}, createComment: async value => { body = value.body; }}}},
    });
    assert.match(body, /Coverage incomplete \/ not comparable/);
    assert.match(body, /PR missing expected targets: coverage-target-b/);
    assert.doesNotMatch(body, /\| Statements \||\d+\.\d+%/);
  } finally { fs.rmSync(dir, {recursive: true, force: true}); }
});

test('manifest validation fails closed on missing, invalid, duplicate or empty expectations', () => {
  for (const value of ['null', '{}', '{', '{"version":1,"targets":[]}', JSON.stringify({version: 1, targets: [targetA, targetA]})]) {
    assert.throws(() => reports.readExpectedTargets(value));
  }
  const dir = scratch();
  try {
    artifact(path.join(dir, targetA), report({1: true}));
    const run = reports.mergeRun(dir);
    assert.ok(reports.comparisonIssues(run, run).some(issue => issue.includes('expected-target manifest')));
  } finally { fs.rmSync(dir, {recursive: true, force: true}); }
});

test('expectations include experimental PHPUnit targets and exclude Behat using the producer identity', () => {
  const a = {suite: 'phpunit', moodle: 'MOODLE_500_STABLE', php: '8.3', dbtype: 'mysqli', os: 'ubuntu-latest', moodle_repository: 'moodle/moodle'};
  const b = {...a, php: '8.4', experimental: true};
  const expected = expectedTargets([a, b, {...a, suite: 'behat'}]);
  assert.deepEqual(expected.targets, [targetName(a), targetName(b)].sort());
  assert.throws(() => expectedTargets([a, a]), /Duplicate/);
  const complete = {targets: expected.targets, expectedTargets: expected.targets, rejected: []};
  assert.deepEqual(reports.comparisonIssues(complete, complete), []);
  const missingExperimental = {...complete, targets: [targetName(a)]};
  assert.ok(reports.comparisonIssues(missingExperimental, missingExperimental).some(issue => issue.includes(targetName(b))));
});

test('legacy experimental Cartesian dimension remains distinct and normalizes string inputs', () => {
  const {legacyRows} = require('./resolve-matrix');
  const {rows} = legacyRows({phpVersions: ['8.3'], moodleVersions: ['MOODLE_500_STABLE'],
    repositories: ['moodle/moodle'], os: ['ubuntu-latest'], dbTypes: ['mysqli'],
    experimental: [false, true], excludes: [], suites: ['phpunit'], dependencies: ''});
  const manifest = expectedTargets(rows);
  assert.equal(manifest.targets.length, 2);
  assert.notEqual(manifest.targets[0], manifest.targets[1]);
  for (const row of rows) assert.equal(targetName(row), targetName({...row, experimental: String(row.experimental)}));
});

test('both manifest downloads are independent of the report artifact prefix', () => {
  const downloads = action.runs.steps.filter(step => step.uses?.startsWith('actions/download-artifact@'));
  for (const side of ['pr', 'base']) {
    const manifestDownload = downloads.find(step => step.with.name === 'coverage-expected-targets' && step.with.path.endsWith(`/${side}/coverage-expected-targets`));
    assert.ok(manifestDownload);
    assert.equal(manifestDownload.with.pattern, undefined);
    const reportDownload = downloads.find(step => step.with.path.endsWith(`/${side}`));
    assert.equal(reportDownload.with.pattern.replace('${{ inputs.artifact-prefix }}', 'coverage-target-'), 'coverage-target-*');
  }
});

test('baseline search skips newest incomplete experimental matrix for older complete matrix with custom prefix', async () => {
  const dir = scratch();
  let selected = '';
  try {
    const archives = [
      {'expected-targets.json': JSON.stringify({version: 1, targets: [targetA, targetB]})},
      {'metadata.json': metadata, 'lines.json': report({1: true})},
    ];
    archives.forEach((files, id) => {
      const folder = path.join(dir, String(id));
      fs.mkdirSync(folder);
      for (const [name, content] of Object.entries(files)) fs.writeFileSync(path.join(folder, name), content);
      execFileSync('zip', ['-q', path.join(dir, `${id}.zip`), ...Object.keys(files)], {cwd: folder});
    });
    manifest(path.join(dir, 'coverage-summary/pr'), [targetA, targetB]);
    await vm.runInNewContext(`(async () => {${action.runs.steps.find(s => s.name === 'Finding base branch coverage run').with.script}\n})()`, {
      Buffer, require: name => name === 'fs' ? {...fs, appendFileSync: (file, value) => { selected += value; }} : require(name),
      process: {env: {GITHUB_WORKSPACE: dir, BASELINE_MODULE: path.resolve('coverage-summary/baseline.js'), BASELINE_WAIT_MINUTES: '0', REPORTS_MODULE: path.resolve('coverage-summary/reports.js'), ARTIFACT_PREFIX: 'coverage-target-', GITHUB_ENV: '/env'}},
      context: {repo: {owner: 'test', repo: 'plugin'}, payload: {pull_request: {base: {ref: 'main'}}}},
      core: {notice: () => {}, warning: assert.fail},
      github: {paginate: async (method, params) => method === 'runs' ? [{id: 2, status: 'completed', conclusion: 'success'}, {id: 1, status: 'completed', conclusion: 'success'}]
        : [{id: 0, name: 'coverage-expected-targets'}, {id: 1, name: targetA}, ...(params.run_id === 1 ? [{id: 1, name: targetB}] : [])],
        rest: {actions: {getWorkflowRun: async () => ({data: {workflow_id: 7}}), listWorkflowRuns: 'runs', listWorkflowRunArtifacts: 'artifacts',
          downloadArtifact: async ({artifact_id}) => ({data: fs.readFileSync(path.join(dir, `${artifact_id}.zip`))}),
        }},
      },
    });
    assert.match(selected, /base_coverage_run_id=1\n/);
  } finally { fs.rmSync(dir, {recursive: true, force: true}); }
});

test('fallback config scopes plugin source for PHPUnit 9 and 11', () => {
  const dir = scratch();
  try {
    for (const major of [9, 11]) {
      const tag = major === 9 ? 'coverage' : 'source';
      fs.writeFileSync(path.join(dir, 'input.xml'), `<phpunit bootstrap="lib/bootstrap.php"><testsuites><testsuite name="plugin"/></testsuites><${tag}><include><directory>lib</directory></include></${tag}></phpunit>`);
      execFileSync('php', ['phpunit-test/prepare-coverage.php', path.join(dir, 'input.xml'), path.join(dir, 'output.xml'), dir, String(major)]);
      const xml = fs.readFileSync(path.join(dir, 'output.xml'), 'utf8');
      assert.ok(xml.includes(`<directory suffix=".php">${dir}</directory>`));
      assert.match(xml, /bootstrap="lib\/bootstrap.php"/);
      assert.doesNotMatch(xml, /<directory>lib</);
    }
  } finally { fs.rmSync(dir, {recursive: true, force: true}); }
});

test('PHPUnit-generated one-line method fixture matches native statement metrics', () => {
  const root = '.github/scripts/fixtures/coverage-methods';
  const clover = fs.readFileSync(`${root}/clover.xml`, 'utf8');
  assert.match(clover, /type="method" name="covered"/);
  assert.match(clover, /type="method" name="uncovered"/);
  const dir = scratch();
  try {
    artifact(dir, fs.readFileSync(`${root}/lines.json`, 'utf8'));
    const merged = reports.mergeReports(reports.findReports(dir));
    const metrics = [...clover.matchAll(/<metrics\b[^>]*statements="(\d+)" coveredstatements="(\d+)"/g)].pop();
    assert.equal(merged.total, Number(metrics[1]));
    assert.equal(merged.covered, Number(metrics[2]));
    const lines = reports.parseReport(metadata, fs.readFileSync(`${root}/lines.json`, 'utf8'))['classes/Methods.php'];
    assert.equal(lines['4'], true);
    assert.equal(lines['5'], false);
    assert.equal(Object.hasOwn(lines, '6'), false); // Multiline declaration is not executable.
  } finally { fs.rmSync(dir, {recursive: true, force: true}); }
});

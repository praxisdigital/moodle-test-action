// Exercise the real composite status expression on an Actions runner. Replace
// Moodle, Docker and the GitHub API with a pass, a cleanup error and an output.
const fs = require('node:fs');
const YAML = require('yaml');

const { runs: { steps } } = YAML.parse(fs.readFileSync('behat-test/action.yml', 'utf8'));
const cleanup = steps.find(step => step.name === 'Stop job-owned Behat services');
const status = steps.find(step => step.env?.BEHAT_OUTCOME);
const fixture = {
  name: 'Behat cleanup regression',
  description: 'Report the would-be commit outcome after a failed cleanup',
  outputs: { outcome: { value: '${{ steps.report.outputs.outcome }}' } },
  runs: {
    using: 'composite',
    steps: [
      { id: 'detect', shell: 'bash', run: 'echo has_behat=true >> "$GITHUB_OUTPUT"' },
      { id: 'selenium', shell: 'bash', run: 'echo run_dir="$RUNNER_TEMP" >> "$GITHUB_OUTPUT"' },
      { id: 'run_behat', shell: 'bash', run: 'exit 0' },
      cleanup,
      {
        id: 'report', if: 'always()', shell: 'bash',
        env: { BEHAT_OUTCOME: status.env.BEHAT_OUTCOME },
        run: 'echo "outcome=$BEHAT_OUTCOME" >> "$GITHUB_OUTPUT"',
      },
    ],
  },
};
fs.mkdirSync('cleanup-fixture', { recursive: true });
fs.writeFileSync('cleanup-fixture/action.yml', YAML.stringify(fixture));
fs.writeFileSync('cleanup-fixture/service.sh', 'exit 1\n');

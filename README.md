# Moodle Test Action

Reusable GitHub Actions setup for Moodle plugin PHPUnit and optional Behat runs.

## Recommended Workflow

Use the central reusable workflow from plugin repositories:

```yaml
name: Moodle CI

on:
  pull_request:
    types: [ opened, reopened, synchronize ]
  push:
    branches: [main, master, '*_STABLE', '*_LATEST']
  issue_comment:
    types: [created]
  workflow_dispatch:

permissions:
  contents: read
  actions: read
  pull-requests: write
  issues: write
  statuses: write

jobs:
  ci:
    uses: praxisdigital/moodle-test-action/.github/workflows/ci.yml@master
    secrets: inherit
```

Restrict `push` to the branches that need post-merge CI; pull requests already run CI on each new commit. An unrestricted `push` trigger also starts a separate workflow run for every commit to an open PR branch. The reusable workflow has one `setup` job followed by the test matrix and does not create a skipped push-gate check on PRs. Adjust the branch patterns to match your protected/default branches. If a branch matching the `push` filter is itself used as a PR head, GitHub still starts both events; exclude such branches from `push` if they must have only one run.

The reusable workflow uses the automatic resolver by default. No `automatic` input is needed:

```yaml
jobs:
  ci:
    uses: praxisdigital/moodle-test-action/.github/workflows/ci.yml@master
    secrets: inherit
    with:
      db_types: '["mysqli"]'
      # Optional: php_versions: '["8.3", "8.4"]'
      # Optional: products: '["moodle"]' or '["workplace"]' (default: both)
      # Optional: target_releases: '["5.0", "5.2", "5.3"]' (override branch-based release selection)
      # Keep db_types, dependencies and optional Behat/service settings as needed.
```

The automatic matrix comes from [the central target catalogue](.github/moodle-test-targets.json) and the plugin revision's `version.php`. Callers normally need only database types, dependencies and optional test/service settings. Set `automatic: 'false'` explicitly to use the legacy matrix and its one-off overrides.

Examples:

- [Basic workflow](examples/ci.yml)
- [Workflow with static dependencies](examples/ci-with-dependencies.yml)

These are templates, not active workflows in this repository. Only
[`validate-resolver.yml`](.github/workflows/validate-resolver.yml) runs here; on
pull requests, pushes to `master`, or manual dispatch it runs `npm test` and
checks workflow syntax with a pinned `actionlint` binary.

## Configuration and precedence

Set organization variables in **Organization Settings → Secrets and variables → Actions → Variables**, or repository variables in the equivalent **Repository Settings** page. Use the names below (for example, `MOODLE_PRODUCTS`), with the value shown as plain text; do not wrap the entire JSON value in extra quotes in the settings page. GitHub gives a repository variable precedence over an organization variable with the same name. For normal PR, push and manual runs, an explicit caller `with:` input takes precedence over the resolved variable; an empty input falls back to the variable, then to the built-in default. This section describes the reusable workflow called from a plugin repository's `.github/workflows/ci.yml`; the [root action](#root-action-usage) is configured separately. Variables do not change the caller's `on:` triggers or `runs-on` directly.

For example, set organization variable `MOODLE_PRODUCTS` to `["workplace"]` for Workplace-only automatic tests. A repository can override it with `["moodle"]`, and this caller overrides either variable:

```yaml
jobs:
  ci:
    uses: praxisdigital/moodle-test-action/.github/workflows/ci.yml@master
    secrets: inherit
    with:
      products: '["moodle", "workplace"]'
      db_types: '["mysqli", "pgsql"]'
```

### Inputs with organization/repository variable fallbacks

| Caller `with:` input | Actions variable | Applies to | Value and default when unset | Full example (variable value) |
| --- | --- | --- | --- | --- |
| `products` | `MOODLE_PRODUCTS` | Automatic only | JSON array of `["moodle"]` and/or `["workplace"]`; empty/unset selects **both**. An invalid or empty JSON array fails setup. | `["moodle", "workplace"]` |
| N/A | `MOODLE_PLUGIN_DEPENDENCY_MATRIX` | Automatic only | JSON object mapping Moodle release start points to complete arrays of `org/repo@ref` dependencies. Each entry applies to that release and later releases until the next key, for Moodle and Workplace, PHPUnit and Behat. Before the first key, uses `dependencies` / `MOODLE_PLUGIN_DEPENDENCIES`; `[]` clears dependencies from its release onward. No JSON comments or Git SSH URLs. | `{"4.2":["my-org/local_shared@MOODLE_402_STABLE","my-org/block_widget@v1"],"5.0":["my-org/local_shared@MOODLE_500_STABLE","my-org/block_widget@v2"]}` |
| `db_types` | `MOODLE_DB_TYPES` | Both modes | JSON array of `"mysqli"`, `"pgsql"`, and/or `"sqlsrv"`; default `["mysqli"]`. PHPUnit supports all three; Behat rows for `sqlsrv` are skipped. | `["mysqli", "pgsql"]` |
| `dependencies` | `MOODLE_PLUGIN_DEPENDENCIES` | Both modes | JSON array of `"org/repo@ref"` strings (or whitespace-separated entries); default none. | `["my-org/local_shared@main", "my-org/block_widget@v1"]` |
| `php_versions` | `MOODLE_SUPPORTED_PHP_VERSIONS` | **Input:** both modes. **Variable:** legacy only. | JSON array such as `["8.3", "8.4"]`. Automatic mode uses **only an explicit input** as an optional filter on each catalogue target; without it, all supported PHP versions run. Legacy default `["8.4"]`. | `["8.3", "8.4"]` |
| `moodle_versions` | `MOODLE_SUPPORTED_VERSIONS` | Legacy only | JSON refs, e.g. `["MOODLE_502_STABLE"]`; default `["MOODLE_502_STABLE"]`. | `["MOODLE_500_STABLE", "MOODLE_502_STABLE"]` |
| `moodle_repositories` | `MOODLE_REPOS` | Legacy only | JSON `org/repo` array; default `["moodle/moodle"]`. | `["moodle/moodle"]` |
| `os` | `MOODLE_OS` | Legacy only | JSON runner-label array; default `["ubuntu-latest"]`. Automatic rows always use `ubuntu-latest`, regardless of this setting. | `["ubuntu-latest"]` |
| `experimental` | `MOODLE_EXPERIMENTAL` | Legacy only | JSON boolean array; default `[false]`. Automatic targets use their catalogue flags. | `[false]` |
| `exclude_matrix` | `MOODLE_EXCLUDE_MATRIX` | Legacy only | JSON array of row-matching objects; default `[]`. For example, `[{"dbtype":"pgsql","php":"8.4"}]`. | `[{"dbtype":"pgsql","php":"8.4"}]` |
| `plugin_component` | `MOODLE_PLUGIN_COMPONENT` | PHPUnit only | Optional Moodle component override; normally detected from `version.php`. | `local_example` |
| `plugin_path` | `MOODLE_PLUGIN_PATH` | PHPUnit only | Optional plugin install-path override; normally detected. | `local/example` |
| `additional_phpunit_arguments` | `MOODLE_ADDITIONAL_PHPUNIT_ARGUMENTS` | PHPUnit only | Extra PHPUnit CLI arguments; default empty. | `--filter ExampleTest` |
| `additional_behat_arguments` | `MOODLE_ADDITIONAL_BEHAT_ARGUMENTS` | Behat only | Extra Behat CLI arguments; default empty. | `--tags @example` |
| `org` | `MOODLE_ORG` | GitHub App setup | App installation owner; defaults to the calling repository's owner. | `my-org` |

The App ID can separately be set as `MOODLE_CI_APP_ID` in an Actions **secret or variable** (secret takes precedence). `MOODLE_CI_APP_PRIVATE_KEY` must be an Actions **secret**, not a variable. Use `secrets: inherit` in the caller; see [Private repositories](#private-repositories-github-app).

On-demand `#behat` commands require a GitHub App installed on the repository's organization with **Organization Members: read** permission. Only active members of that organization (including private members) can request a run; outside collaborators cannot. If the App token or membership lookup is unavailable, the command is ignored. Configure the App ID and private key above even for public repositories that use `#behat`.

### Inputs without variable fallbacks

These are set under the caller job's `with:` (not by an organization/repository variable):

| Input | Default / effect |
| --- | --- |
| `automatic` | `'true'` uses the central target catalogue; `'false'` enables the legacy Cartesian matrix and its one-off overrides. |
| `target_releases` | Empty (default) uses automatic branch-based release selection. In automatic mode, a JSON array such as `'["5.0", "5.2", "5.3"]'` selects exactly those catalogue releases for each selected product, including optional releases; it bypasses plugin branch boundaries and the baseline/required-milestone rule. Ignored in legacy mode. |
| `run_phpunit` | `'true'`; PHPUnit runs on PR, push and manual-dispatch events. |
| `run_behat` | `'true'`; Behat runs for `#behat` comments, manual dispatch and stable-branch pushes. Set `behat_on_pull_request: 'true'` to run it on ordinary PRs too. |
| `behat_on_pull_request` | `'false'`; controls automatic Behat on PRs. |
| `behat_increase_timeout` | `'2'` multiplier; `'0'` disables the increase. |
| `behat_workers` | `'1'` (serial). Set e.g. `'2'` to run concurrent Behat workers inside each selected matrix job. |
| `behat_step_timeout_minutes` | `'45'` minute step limit. |
| `post_no_tests_comment` | For `#behat`, defaults to `'true'`; otherwise `'false'`. |
| `post_commands_comment` | `'true'`; posts command help when a PR is opened. |
| `fail_on_empty_test_suite` | `'true'`; fail PHPUnit when no tests execute. |
| `pull_request_number` | Empty; optional explicit PR for comment/manual workflows. |
| `action_ref` | `'master'`; when calling a development ref of the reusable workflow, set this to the same ref so subactions and the resolver match. |

All JSON-array examples above are **strings** under YAML `with:` (use single quotes around the JSON). The on/off inputs are strings too (`'true'` / `'false'`). Invalid `products`, automatic-mode `target_releases`, and automatic-mode PHP filters fail setup; some legacy matrix inputs fall back to defaults with a warning when malformed. Empty `products` means both only in automatic mode; legacy mode builds its matrix from Moodle refs/repositories instead.

### Event-specific behavior

- For a normal PR, push or `workflow_dispatch`, the caller's `with:` values override repository variables, which override organization variables. The caller controls its own event triggers: an unrestricted `push:` and `pull_request:` can start two runs for the same PR commit. Restrict `push.branches` as in the [recommended workflow](#recommended-workflow); a PR head branch matching that filter still starts both events. Concurrency cancels superseded PR runs, not push runs.
- For an **organization-member `#behat` comment on a same-repository PR**, GitHub starts the workflow on the default branch, but setup reads the **PR merge commit's** `.github/workflows/ci.yml`. Its literal `with:` values for `automatic`, `products`, `target_releases`, matrix filters, dependencies and Behat settings override repository/organization variables. Omitted values fall back to variables/defaults, **not** the default-branch caller's `with:`. Dynamic `${{ ... }}` expressions in the PR workflow's `with:` fail because they cannot be evaluated safely. The PR file must have exactly one matching reusable-workflow job; it cannot change `org` or `action_ref` relative to the default-branch caller. Fork PR `#behat` comments are rejected. Other settings such as `behat_on_pull_request`, PHPUnit options, and App setup are not reconfigured from the PR's `with:` on a comment run. `issue_comment` must be enabled in the plugin repository's default-branch workflow for this to work.

With `automatic: 'false'`, the legacy fallbacks are Moodle 5.2, PHP 8.4, `moodle/moodle`, `ubuntu-latest`, MySQLi and non-experimental. With `automatic: 'true'`, the legacy Moodle-ref, repository, runner, experimental, exclusion and organization/repository PHP-version variables are ignored. If an explicit PHP filter excludes a non-experimental catalogue target, setup fails; excluded experimental targets are skipped with a warning.

## Automatic Moodle matrix

To run Moodle only without changing the minimal caller workflow, create a
repository **Actions variable** (not a secret) named `MOODLE_PRODUCTS` with the
value `["moodle"]` under **Settings → Secrets and variables → Actions → Variables**:

```sh
gh variable set MOODLE_PRODUCTS --body '["moodle"]' --repo OWNER/REPO
```

In automatic mode, product selection uses `with: products` first, then
`vars.MOODLE_PRODUCTS`, then both Moodle and Workplace. This applies to normal
runs and on-demand `#behat` runs. Use `["workplace"]` for Workplace only, or
`["moodle", "workplace"]` for both. Legacy mode keeps its explicit repository matrix.

The central [JSON catalogue](.github/moodle-test-targets.json) defines available test targets. Moodle has 4.0–4.5 and 5.0–5.3; Workplace has 4.0–4.1, 4.3–4.5 and 5.0–5.3, using `WORKPLACE_*_LATEST` rather than numbered or rolling refs. Each entry couples a release, product, exact core repository/ref, `required` flag and inclusive `php_min`/`php_max` versions. All PHP minor versions between those bounds are tested; for example `8.2`–`8.4` generates 8.2, 8.3 and 8.4. Set `version_file: "public/version.php"` for core branches using Moodle's new `public/` layout (otherwise the root file is used). Set `experimental: true` to make test failures non-blocking and skip a target with a warning when its core version cannot be read or its PHP range does not match the filter. The private Workplace fork's PHP support, refs and version-file paths still need verification with App access.

Automatic rows select database image versions from [the image configuration](.github/default-image-version.json): `overrides.product[product][release]` takes precedence over `overrides.php[php]`, then `defaults`. The PHP overrides choose MySQL 5.7 for PHP 7.3 and MySQL 8.0 for PHP 7.4; the Moodle 5.3 product override selects PostgreSQL 17. Other rows use the defaults. The selected version is passed to both PHPUnit and Behat. Legacy and standalone action callers retain their existing database image choices unless they pass an `image_version` input to a subaction.

For a PR, setup reads `version.php` from the PR **merge ref** and uses the PR's base branch; for a push it uses that commit and branch. Plugin release branches partition **both products'** catalogues by version: `MOODLE_41_STABLE` owns releases from 4.1 up to (but not including) the next release branch in that plugin repository. The branch prefix is not a product restriction. `41`/`401` and `50`/`500` normalize to the same releases. Workplace `*_LATEST` branches are also recognized. The first branch-name segment must be at least four characters, so issue branches beginning `mma_`, `tk_`, or `abc_` do not create release boundaries. PRs into **any** branch still run. Both products require a readable core ref, so private Workplace tests need GitHub App access even when the plugin branch starts `MOODLE_`.

Within its branch range, the resolver tests the **first version compatible with the plugin's `version.php` for each product** (the baseline), even if that target has `required: false`. It also tests later compatible targets marked `required: true`. Optional intervening releases do not run. The required milestones are 4.1, 4.5, 5.0, 5.2 and 5.3 for both products (Moodle 5.3 is experimental/non-blocking); 4.0, 4.2, 4.3, 4.4 and 5.1 remain available as baselines. For example, a 5.1 plugin branch between 5.0 and 5.2 tests only 5.1, while a 4.1 branch followed by 4.5 tests only 4.1. Non-release branches use the same baseline-plus-required policy without a plugin-branch range.

To test a plugin branch against specific newer Moodle releases even when another plugin release branch exists, set `target_releases` on that branch's caller workflow:

```yaml
with:
  products: '["moodle"]'
  target_releases: '["5.0", "5.2", "5.3"]'
```

This overrides automatic **release selection only**: each listed release runs, even if it is optional or belongs to a newer plugin branch. An empty input or `'[]'` keeps normal automatic selection. Releases must exist in the catalogue for every selected product (default: both); set `products: '["moodle"]'` to avoid selecting Workplace as well. Repository, ref, PHP ranges, database images and experimental status still come from the catalogue. The plugin's `version.php` metadata still applies; an explicitly requested release excluded by `$plugin->supported`/`$plugin->incompatible` or older than `$plugin->requires` fails setup. As with ordinary automatic selection, an unreadable experimental target or one excluded by a PHP filter is skipped with a warning. A PR into the branch tests its merge ref; a same-repository `#behat` comment uses the PR workflow's literal `target_releases` input.

The tested revision's `$plugin->requires`, `$plugin->supported` and `$plugin->incompatible` further filter the selection. Literal values are read without running plugin PHP. Core `version.php` is checked at each candidate ref to establish compatibility; the branch name does not override `version.php`. If no compatible target remains, setup fails. Without an explicit upper bound in plugin metadata, tests are the final check for compatibility with newer releases.

**One-off overrides remain available in legacy mode.** `with: moodle_versions`, `moodle_repositories`, `php_versions`, `os`, `experimental`, and `exclude_matrix` (or their existing `MOODLE_SUPPORTED_VERSIONS`, `MOODLE_REPOS`, `MOODLE_SUPPORTED_PHP_VERSIONS`, `MOODLE_OS`, `MOODLE_EXPERIMENTAL`, and `MOODLE_EXCLUDE_MATRIX` variables) retain their JSON-array format and Cartesian-product behavior. To test an unlisted version or an exceptional combination, set `automatic: 'false'` and supply the required overrides. Remove that input (or set it back to `'true'`) to use the catalogue regardless of old org/repo Moodle-ref and repository variables; there is no need to delete them. Database types and dependencies keep their previous inputs/variables in either mode.

Plugin component and install path are auto-detected from `$plugin->component` in `version.php`. Use `plugin_component` or `plugin_path` only for unusual plugins.

When using the root action, `action_ref` defaults to the same ref as `uses: praxisdigital/moodle-test-action@...`. The reusable workflow's `action_ref` defaults to `master`; when calling a development ref of `.github/workflows/ci.yml`, pass that same development ref as `action_ref` so setup checks out the matching resolver and catalogue.

## Code coverage

PHPUnit runs enable Xdebug coverage and upload Clover XML, an exact executable-line
JSON map, a text summary, and
plugin-path metadata as a `coverage-*` artifact for each matrix target, including
failed runs that produced reports. The reusable workflow automatically runs a
final coverage job on pull requests, merges the matrix reports, and updates one
PR comment with total and file-by-file coverage differences against the latest
successful base-branch run with complete coverage and the same expected targets.

Fallback runs using Moodle's generated PHPUnit configuration replace its source
filter with the plugin directory (excluding `tests` and `vendor`). Plugin-owned
PHPUnit configurations retain explicit source filters and exclusions; configurations
without an include filter receive plugin-scoped coverage automatically. Temporary
configurations stay beside their originals to preserve relative paths. The summary also rejects
files outside the plugin path and requires valid plugin-path metadata. Artifacts
are published only when non-empty Clover and executable-line reports exist; baseline discovery
skips older metadata-only artifacts and continues to the next successful run
until a usable executable-line report is found. Baseline discovery and merging
share metadata, path, and executable-line validation. Old Clover-only artifacts
are skipped: run the base-branch workflow again after upgrading.

Before launching tests, reusable workflow setup uploads a versioned
`coverage-expected-targets` artifact containing `expected-targets.json`, derived
from the resolved PHPUnit matrix including experimental targets. Its target
identities use the same function as the report producer. Numeric comparisons
require each run's reports to cover its independently recorded expected set,
identical successfully parsed target sets, and no rejected reports on either side.
If the PR itself is incomplete, the comment reports **Coverage incomplete / not
comparable** and lists missing/rejected PR targets, withholding percentages,
deltas and file additions/removals. A complete valid PR without a usable matching
baseline instead shows **current PR coverage**, including total executable lines
and a per-file table without deltas or added/removed labels. This also applies to
a missing/failed baseline, timeout, incompatible matrix, or unusable downloaded
base reports. The explanation identifies why no comparison is available.
Failed test jobs still upload valid reports; failed jobs without a report cannot
silently turn a partial matrix into a comparable diff.

Standalone/root-action callers must also upload `coverage-expected-targets`
before tests. Generate `expected-targets.json` with
`coverage-summary/targets.js`'s `expectedTargets(rows)` using their resolved
matrix rows (`suite: 'phpunit'`, `moodle`, `php`, `dbtype`, `os`,
`moodle_repository`), rather than deriving expectations from received reports.
Missing/invalid manifests withhold numeric comparisons. Baseline runs predating
the manifest must be refreshed.

Target identities include the normalized `experimental` flag, so legacy matrices
containing both `false` and `true` remain distinct. Baseline selection uses the
newest successful push with a complete expected matrix matching the PR and no
rejected reports, continuing to older runs when a newer candidate is incomplete
or incompatible. The mandatory
manifest is downloaded independently of `artifact-prefix`, including when the
report prefix is `coverage-target-`.

If no matching complete baseline exists but a base-branch push is queued or
running, the summary polls every 30 seconds for up to 15 minutes, then selects
the completed matching baseline automatically. A run whose setup has not yet
published its manifest is also allowed time to finish. A known different matrix
does not cause a wait. Existing matching complete baselines are used immediately.
No caller changes or additional permissions/triggers are needed.

Configure the limit with reusable workflow input `coverage_baseline_wait_minutes`
(or summary action input `baseline-wait-minutes`), from `0` to `60`; `0` disables
waiting. Timeout posts **Coverage comparison pending** with a base-run link;
failed/absent baselines produce an explicit unavailable message alongside current
PR coverage (when complete), without numeric deltas. A timeout does not arrange a later automatic refresh: rerun the summary
after the linked run succeeds. Initial setup still requires a base-branch run.
After the first PR merges, its successful base-branch push establishes a baseline
for subsequent PR diffs; PR comments themselves are never used as baselines.

The line map is generated locally from PHPUnit's raw coverage export, which is
deleted before upload. It preserves executable method-start lines that Clover
represents as methods, without counting non-executable method declarations.

Keep the caller workflow enabled for pushes to PR base branches as shown above
so baseline artifacts are available. The caller needs `actions: read` and
`issues: write` and `pull-requests: write` in addition to the normal CI permissions. If no baseline exists,
the comment explains why a diff is unavailable. When testing a development ref,
set `action_ref` to the same ref as the reusable workflow.

Users of the root compatibility action must add a final job themselves:

```yaml
  coverage:
    needs: PHPUnit
    if: ${{ always() && github.event_name == 'pull_request' }}
    runs-on: ubuntu-latest
    steps:
      - uses: praxisdigital/moodle-test-action/coverage-summary@master
```

## Behat

Behat runs when:

- `#behat` is posted on a pull request, review comment, or review body
- `workflow_dispatch` runs the workflow
- a push targets `main`, `master`, or a recognized release branch (`*_STABLE` or `*_LATEST`)
- `behat_on_pull_request: 'true'` is set for normal pull requests

Tagged Behat runs are supported:

```text
#behat @javascript
#behat @javascript @block_example
```

Only tags matching `@[A-Za-z0-9_-]+` are accepted. Multiple tags are passed as an OR expression.

If no `tests/behat/*.feature` files exist, the Behat job exits successfully and can optionally comment on the PR with `post_no_tests_comment: 'true'`.

### Parallel Behat in one job

Set `behat_workers: '2'` under the caller job's `with:` (also available on the
root action and `behat-test`). The same setting applies to authorized `#behat`
comments. Each matrix job initializes one clean site, discovers the selected
scenarios with the installed Behat's dry run, and clones only the workers it
needs. Each worker has its own MySQL or PostgreSQL database, dataroot, web
server (384 MiB OPcache), and headless Chrome session. Outline examples stay
together. The log shows combined step results and wall time; failures include
worker diagnostics.
The parallel step's `behat_step_timeout_minutes` budget includes initialization
and cloning. Cancelling the job or exceeding that timeout stops its workers.
Worker logs and Moodle faildumps are under `behat-reports/` in failure artifacts.

Parallel jobs start Selenium and the database while setting up PHP and checking
out Moodle. The disposable database stores its data on `tmpfs` and exposes only
a job-local Unix socket. PostgreSQL uses asynchronous commits and MySQL skips
binary logging. The action checks that PHP can query the seed database before
loading Moodle. Behat waits for a ready Grid with at least `behat_workers` slots.

The job summary separates service startup from time spent waiting, then shows
init, discovery, cloning, execution and each worker's scenario count and finish
time. The `behat-capacity-*` artifact includes the summary, phase and scenario
timings in `events.jsonl`, and five-second Linux samples in `samples.csv`, even
on successful runs. Scenario timings are diagnostic. Within each suite, the
runner assigns `@javascript` selectors first, then lighter selectors, largest
first in each group. Each JavaScript step counts as four ordinary steps when
balancing estimated load. Workers get one list per suite so Behat stays running
between scenarios.
CPU shares are percentages of total runner capacity for the Selenium and database
containers and sampled PHP processes. Short-lived processes between samples may
be missed. Missing readings (for example, without readable cgroup v2) are
unavailable, not zero. Compare jobs with matching revisions and matrix targets.

On Moodle versions with the ES-module controller, parallel workers use the
runner's nginx, when available, to cache successful JavaScript responses from
`/r.php/core/esm/<revision>/` marked `public, immutable`. Each worker has a
private, job-local cache; pages and AJAX requests go directly through to Moodle.
The capacity summary shows cache hits versus requests forwarded to PHP, plus
OPcache memory, hits, misses and restarts from each surviving PHP web server.
Unexpected server exits identify the worker, process and signal or exit code.
The worker's `batch-*.scenarios.jsonl` records the start of each scenario so
an interrupted run can be traced to a feature and line.

When trialling a feature branch, replace `master` in **both** places below so
the reusable workflow and its subactions come from the same ref:

```yaml
jobs:
  ci:
    uses: praxisdigital/moodle-test-action/.github/workflows/ci.yml@master
    secrets: inherit
    with:
      action_ref: master
      behat_workers: '2'
```

The parallel runner accepts `--tags`, `--name`, `--suite`, `--profile`, `--role`,
`--narrative`, `--dry-run`, `--strict`, `--stop-on-failure` (per worker),
`--verbose`, and `--allow-no-tests` where supported by the installed Behat.
Keep `behat_workers: '1'` for other native `run.php` arguments. Start with two
workers and compare passing **whole-job** times on your runner before increasing
the count: PHP, the database, and all Chrome sessions share that runner's CPU
and memory.

## Root Action Usage

The root action is a compatibility wrapper. It runs PHPUnit by default and Behat only when `run_behat: 'true'` is set.

```yaml
- uses: actions/create-github-app-token@v3
  id: app-token
  with:
    app-id: ${{ secrets.MOODLE_CI_APP_ID }}
    private-key: ${{ secrets.MOODLE_CI_APP_PRIVATE_KEY }}
    owner: praxisdigital
    permission-contents: read
- uses: praxisdigital/moodle-test-action@master
  with:
    php: '8.4'
    moodle: 'MOODLE_502_STABLE'
    moodle_repository: 'moodle/moodle'
    dbtype: 'mysqli'
    dependencies: |
      praxisdigital/local_pxsdk@master
    action_ref: 'mma_BehatOnDemand'
    PRIVATE_REPO_TOKEN: ${{ steps.app-token.outputs.token }}
```

## Private repositories (GitHub App)

The reusable workflow mints an org-scoped GitHub App installation token for private Moodle forks and **private** plugin dependencies. Setup also uses this token to inspect private Workplace core refs when resolving the matrix. Public Moodle (`moodle/moodle`) and public plugin dependencies clone without the App.

Configure the App only when CI must read private repositories:

| Secret / var | Purpose |
| --- | --- |
| `MOODLE_CI_APP_ID` | Numeric GitHub App ID (secret or variable) |
| `MOODLE_CI_APP_PRIVATE_KEY` | App private key (**secret only**) |

Install the App on the org (`inputs.org` / `MOODLE_ORG` / repository owner) with at least **Contents: Read** on every private dependency and private Moodle fork CI must clone. Keep **Issues / Pull requests / Statuses** write if you rely on PR command comments or on-demand Behat statuses.

| Checkout target | App token required? |
| --- | --- |
| `moodle/moodle` (public) | No — uses `GITHUB_TOKEN` only |
| Other public Moodle/plugin repos | No — probed as public, cloned unauthenticated |
| Same-org private fork (e.g. `praxisdigital/moodle_workplace_moxis`) | Yes — App must include that repo with Contents: Read |
| Private plugin dependencies | Yes — same App install with Contents: Read |

When no App token is available, the workflow probes each Moodle repository and dependency with `GITHUB_TOKEN` via the GitHub API:

- **200 + `private: false`** — public; continue without the App
- **200 + `private: true`** — private and visible; fail with an App-token required message
- **404** — either private without access **or** the `org/repo` does not exist (GitHub does not distinguish these); fail with a message covering both cases
- **403 / other** — fail with access or lookup guidance

The reusable workflow requests an installation token scoped to:

- the current plugin repository
- the matrix Moodle repository when it lives under the App org
- each dependency repository under the App org

If token creation fails, the listed repos are almost always missing from the App installation (selected-repo install mode). Grant access to the private Moodle repo explicitly — plugin deps alone are not enough.

Private Moodle checkout also verifies the configured ref (`moodle` / `MOODLE_*_STABLE`) exists before `actions/checkout`.

Caller workflows should use `secrets: inherit` so the reusable workflow receives these credentials when private access is needed. Jobs fail fast only when a checkout target is not publicly cloneable and the App token cannot be created.

When calling the root or modular actions directly, mint the token in the caller job and pass it as `PRIVATE_REPO_TOKEN`.

## Notes

- To verify resolver and PR-workflow parsing changes locally, run `npm ci --ignore-scripts` and `npm test`. The `#behat` setup job installs the locked YAML parser only when it needs to read a PR workflow.
- PHPUnit supports `mysqli`, `pgsql`, and `sqlsrv`.
- Behat supports `mysqli` and `pgsql`.
- Dependencies use `org/repo@ref` format.

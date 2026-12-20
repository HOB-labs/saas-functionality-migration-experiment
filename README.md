# SaaS functionality migration experiment

A source-pinned Java functionality migration harness with six native activities, bounded AI plans and patches, evidence records, local target validation and optional human decisions. This code-only release contains the harness, test fixtures, case criteria and benchmark manifests. It excludes API keys, historical provider profiles, benchmark checkouts and historical results.

## Install and test without credentials

Use Python 3.11 or 3.12 and Git. Live benchmark runs also need the matching JDK and build tools.

```bash
git clone https://github.com/HOB-labs/saas-functionality-migration-experiment.git
cd saas-functionality-migration-experiment
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.lock
python -m pip install -e .
python -m unittest discover -s tests -v
python run_experiment.py validate
```

The unit suite uses local fixture repositories and mocked provider responses. It tests the real harness, including review/retry paths, without calling a paid provider. `validate` checks structural controls and case input manifests; it is not an execution of benchmark migration. Run commands from this root directory.

## Prepare pinned benchmarks

```bash
bash scripts/clone-benchmarks.sh
```

The script clones upstream sources at exact commits and refuses to overwrite existing directories. Three projects are created in `workspaces/`; OFBiz is created at `$HOME/fmexp-benchmarks/ofbiz-framework` because its path must not contain spaces. Source code and third-party licences stay in those upstream checkouts; they are not vendored here.

| Benchmark selector | Required JDK | Default worktree |
|---|---:|---|
| `spring-petclinic` | 17 | `workspaces/spring-petclinic` |
| `jpetstore` | 21 | `workspaces/jpetstore-6` |
| `shopizer` | 11 | `workspaces/shopizer` |
| `apache-ofbiz` | 17 | `$HOME/fmexp-benchmarks/ofbiz-framework` |

Select the matching `JAVA_HOME`. On macOS, for example:

```bash
export JAVA_HOME="$(/usr/libexec/java_home -v 17)"
python run_experiment.py environment-check \
  --benchmark spring-petclinic --worktree workspaces/spring-petclinic
```

On other platforms, use the equivalent installed JDK path. Maven/Gradle wrappers download dependencies. If OFBiz needs a managed Gradle, set `FMEXP_GRADLE_BIN`. Do not change benchmark commits silently.

## Configure a live provider

```bash
python run_experiment.py provider use --profile openai
```

Export your own `OPENAI_API_KEY` before running. For Gemini use `--profile gemini` and `GEMINI_API_KEY`. `.env.example` contains empty variable templates; keep any populated `.env` private. The harness can read an ignored root `.env`; environment variables are preferred. `OPENAI_API_BASE` is optional for compatible endpoints.

Review `config/provider.json` after selecting a profile and set an available model identifier for your account. `provider use` writes a local configuration/profile; it is not vendor-version authentication. Do not redistribute user-specific profile archives. Connection testing below makes a real provider request and can incur a charge:

```bash
python run_experiment.py provider test
```

## Execute paired conditions

After environment preflight succeeds and your provider is configured:

```bash
python run_experiment.py execute \
  --benchmark spring-petclinic --condition AI_ONLY \
  --replicate 1 --seed 2026 --worktree workspaces/spring-petclinic
python run_experiment.py execute \
  --benchmark spring-petclinic --condition AI_HITL \
  --replicate 1 --seed 2026 --worktree workspaces/spring-petclinic
```

A benchmark selection runs its three registered cases. Repeat with the other benchmark selectors and matching JDKs. Keep benchmark, case, replicate, seed, provider, source revision and prompt/configuration fixed for comparisons. Live requests send bounded source excerpts to the provider; use only sources you are permitted to share.

AI_HITL launches a local review UI when a decision is required. To open it manually:

```bash
python run_experiment.py review serve
```

Use the reviewer role `migration-reviewer`, a pseudonymous reviewer ID and a rationale. Actions are APPROVE, RETRY, REWORK or REJECT. Approval binds to the exact plan. Review identifiers and rationales are stored in your new output and should be checked for personal information before sharing.

## Activities and budgets

The native activities are `discover_and_assess`, `recover_and_plan`, `prepare`, `transform_and_integrate`, `verify` and `release_observe_improve`. Transformation applies a source-scoped diff only to a run-owned detached clone. The policy bounds provider transport attempts, structured-plan replacements, diff corrections and case review retries. See `config/experiment.json` for the exact settings: provider transport attempts 3; plan replacements 2; diff corrections 2; case retries capped at 5.

Failed-verification retry can resume verification on an existing target. Do not assume that a retry applies a later code repair. Native COMPLETED is distinct from the strict all-activities/all-assurances indicator. Missing contract, regression or release-readiness commands are recorded as NOT_MEASURED, not duplicated as functional-test passes. Release activity is a local simulation/check, not cloud deployment authority.

## Generated outputs and troubleshooting

New runs write ignored `results/` and run-owned targets. Preserve event chains and run manifests for resumption. Inspect a run with `python run_experiment.py status --run-id <id>`; generate current-run metrics with `metrics --run-id <id>` or aggregate your own runs with `aggregate`.

A BLOCKED result can reflect wrong JDK, missing wrappers, a changed source pin or missing files; inspect `environment-check` before contacting the provider. A missing API key or malformed model response is an execution/setup error, not a successful migration. Keep the original fixture tests for regression checks. Provider names/model strings and reviewer-shaped records alone do not establish an independent validation or causal HITL effect.

Case files in `ground_truth/` are supplied oracle/selection inputs, not empirical results or proof of independent reviewer validation. Review their suitability for your study before using them. See [SECURITY.md](SECURITY.md) and [THIRD_PARTY.md](THIRD_PARTY.md).

## Licence

Experiment code is released under the [MIT licence](LICENSE). Third-party dependencies, downloaded benchmarks, datasets and model weights retain their respective licences and terms; this grant does not relicense them.

# Functionality Migration stage-plan contract

Return one JSON object only. It must contain `stage`, `decision`, `confidence`, `rationale`, `evidence`, `changed_paths`, and `patch`.

- `stage` must equal the requested lifecycle stage.
- `decision` must be `PROCEED`, `BLOCK`, or `REWORK`.
- `confidence` is a number from 0 to 1.
- `evidence` is a list of objects with `id`, `claim_type`, `claim`, `source`, and `trace_links`.
- Every evidence item must contain at least one non-empty `trace_links` entry. Each link must identify a source locator, ground-truth rule/API, command/test record, patch, or prior evidence object. Do not submit `trace_links: []`.
- The evidence list must contain at least one item whose `claim_type` is exactly the canonical label for the requested stage: `discover_and_assess` → `source_analysis`; `recover_and_plan` → `recovered_rule`; `prepare` → `traceability`; `transform_and_integrate` → `transformation_scope`; `verify` → `verification_plan`; `release_observe_improve` → `release_plan`. Do not substitute synonyms or new labels.
- For `transform_and_integrate`, a `PROCEED` plan must provide a non-empty unified diff that changes only `source_paths_in_scope`. The diff must have matching `--- a/path` and `+++ b/path` headers and at least one `@@` hunk. Otherwise return `BLOCK` or `REWORK`.
- For all other stages, `patch` is an empty string and `changed_paths` is an empty list.
- Do not invent a successful build, test, production deployment, or unavailable source evidence.

# tests/verification

`verify_template.py` is copied to `tests/verification/<slug>/verify_<target_slug>.py` for each input or output being proven. The `verify_` prefix marks **parallel-run verification**: it proves an automated result matches the Excel original, then is signed off and archived. Scripts compare locally, write to the period's `validation/` folder, and print a capped, masked payload for Flow. Link each script as a `code` link on its verification node.

Permanent reconciliation and integrity checks (accounting checks, the stale-mapping check) are `check_` scripts under `src/<slug>/`, built from `tools/checks/check_template.py`.

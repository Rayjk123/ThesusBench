"""`theseus validate-pack` (task V2): references pass, mutants are caught, 3x flake check.

* `judge`  - pure checks over results files (no Docker), unit-tested in tests/validate.
* `runner` - drives Docker through the orchestrator's `Steps` and the grader runner.
* `report` - JSON + text report.
"""

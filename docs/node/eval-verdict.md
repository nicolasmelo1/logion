# Eval verdict

The CLI exit code and the result verdict answer different questions.
`eval run` exits `0` when execution and grading completed, `2` when the
contract is rejected before execution, and `1` when execution fails.
A completed run can carry `outcome: failed` and still exit `0`; read
`result.outcome` rather than treating the process status as the verdict.

The golden contract with its expected value changed from `1` to `0` is
the control: the subject digest stays stable, the contract digest
changes, and the verdict flips from `passed` to `failed`. Flipping the
expected verdict in the test makes the test fail.

The reference executor rejects these unsupported shapes before running
the subject:

- more than one `execute_subject` step;
- more than one declared output;
- an assertion that reads the `duration_ms` placeholder;
- an empty assertion list;
- a metric id/kind mismatch, such as `cases_passed` declared as
  `cost_usd`.

That rejection returns `failure: eval_contract_unsupported` with exit
`2`. An invalid entrypoint still fails at execution with exit `1` and
`failure: eval_execution_failed`.

An assertion over an observed output field must find that field: a
missing field is an error rather than an implicit `None`, while a field
that is explicitly present as JSON `null` remains a valid observed
value. For the `cases_passed` metric, `normalized` and `expected.input`
must both be objects; a malformed or absent expected structure is an
error, not a phantom zero. Assertions over fields that actually exist,
and over declared metrics, continue to work. A deliberately wrong subject
therefore ends in `outcome: failed` and can never become a pass through
an empty assertion list, a missing observation, a malformed expected
shape, or a relabelled metric kind.

Tests assert on `ok`, the failure name, and the absence of a result, so
any JSON printed by the CLI is not mistaken for success.

The demo runs `LocalTestBackend` from a clean offline checkout. It shows
the contract, normalization, and verdict discipline on synthetic data.
It does not prove the Docker sandbox path, coordinator leasing, a real
agent's behavior, or the quality of any third-party skill.

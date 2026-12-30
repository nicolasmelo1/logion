# Eval contract

An eval contract is the versioned description of one measurement: the
subject, fixtures, steps, metrics, assertions, budgets, outputs, and
determinism class. The library validates it before any execution, and
its JSON form is hashed into a `contract_digest`.

The reference contract is
`packages/eval-contract/tests/fixtures/golden_contract.json`. It declares
one `execute_subject` step with entrypoint `normalize`, the `cases_passed`
metric, and the `duration_ms` metric without asserting on it.

Run it from the public repository root after installing the checkout:

```bash
F=packages/eval-contract/tests/fixtures
python -m logion_runner.cli eval validate "$F/golden_contract.json"
python -m logion_runner.cli eval run "$F/golden_contract.json" \
  --subject "$F/normalize_input.json"
```

The reference runner executes this contract through `LocalTestBackend`,
a plain subprocess with an environment allowlist. It is a development
and deterministic-test path, not an isolation boundary. The separate
Docker backend covers the pinned-image, dropped-capability, read-only
sandbox path; it is not part of this demo.

The executor supports exactly one `execute_subject` step and exactly
one declared output. A contract declaring more is rejected before
execution instead of silently selecting the first entry. It also
requires at least one assertion, and supports these metric id/kind
pairs explicitly: `cases_passed`/`count` and `duration_ms`/`duration_ms`
(the latter a placeholder). Any other metric id or mismatched kind is
rejected before execution.

The versioned offline demo is `examples/eval-contract-demo.sh`:

```bash
bash examples/eval-contract-demo.sh
```

It uses only tracked fixtures, writes into a fresh temporary directory
(or the output directory you pass), and requires no pre-generated
artifacts. See [eval-normalization.md](eval-normalization.md) for the
result document and [eval-verdict.md](eval-verdict.md) for how verdicts
and rejections are reported.

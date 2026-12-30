# Eval normalization

Normalization turns an execution into a validated result document with
canonical digests. The result records `contract_digest`,
`subject_digest`, the closed environment fields and digest, the
assertion vector, typed metrics, `outcome`, artifacts, resource usage,
and limitations.

Two executions of a deterministic golden contract must produce the same
result document byte for byte. The digest is stable across key order and
includes the assertion outcomes and metric values.

`wall_ms` is measured separately for the CLI envelope and never enters
the result document. A test runs the same contract under two simulated
clocks and requires identical results with different `wall_ms` values,
so wall time cannot masquerade as a deterministic metric.

The `duration_ms` metric is a compatibility placeholder whose value is
`0`. It is not a measurement. The result's `limitations` field says so,
and any assertion that reads `duration_ms` is rejected before execution.
A contract that only declares the metric still runs, so the golden
contract remains valid.

The demo uses `LocalTestBackend`, which runs the payload as a local
subprocess. Docker coverage lives in the container backend and is not
exercised here. Neither path proves behavior of a real third-party agent
or skill: the demo grades a synthetic normalize input through a
reference contract, not live agent work.

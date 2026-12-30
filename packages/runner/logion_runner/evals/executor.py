"""Execute an eval contract's subject and grade the observed outputs.

The execution reuses the runner's own sandbox backends: the subject
runs exactly the way a coordinator-leased job would run, and the
evaluator grades what the subject actually produced — never what it
intended. A contract step whose action has no executor fails closed
before any lease exists.
"""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from logion_eval_contract import (
    EvalContract,
    JsonObject,
    JsonValue,
    ResultEnvironment,
    canonicalize_text,
)
from logion_eval_contract.models import AssertionOutcome, MetricValue

from logion_runner.evals import (
    ResolvedEvalJob,
    normalize_outcome,
    resolve_eval_job,
)
from logion_runner.sandbox.backends import (
    ExecutionResult,
    LocalTestBackend,
)


class EvalExecutionError(RuntimeError):
    """The contract declares work no executor can perform."""


class EvalContractUnsupported(EvalExecutionError):
    """The contract asks for an execution shape this executor lacks."""


#: Job type the payload process executes for the reference subject.
EVAL_SUBJECT_JOB_TYPE = "eval_normalize"

#: Contract actions this executor knows. Anything else fails closed.
SUPPORTED_ACTIONS = ("execute_subject",)

#: Metric that only carries a placeholder value for schema compatibility.
PLACEHOLDER_METRIC_ID = "duration_ms"

#: Metric ids the reference executor supports, and the only kind each
#: may declare. A mismatch would publish one quantity under another
#: quantity's name.
SUPPORTED_METRIC_KINDS = {
    "cases_passed": "count",
    PLACEHOLDER_METRIC_ID: "duration_ms",
}


@dataclass(frozen=True)
class GradedOutcome:
    """The graded, normalized result of one contract execution."""

    result_document: JsonObject
    assertion_outcomes: dict[str, bool]
    wall_ms: int


class SubjectRunner(Protocol):
    """The sandbox surface the executor needs."""

    def execute(
        self, lease: object, payload: JsonObject, *, on_heartbeat=None
    ) -> ExecutionResult: ...


def _unsupported_step(contract: EvalContract) -> str | None:
    for step in contract.steps:
        if step.action not in SUPPORTED_ACTIONS:
            return step.action
    return None


def _validate_metric_kinds(contract: EvalContract) -> None:
    for metric in contract.metrics:
        expected_kind = SUPPORTED_METRIC_KINDS.get(metric.id)
        if expected_kind is None:
            raise EvalContractUnsupported(
                f"no evaluator for metric {metric.id!r}"
            )
        if metric.kind != expected_kind:
            raise EvalContractUnsupported(
                f"metric {metric.id!r} requires kind {expected_kind!r},"
                f" got {metric.kind!r}"
            )


def _validate_assertion_targets(contract: EvalContract) -> None:
    if not contract.assertions:
        raise EvalContractUnsupported(
            "contract declares no assertions to grade"
        )
    declared = {metric.id: metric for metric in contract.metrics}
    for assertion in contract.assertions:
        declared_metric = declared.get(assertion.metric)
        duration = assertion.metric == PLACEHOLDER_METRIC_ID or (
            declared_metric is not None
            and declared_metric.kind == "duration_ms"
        )
        if duration:
            raise EvalContractUnsupported(
                f"assertion {assertion.id!r} targets metric"
                f" {assertion.metric!r}: duration_ms is a placeholder,"
                " not a supported measurement"
            )


def _validate_execution_support(contract: EvalContract) -> None:
    """Reject contract shapes the reference executor must not approximate."""
    unsupported = _unsupported_step(contract)
    if unsupported is not None:
        raise EvalContractUnsupported(
            f"no executor for contract step action {unsupported!r}"
        )
    if len(contract.steps) != 1:
        raise EvalContractUnsupported(
            "reference executor supports exactly one execute_subject step,"
            f" got {len(contract.steps)}"
        )
    if len(contract.outputs) != 1:
        raise EvalContractUnsupported(
            "reference executor supports exactly one declared output,"
            f" got {len(contract.outputs)}"
        )
    _validate_metric_kinds(contract)
    _validate_assertion_targets(contract)


def _limits_for(contract: EvalContract) -> dict[str, int]:
    """The sandbox limits the contract's budgets pin."""
    limits = {
        "wall_seconds": 30,
        "memory_bytes": 536870912,
        "output_bytes": 1048576,
        "log_bytes": 65536,
    }
    for budget in contract.budgets:
        if budget.kind in limits:
            limits[budget.kind] = int(budget.max_value)
    return limits


def _string_holds(operator: str, expected: str, observed: str) -> bool:
    if operator == "contains":
        return expected in observed
    if operator == "matches":
        return re.search(expected, observed) is not None
    raise ValueError(
        f"operator {operator!r} not applicable to the observation"
    )


def _ordered_holds(operator: str, expected: float, observed: float) -> bool:
    if operator == "lt":
        return observed < expected
    if operator == "lte":
        return observed <= expected
    if operator == "gt":
        return observed > expected
    return observed >= expected


def _assertion_holds(
    operator: str, expected: object, observed: object
) -> bool:
    if operator == "eq":
        return observed == expected
    if operator == "ne":
        return observed != expected
    if isinstance(observed, str) and isinstance(expected, str):
        return _string_holds(operator, expected, observed)
    if (
        operator in ("lt", "lte", "gt", "gte")
        and not isinstance(observed, bool)
        and not isinstance(expected, bool)
        and isinstance(observed, (int, float))
        and isinstance(expected, (int, float))
    ):
        return _ordered_holds(operator, expected, observed)
    raise ValueError(
        f"operator {operator!r} not applicable to the observation"
    )


def _scalarize(observed: object) -> str | int | float | bool | None:
    if isinstance(observed, (str, int, float, bool)) or observed is None:
        return observed
    return canonicalize_text(cast(JsonValue, observed))


def _metric_observation(
    metric_id: str,
    observed_document: JsonObject,
) -> int:
    """The observed value for one contract metric definition.

    Timing deliberately stays out: a metric that reads the wall clock
    would break the byte-identical property the determinism gate
    asserts.
    """
    if metric_id == "cases_passed":
        if (
            "normalized" not in observed_document
            or "expected" not in observed_document
        ):
            raise EvalExecutionError(
                "missing observation for metric 'cases_passed':"
                " output lacks normalized or expected"
            )
        normalized = observed_document.get("normalized")
        if not isinstance(normalized, dict):
            raise EvalExecutionError(
                "invalid observation for metric 'cases_passed':"
                " normalized must be an object"
            )
        expected = observed_document.get("expected")
        if not isinstance(expected, dict) or "input" not in expected:
            raise EvalExecutionError(
                "invalid observation for metric 'cases_passed':"
                " expected must be an object with an input field"
            )
        expected_input = expected.get("input")
        if not isinstance(expected_input, dict):
            raise EvalExecutionError(
                "invalid observation for metric 'cases_passed':"
                " expected.input must be an object"
            )
        return int(normalized == expected_input)
    if metric_id == PLACEHOLDER_METRIC_ID:
        # Compatibility placeholder only, not a measurement. Assertions on
        # it are rejected before execution; wall_ms stays outside the
        # deterministic result.
        return 0
    # Timing is NOT part of the normalized result: it is not a function
    # of (contract, subject, output), so including it would break the
    # byte-identical property the determinism gate asserts. Wall time
    # lives in the 15.15 receipt envelope instead.
    raise EvalExecutionError(f"no evaluator for metric {metric_id!r}")


def _json_object(raw: bytes, where: str) -> JsonObject:
    """Decode one UTF-8 JSON object as a structured execution error."""
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvalExecutionError(
            f"{where} is not valid UTF-8 JSON: {exc}"
        ) from exc
    if not isinstance(value, dict):
        raise EvalExecutionError(f"{where} must be a JSON object")
    return value


def execute_eval_contract(
    contract: EvalContract,
    subject_bytes: bytes,
    *,
    harness_id: str,
    harness_version: str,
    model_id: str,
    model_version: str,
    contract_dir: str | Path | None = None,
) -> GradedOutcome:
    """Run every step, grade the outputs, normalize the result.

    The subject's bytes are hashed exactly as a lease would bind them
    (``subject_digest_for``), the declared step executes inside the
    local-test sandbox backend, and the graded outcome is normalized by
    the adapter so the published result is byte-identical to what a
    coordinator-leased run would publish.
    """
    _validate_execution_support(contract)

    job = resolve_eval_job(contract, subject_bytes, contract_dir=contract_dir)

    subject_document = _json_object(subject_bytes, "subject")
    output_path = contract.outputs[0].path if contract.outputs else None
    if output_path is None:
        raise EvalExecutionError("contract declares no outputs to grade")
    payload: JsonObject = {
        "job_type": EVAL_SUBJECT_JOB_TYPE,
        "entrypoint": (
            contract.steps[0].params.get("entrypoint")
            if contract.steps
            else "normalize"
        ),
        "subject": {
            "input": subject_document.get("input"),
            "expected": subject_document.get("expected"),
        },
        "output_path": output_path,
    }

    limits = _limits_for(contract)
    from logion_runner.job import JobLimits, Lease

    lease = Lease(
        job_id=f"eval-{job.idempotency_key}",
        attempt=1,
        job_type=EVAL_SUBJECT_JOB_TYPE,
        contract_digest=job.contract_digest,
        sandbox_profile=dict(job.sandbox_profile),
        sandbox_profile_digest=job.sandbox_profile_digest,
        resource_id="local",
        resource_version_id="local",
        resource_digest=job.subject_digest,
        required_capabilities=[],
        input_digests=job.input_digests,
        limits=JobLimits(
            wall_seconds=limits["wall_seconds"],
            memory_bytes=limits["memory_bytes"],
            output_bytes=limits["output_bytes"],
            log_bytes=limits["log_bytes"],
        ),
        artifacts=[],
        idempotency_key=job.idempotency_key,
        lease_expires_at="",
    )

    started = time.monotonic()
    backend = LocalTestBackend(python_executable=sys.executable)
    execution = backend.execute(lease, payload)
    wall_ms = int((time.monotonic() - started) * 1000)

    if execution.status == "timed_out":
        raise EvalExecutionError(
            "subject execution exceeded the contract's wall budget"
        )
    if execution.status != "succeeded":
        raise EvalExecutionError(
            "subject execution failed:"
            f" exit={execution.exit_code} stderr={execution.stderr[:200]}"
        )

    return _grade(
        contract,
        job,
        execution,
        wall_ms,
        ResultEnvironment(
            harness_id=harness_id,
            harness_version=harness_version,
            model_id=model_id,
            model_version=model_version,
        ),
    )


def _observed_for_assertion(
    assertion_id: str,
    metric_id: str,
    metrics_by_id: dict[str, MetricValue],
    observed_document: JsonObject,
) -> object:
    if metric_id in metrics_by_id:
        return metrics_by_id[metric_id].value
    if metric_id not in observed_document:
        raise EvalExecutionError(
            f"missing observation for assertion {assertion_id!r}:"
            f" output has no field {metric_id!r}"
        )
    return _scalarize(observed_document[metric_id])


def _limitations_for(contract: EvalContract) -> str:
    """State the known limit of the deterministic result document."""
    if any(
        metric.id == PLACEHOLDER_METRIC_ID or metric.kind == "duration_ms"
        for metric in contract.metrics
    ):
        return (
            "duration_ms metric is a placeholder (0), not a measurement;"
            " wall_ms is reported separately"
        )
    return "no known limitations"


def _grade(
    contract: EvalContract,
    job: ResolvedEvalJob,
    execution: ExecutionResult,
    wall_ms: int,
    environment: ResultEnvironment,
) -> GradedOutcome:
    """Grade observed outputs against the contract's assertions."""
    output_path = contract.outputs[0].path if contract.outputs else None
    if output_path is None:
        raise EvalExecutionError("contract declares no outputs to grade")
    raw = execution.output_files.get(output_path)
    if raw is None:
        raise EvalExecutionError(
            f"subject produced no output at {output_path!r}"
        )
    observed_document = _json_object(raw, f"output {output_path!r}")

    metrics_by_id = {
        metric.id: MetricValue(
            id=metric.id,
            kind=metric.kind,
            direction=metric.direction,
            value=_metric_observation(metric.id, observed_document),
        )
        for metric in contract.metrics
    }

    outcomes: list[AssertionOutcome] = []
    for assertion in contract.assertions:
        observed = _observed_for_assertion(
            assertion.id,
            assertion.metric,
            metrics_by_id,
            observed_document,
        )
        try:
            holds = _assertion_holds(
                assertion.operator, assertion.expected, observed
            )
        except (ValueError, re.error) as exc:
            raise EvalExecutionError(
                f"cannot evaluate assertion {assertion.id!r}: {exc}"
            ) from exc
        outcomes.append(
            AssertionOutcome(
                id=assertion.id,
                operator=assertion.operator,
                passed=holds,
                actual=_scalarize(observed),
            )
        )

    outcome = "passed" if all(o.passed for o in outcomes) else "failed"
    result = normalize_outcome(
        contract,
        job.subject_digest,
        environment,
        tuple(outcomes),
        tuple(metrics_by_id.values()),
        outcome,
        {
            output.name: output.path
            for output in contract.outputs
            if output.path in execution.output_files
        },
        {},
        _limitations_for(contract),
    )
    return GradedOutcome(
        result_document=result.to_json(),
        assertion_outcomes={o.id: o.passed for o in outcomes},
        wall_ms=wall_ms,
    )

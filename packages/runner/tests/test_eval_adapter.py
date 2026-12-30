"""Step 2 done-when: deterministic runs normalize identically; compare
refuses cross-pair comparisons with exit 3."""

from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from logion_eval_contract import (
    parse_contract_file,
    parse_result_document,
    result_digest,
)
from logion_eval_contract.normalize import pair_key

from logion_runner.evals import resolve_eval_job

FIXTURES = (
    Path(__file__).resolve().parents[2]
    / "eval-contract"
    / "tests"
    / "fixtures"
)

ENVIRONMENT = {
    "harness_id": "logion-runner",
    "harness_version": "0.1.0",
    "model_id": "reference-subject",
    "model_version": "1.0.0",
}


def _normalized_result(subject_digest: str, contract_digest: str) -> dict:
    from logion_eval_contract import environment_digest_from

    return {
        "contract_digest": contract_digest,
        "subject_digest": subject_digest,
        "environment": ENVIRONMENT,
        "environment_digest": environment_digest_from(**ENVIRONMENT),
        "assertion_vector": [
            {
                "id": "output_matches_golden",
                "operator": "eq",
                "passed": True,
                "actual": 1,
            }
        ],
        "metrics": [
            {
                "id": "cases_passed",
                "kind": "count",
                "direction": "higher_is_better",
                "value": 1,
            },
            {
                "id": "duration_ms",
                "kind": "duration_ms",
                "direction": "lower_is_better",
                "value": 3,
            },
        ],
        "outcome": "passed",
        "artifacts": {"result": "outputs/result.json"},
        "resource_usage": {"wall_ms": 12},
        "limitations": "no known limitations",
        "contract_standing": "unreviewed",
    }


def test_two_executions_normalize_identically() -> None:
    """Two REAL executions of the deterministic golden contract.

    The subject runs through the executor's sandbox backend twice; the
    gate (api.eval_result_digest_stable) is about executions, not
    parses of one literal.
    """
    from logion_runner.evals.executor import execute_eval_contract

    contract = parse_contract_file(FIXTURES / "golden_contract.yaml")
    subject = (FIXTURES / "normalize_input.json").read_bytes()

    first = execute_eval_contract(
        contract,
        subject,
        harness_id="logion-node",
        harness_version="0.1.0",
        model_id="reference-subject",
        model_version="1.0.0",
        contract_dir=str(FIXTURES),
    )
    second = execute_eval_contract(
        contract,
        subject,
        harness_id="logion-node",
        harness_version="0.1.0",
        model_id="reference-subject",
        model_version="1.0.0",
        contract_dir=str(FIXTURES),
    )

    assert first.result_document["outcome"] == "passed"
    assert second.result_document["outcome"] == "passed"
    assert result_digest(
        parse_result_document(first.result_document)
    ) == result_digest(parse_result_document(second.result_document))
    assert first.result_document == second.result_document


def test_result_digest_is_stable_across_key_order() -> None:
    contract = parse_contract_file(FIXTURES / "golden_contract.yaml")
    subject = (FIXTURES / "normalize_input.json").read_bytes()
    job = resolve_eval_job(contract, subject)
    payload = _normalized_result(job.subject_digest, job.contract_digest)
    reordered = parse_result_document(
        json.loads(json.dumps(payload, sort_keys=False))
    )
    flipped = parse_result_document(
        json.loads(
            json.dumps(dict(reversed(list(payload.items()))), sort_keys=False)
        )
    )
    assert result_digest(reordered) == result_digest(flipped)


def test_pair_key_distinguishes_cross_pair() -> None:
    contract = parse_contract_file(FIXTURES / "golden_contract.yaml")
    subject = (FIXTURES / "normalize_input.json").read_bytes()
    job = resolve_eval_job(contract, subject)
    base = _normalized_result(job.subject_digest, job.contract_digest)
    other_env = {
        **ENVIRONMENT,
        "harness_version": "0.2.0",
    }
    from logion_eval_contract import environment_digest_from

    candidate = {
        **base,
        "environment": other_env,
        "environment_digest": environment_digest_from(**other_env),
    }
    base_result = parse_result_document(base)
    candidate_result = parse_result_document(candidate)
    assert pair_key(base_result) != pair_key(candidate_result)


def test_executor_honors_all_sandbox_budgets() -> None:
    from logion_eval_contract import parse_contract_document

    from logion_runner.evals.executor import _limits_for

    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    document["budgets"] = [
        {"kind": "wall_seconds", "max_value": 1},
        {"kind": "memory_bytes", "max_value": 2},
        {"kind": "output_bytes", "max_value": 3},
        {"kind": "log_bytes", "max_value": 4},
    ]
    contract = parse_contract_document(document)

    assert _limits_for(contract) == {
        "wall_seconds": 1,
        "memory_bytes": 2,
        "output_bytes": 3,
        "log_bytes": 4,
    }


@pytest.mark.parametrize("raw", [b"not json", b"[]", b"\xff"])
def test_executor_rejects_invalid_json_objects(raw: bytes) -> None:
    from logion_runner.evals.executor import EvalExecutionError, _json_object

    with pytest.raises(EvalExecutionError):
        _json_object(raw, "subject")


def test_executor_honors_declared_output_path_and_artifact_name() -> None:
    from logion_eval_contract import parse_contract_document

    from logion_runner.evals.executor import execute_eval_contract

    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    document["outputs"] = [{"name": "graded", "path": "custom/result.json"}]
    contract = parse_contract_document(document)
    outcome = execute_eval_contract(
        contract,
        (FIXTURES / "normalize_input.json").read_bytes(),
        harness_id="logion-node",
        harness_version="0.1.0",
        model_id="reference-subject",
        model_version="1.0.0",
        contract_dir=FIXTURES,
    )

    assert outcome.result_document["artifacts"] == {
        "graded": "custom/result.json"
    }


def test_executor_rejects_unknown_metric() -> None:
    from logion_eval_contract import parse_contract_document

    from logion_runner.evals.executor import (
        EvalExecutionError,
        execute_eval_contract,
    )

    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    document["metrics"][0]["id"] = "unknown_metric"
    document["assertions"][0]["metric"] = "unknown_metric"
    contract = parse_contract_document(document)

    with pytest.raises(EvalExecutionError, match="no evaluator"):
        execute_eval_contract(
            contract,
            (FIXTURES / "normalize_input.json").read_bytes(),
            harness_id="logion-node",
            harness_version="0.1.0",
            model_id="reference-subject",
            model_version="1.0.0",
            contract_dir=FIXTURES,
        )


def test_resource_execution_fails_closed_until_bytes_are_available() -> None:
    from argparse import Namespace

    from logion_runner.evals.cli import _subject_bytes

    with pytest.raises(OSError, match="resource content retrieval"):
        _subject_bytes(Namespace(resource="resource/id", subject=None))


def test_reference_subject_casefolds_email_values(tmp_path: Path) -> None:
    from logion_runner.job_payload import _run_eval_normalize

    payload = {
        "entrypoint": "normalize",
        "subject": {"input": {"email": " STRAßE@EXAMPLE.DE "}},
        "output_path": "custom/result.json",
    }

    assert _run_eval_normalize(payload, tmp_path) == 0
    result = json.loads((tmp_path / "custom/result.json").read_text())
    assert result["normalized"]["email"] == "strasse@example.de"


def test_cli_compare_exit_three(tmp_path: Path) -> None:
    contract = parse_contract_file(FIXTURES / "golden_contract.yaml")
    subject = (FIXTURES / "normalize_input.json").read_bytes()
    job = resolve_eval_job(contract, subject)
    base = _normalized_result(job.subject_digest, job.contract_digest)
    other_env = {**ENVIRONMENT, "model_id": "other-model"}
    from logion_eval_contract import environment_digest_from

    candidate = {
        **base,
        "environment": other_env,
        "environment_digest": environment_digest_from(**other_env),
    }
    base_path = tmp_path / "base.json"
    candidate_path = tmp_path / "candidate.json"
    base_path.write_text(json.dumps(base))
    candidate_path.write_text(json.dumps(candidate))
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "logion_runner.cli",
            "eval",
            "compare",
            str(base_path),
            str(candidate_path),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 3
    payload = json.loads(proc.stdout)
    assert payload["failure"] == "eval_compare_refused"


def test_unsupported_requirement_rejects_before_execution() -> None:
    from logion_eval_contract import EvalRequirementUnsupported

    contract = parse_contract_file(FIXTURES / "golden_contract.yaml")
    subject = (FIXTURES / "normalize_input.json").read_bytes()
    mutated = parse_contract_file(FIXTURES / "golden_contract.yaml")
    object.__setattr__(
        mutated,
        "runtime_requirements",
        (
            type(contract.runtime_requirements[0])(
                kind="network", value="full"
            ),
        ),
    )
    with pytest.raises(EvalRequirementUnsupported):
        resolve_eval_job(mutated, subject)
    # The untouched contract resolves — proof the rejection came from the
    # requirement, not the fixture.
    assert resolve_eval_job(contract, subject).job_type == "eval"


def _run_eval_cli(
    contract_path: Path, subject_path: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "logion_runner.cli",
            "eval",
            "run",
            str(contract_path),
            "--subject",
            str(subject_path),
        ],
        capture_output=True,
        text=True,
    )


def _write_contract_copy(document: dict, directory: Path, name: str) -> Path:
    directory.joinpath("normalize_input.json").write_bytes(
        (FIXTURES / "normalize_input.json").read_bytes()
    )
    path = directory / name
    path.write_text(json.dumps(document, indent=2) + "\n")
    return path


def _write_subject_contract(
    directory: Path,
    name: str,
    subject_document: dict,
    mutate,
) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    subject_bytes = json.dumps(subject_document, sort_keys=True).encode()
    subject_path = directory / "normalize_input.json"
    subject_path.write_bytes(subject_bytes)
    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    document["fixtures"][0]["digest"] = hashlib.sha256(
        subject_bytes
    ).hexdigest()
    mutate(document)
    contract_path = directory / name
    contract_path.write_text(json.dumps(document, indent=2) + "\n")
    return contract_path, subject_path


WRONG_SUBJECT = {
    "input": {"name": " Grace Hopper ", "email": "GRACE@NAVY.MIL"},
    "expected": {"input": {"name": "Wrong", "email": "wrong@example.com"}},
}


def test_golden_and_expected_flipped_control_verdicts(
    tmp_path: Path,
) -> None:
    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    control_document = copy.deepcopy(document)
    control_document["assertions"][0]["expected"] = 0
    control_contract = _write_contract_copy(
        control_document, tmp_path, "control_contract.json"
    )
    subject = FIXTURES / "normalize_input.json"
    subject_copy = tmp_path / "normalize_input.json"
    assert subject_copy.read_bytes() == subject.read_bytes()

    first = _run_eval_cli(FIXTURES / "golden_contract.json", subject)
    second = _run_eval_cli(FIXTURES / "golden_contract.json", subject)
    control = _run_eval_cli(control_contract, subject_copy)

    assert [first.returncode, second.returncode, control.returncode] == [
        0,
        0,
        0,
    ]
    first_payload = json.loads(first.stdout)
    second_payload = json.loads(second.stdout)
    control_payload = json.loads(control.stdout)
    assert first_payload["ok"] is True
    assert first_payload["result"]["outcome"] == "passed"
    assert second_payload["result"]["outcome"] == "passed"
    assert control_payload["ok"] is True
    assert control_payload["result"]["outcome"] == "failed"
    assert control_payload["assertion_outcomes"] == {
        "output_matches_golden": False
    }
    digest = first_payload["result"]["subject_digest"]
    assert digest == second_payload["result"]["subject_digest"]
    assert digest == control_payload["result"]["subject_digest"]
    assert (
        control_payload["result"]["contract_digest"]
        != first_payload["result"]["contract_digest"]
    )


def test_executor_rejects_multiple_steps_before_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from logion_eval_contract import parse_contract_document

    from logion_runner.evals import executor as executor_module
    from logion_runner.evals.executor import (
        EvalExecutionError,
        execute_eval_contract,
    )

    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    document["steps"].append({
        "id": "second_step",
        "action": "execute_subject",
        "params": {
            "entrypoint": "other",
            "input": "normalize_input.json",
        },
    })
    contract = parse_contract_document(document)

    def _must_not_execute(_self, *_args, **_kwargs):
        raise AssertionError("subject executed for unsupported multiplicity")

    monkeypatch.setattr(
        executor_module.LocalTestBackend,
        "execute",
        _must_not_execute,
    )
    with pytest.raises(EvalExecutionError, match="exactly one"):
        execute_eval_contract(
            contract,
            (FIXTURES / "normalize_input.json").read_bytes(),
            harness_id="logion-node",
            harness_version="0.1.0",
            model_id="reference-subject",
            model_version="1.0.0",
            contract_dir=FIXTURES,
        )


def test_executor_rejects_multiple_outputs_before_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from logion_eval_contract import parse_contract_document

    from logion_runner.evals import executor as executor_module
    from logion_runner.evals.executor import (
        EvalExecutionError,
        execute_eval_contract,
    )

    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    document["outputs"].append({
        "name": "second_output",
        "path": "outputs/second.json",
    })
    contract = parse_contract_document(document)

    def _must_not_execute(_self, *_args, **_kwargs):
        raise AssertionError("subject executed for unsupported outputs")

    monkeypatch.setattr(
        executor_module.LocalTestBackend,
        "execute",
        _must_not_execute,
    )
    with pytest.raises(EvalExecutionError, match="exactly one declared"):
        execute_eval_contract(
            contract,
            (FIXTURES / "normalize_input.json").read_bytes(),
            harness_id="logion-node",
            harness_version="0.1.0",
            model_id="reference-subject",
            model_version="1.0.0",
            contract_dir=FIXTURES,
        )


def test_executor_rejects_duration_assertion_before_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from logion_eval_contract import parse_contract_document

    from logion_runner.evals import executor as executor_module
    from logion_runner.evals.executor import (
        EvalExecutionError,
        execute_eval_contract,
    )

    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    document["assertions"].append({
        "id": "under_one_millisecond",
        "operator": "lte",
        "metric": "duration_ms",
        "expected": 1,
    })
    contract = parse_contract_document(document)

    def _must_not_execute(_self, *_args, **_kwargs):
        raise AssertionError("subject executed for placeholder assertion")

    monkeypatch.setattr(
        executor_module.LocalTestBackend,
        "execute",
        _must_not_execute,
    )
    with pytest.raises(EvalExecutionError, match="duration_ms"):
        execute_eval_contract(
            contract,
            (FIXTURES / "normalize_input.json").read_bytes(),
            harness_id="logion-node",
            harness_version="0.1.0",
            model_id="reference-subject",
            model_version="1.0.0",
            contract_dir=FIXTURES,
        )


def test_golden_metric_only_declaration_stays_compatible() -> None:
    from logion_runner.evals.executor import execute_eval_contract

    contract = parse_contract_file(FIXTURES / "golden_contract.json")
    outcome = execute_eval_contract(
        contract,
        (FIXTURES / "normalize_input.json").read_bytes(),
        harness_id="logion-node",
        harness_version="0.1.0",
        model_id="reference-subject",
        model_version="1.0.0",
        contract_dir=FIXTURES,
    )

    assert outcome.result_document["outcome"] == "passed"
    metrics = {
        metric["id"]: metric for metric in outcome.result_document["metrics"]
    }
    assert metrics["duration_ms"]["value"] == 0
    limitations = outcome.result_document["limitations"]
    assert "placeholder" in limitations


def test_wall_ms_stays_outside_deterministic_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from logion_runner.evals import executor as executor_module
    from logion_runner.evals.executor import execute_eval_contract

    clock_values = iter([100.0, 100.005, 5000.0, 5010.0])

    class _FakeTime:
        def monotonic(self) -> float:
            return next(clock_values)

    monkeypatch.setattr(executor_module, "time", _FakeTime())
    contract = parse_contract_file(FIXTURES / "golden_contract.json")
    subject = (FIXTURES / "normalize_input.json").read_bytes()
    first = execute_eval_contract(
        contract,
        subject,
        harness_id="logion-node",
        harness_version="0.1.0",
        model_id="reference-subject",
        model_version="1.0.0",
        contract_dir=FIXTURES,
    )
    second = execute_eval_contract(
        contract,
        subject,
        harness_id="logion-node",
        harness_version="0.1.0",
        model_id="reference-subject",
        model_version="1.0.0",
        contract_dir=FIXTURES,
    )

    assert first.wall_ms != second.wall_ms
    assert first.result_document == second.result_document
    assert "wall_ms" not in first.result_document
    assert first.result_document["resource_usage"] == {}


def test_invalid_entrypoint_still_fails(tmp_path: Path) -> None:
    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    document["steps"][0]["params"]["entrypoint"] = "other"
    contract_path = _write_contract_copy(
        document, tmp_path, "invalid_entrypoint.json"
    )

    proc = _run_eval_cli(contract_path, FIXTURES / "normalize_input.json")

    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["failure"] == "eval_execution_failed"
    assert "result" not in payload


def test_wrong_subject_never_passes_golden_contract(
    tmp_path: Path,
) -> None:
    contract_path, subject_path = _write_subject_contract(
        tmp_path / "wrong", "golden.json", WRONG_SUBJECT, lambda _doc: None
    )

    proc = _run_eval_cli(contract_path, subject_path)

    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["result"]["outcome"] == "failed"
    assert payload["assertion_outcomes"] == {"output_matches_golden": False}


def test_executor_rejects_empty_assertions_before_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from logion_eval_contract import parse_contract_document

    from logion_runner.evals import executor as executor_module
    from logion_runner.evals.executor import (
        EvalExecutionError,
        execute_eval_contract,
    )

    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    document["assertions"] = []
    contract = parse_contract_document(document)

    def _must_not_execute(_self, *_args, **_kwargs):
        raise AssertionError("subject executed with empty assertions")

    monkeypatch.setattr(
        executor_module.LocalTestBackend,
        "execute",
        _must_not_execute,
    )
    with pytest.raises(EvalExecutionError, match="no assertions"):
        execute_eval_contract(
            contract,
            (FIXTURES / "normalize_input.json").read_bytes(),
            harness_id="logion-node",
            harness_version="0.1.0",
            model_id="reference-subject",
            model_version="1.0.0",
            contract_dir=FIXTURES,
        )


def test_missing_observation_is_not_coerced_to_none(
    tmp_path: Path,
) -> None:
    from logion_eval_contract import parse_contract_file

    from logion_runner.evals.executor import (
        EvalExecutionError,
        execute_eval_contract,
    )

    def _remove_cases_metric(document: dict) -> None:
        document["metrics"] = [
            metric
            for metric in document["metrics"]
            if metric["id"] != "cases_passed"
        ]
        document["assertions"] = [
            {
                "id": "not_zero",
                "operator": "ne",
                "metric": "cases_passed",
                "expected": 0,
            }
        ]

    contract_path, _subject_path = _write_subject_contract(
        tmp_path / "missing",
        "missing.json",
        WRONG_SUBJECT,
        _remove_cases_metric,
    )
    contract = parse_contract_file(contract_path)

    with pytest.raises(EvalExecutionError, match="missing observation"):
        execute_eval_contract(
            contract,
            (tmp_path / "missing" / "normalize_input.json").read_bytes(),
            harness_id="logion-node",
            harness_version="0.1.0",
            model_id="reference-subject",
            model_version="1.0.0",
            contract_dir=contract_path.parent,
        )


def test_explicit_null_and_observed_field_assertions_still_work(
    tmp_path: Path,
) -> None:
    subject_document = {
        "input": {"name": " Grace Hopper ", "email": "GRACE@NAVY.MIL"}
    }

    def _observed_fields(document: dict) -> None:
        document["metrics"] = [
            metric
            for metric in document["metrics"]
            if metric["id"] != "cases_passed"
        ]
        document["assertions"] = [
            {
                "id": "normalized_contains",
                "operator": "contains",
                "metric": "normalized",
                "expected": "Grace Hopper",
            },
            {
                "id": "explicit_null",
                "operator": "eq",
                "metric": "expected",
                "expected": None,
            },
        ]

    contract_path, subject_path = _write_subject_contract(
        tmp_path / "observed",
        "observed.json",
        subject_document,
        _observed_fields,
    )

    proc = _run_eval_cli(contract_path, subject_path)

    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["result"]["outcome"] == "passed"
    assert payload["assertion_outcomes"] == {
        "normalized_contains": True,
        "explicit_null": True,
    }


def test_cases_passed_metric_requires_present_observations() -> None:
    from logion_runner.evals.executor import (
        EvalExecutionError,
        _metric_observation,
    )

    with pytest.raises(EvalExecutionError, match="missing observation"):
        _metric_observation("cases_passed", {})


@pytest.mark.parametrize(
    "subject_document",
    [
        {"input": {"name": " Grace Hopper ", "email": "GRACE@NAVY.MIL"}},
        {
            "input": {"name": " Grace Hopper ", "email": "GRACE@NAVY.MIL"},
            "expected": {},
        },
        {
            "input": {"name": " Grace Hopper ", "email": "GRACE@NAVY.MIL"},
            "expected": {"input": "not-an-object"},
        },
        {
            "input": {"name": " Grace Hopper ", "email": "GRACE@NAVY.MIL"},
            "expected": {"input": None},
        },
    ],
)
def test_cases_passed_requires_comparable_expected_structure(
    tmp_path: Path, subject_document: dict
) -> None:
    from logion_eval_contract import parse_contract_file

    from logion_runner.evals.executor import (
        EvalExecutionError,
        execute_eval_contract,
    )

    def _assert_zero_cases(document: dict) -> None:
        document["assertions"] = [
            {
                "id": "zero_cases",
                "operator": "eq",
                "metric": "cases_passed",
                "expected": 0,
            }
        ]

    contract_path, _subject_path = _write_subject_contract(
        tmp_path / "invalid_expected",
        "invalid_expected.json",
        subject_document,
        _assert_zero_cases,
    )
    contract = parse_contract_file(contract_path)

    with pytest.raises(EvalExecutionError, match="invalid observation"):
        execute_eval_contract(
            contract,
            (
                tmp_path / "invalid_expected" / "normalize_input.json"
            ).read_bytes(),
            harness_id="logion-node",
            harness_version="0.1.0",
            model_id="reference-subject",
            model_version="1.0.0",
            contract_dir=contract_path.parent,
        )


@pytest.mark.parametrize(
    ("metric_id", "bad_kind"),
    [("cases_passed", "cost_usd"), ("duration_ms", "count")],
)
def test_executor_rejects_metric_kind_mismatch_before_execution(
    monkeypatch: pytest.MonkeyPatch,
    metric_id: str,
    bad_kind: str,
) -> None:
    from logion_eval_contract import parse_contract_document

    from logion_runner.evals import executor as executor_module
    from logion_runner.evals.executor import (
        EvalExecutionError,
        execute_eval_contract,
    )

    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    for metric in document["metrics"]:
        if metric["id"] == metric_id:
            metric["kind"] = bad_kind
    contract = parse_contract_document(document)

    def _must_not_execute(_self, *_args, **_kwargs):
        raise AssertionError("subject executed with mismatched metric kind")

    monkeypatch.setattr(
        executor_module.LocalTestBackend,
        "execute",
        _must_not_execute,
    )
    with pytest.raises(EvalExecutionError, match="requires kind"):
        execute_eval_contract(
            contract,
            (FIXTURES / "normalize_input.json").read_bytes(),
            harness_id="logion-node",
            harness_version="0.1.0",
            model_id="reference-subject",
            model_version="1.0.0",
            contract_dir=FIXTURES,
        )


@pytest.mark.parametrize(
    "mutation",
    [
        "two_steps",
        "two_outputs",
        "duration_assertion",
        "empty_assertions",
        "metric_kind_mismatch",
    ],
)
def test_cli_rejects_unsupported_contract_unambiguously(
    tmp_path: Path, mutation: str
) -> None:
    document = json.loads((FIXTURES / "golden_contract.json").read_text())
    if mutation == "two_steps":
        document["steps"].append({
            "id": "second_step",
            "action": "execute_subject",
            "params": {
                "entrypoint": "other",
                "input": "normalize_input.json",
            },
        })
    elif mutation == "two_outputs":
        document["outputs"].append({
            "name": "second_output",
            "path": "outputs/second.json",
        })
    elif mutation == "duration_assertion":
        document["assertions"].append({
            "id": "under_one_millisecond",
            "operator": "lte",
            "metric": "duration_ms",
            "expected": 1,
        })
    elif mutation == "empty_assertions":
        document["assertions"] = []
    else:
        document["metrics"][0]["kind"] = "cost_usd"
    contract_path = _write_contract_copy(
        document, tmp_path, f"{mutation}.json"
    )

    proc = _run_eval_cli(contract_path, FIXTURES / "normalize_input.json")

    assert proc.returncode == 2
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload.get("executed") is not True
    assert payload["failure"] == "eval_contract_unsupported"
    assert "result" not in payload

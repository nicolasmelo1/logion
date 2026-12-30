#!/bin/bash
# Offline synthetic demo for the public eval contract, normalization and
# verdict path. Run from any checkout; all inputs come from tracked fixtures.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-}"
if [[ -z "$OUT" ]]; then
  OUT="$(mktemp -d "${TMPDIR:-/tmp}/logion-eval-demo.XXXXXX")"
  echo "Demo output: $OUT"
fi
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"

if [[ -n "${PYTHON:-}" ]]; then
  PY="$PYTHON"
elif [[ -x "$ROOT/.venv/bin/python" ]]; then
  PY="$ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
else
  echo "python3 or .venv/bin/python is required" >&2
  exit 1
fi
export DEMO_PY="$PY"

F="packages/eval-contract/tests/fixtures"
cd "$ROOT"
start=$("$PY" -c 'import time; print(time.monotonic())')

"$PY" -m logion_runner.cli eval run "$F/golden_contract.json" \
  --subject "$F/normalize_input.json" > "$OUT/run1.json"
"$PY" -m logion_runner.cli eval run "$F/golden_contract.json" \
  --subject "$F/normalize_input.json" > "$OUT/run2.json"

cp "$F/normalize_input.json" "$OUT/normalize_input.json"
cp "$F/golden_contract.json" "$OUT/control_contract.json"
"$PY" - "$ROOT" "$OUT" <<'PY'
import json, pathlib, sys
repo, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
orig = json.loads((repo / "packages/eval-contract/tests/fixtures/golden_contract.json").read_text())
doc = json.loads((out / "control_contract.json").read_text())
assert doc["assertions"][0]["expected"] == 1
doc["assertions"][0]["expected"] = 0
(out / "control_contract.json").write_text(json.dumps(doc, indent=2) + "\n")
expected = json.loads((repo / "packages/eval-contract/tests/fixtures/golden_contract.json").read_text())
expected["assertions"][0]["expected"] = 0
assert json.loads((out / "control_contract.json").read_text()) == expected
PY

"$PY" -m logion_runner.cli eval run "$OUT/control_contract.json" \
  --subject "$OUT/normalize_input.json" > "$OUT/control.json"

"$PY" - "$OUT" <<'PY'
import json, pathlib, sys
out = pathlib.Path(sys.argv[1])
r1 = json.loads((out / "run1.json").read_text())
r2 = json.loads((out / "run2.json").read_text())
c = json.loads((out / "control.json").read_text())
a, b, d = r1["result"], r2["result"], c["result"]
assert r1["ok"] is True and r1["executed"] is True
assert r2["ok"] is True and r2["executed"] is True
assert a["outcome"] == "passed" and b["outcome"] == "passed"
assert d["outcome"] == "failed"
assert a == b, "double-run result document differs"
assert a["subject_digest"] == b["subject_digest"] == d["subject_digest"]
assert a["contract_digest"] != d["contract_digest"]
assert "wall_ms" not in a
assert "placeholder" in a["limitations"]
print("Golden run 1: outcome=%s wall_ms=%s" % (a["outcome"], r1["wall_ms"]))
print("Golden run 2: outcome=%s wall_ms=%s" % (b["outcome"], r2["wall_ms"]))
print("Result documents identical: True")
print("Subject digest stable: True %s" % a["subject_digest"])
print("Control run: outcome=%s contract_digest_changed=%s" % (
    d["outcome"], a["contract_digest"] != d["contract_digest"]))
print("Control assertion outcomes: %s" % json.dumps(
    c["assertion_outcomes"], sort_keys=True))
print("Duration placeholder: %s | limitations: %s" % (
    next(m["value"] for m in a["metrics"] if m["id"] == "duration_ms"),
    a["limitations"],
))
PY

"$PY" - "$ROOT" "$OUT" "$start" <<'PY'
import copy, hashlib, json, os, pathlib, subprocess, sys, time
repo, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
start = float(sys.argv[3])
py = os.environ["DEMO_PY"]
base = json.loads((repo / "packages/eval-contract/tests/fixtures/golden_contract.json").read_text())
fixture = repo / "packages/eval-contract/tests/fixtures/normalize_input.json"

def make(name, mutate):
    doc = copy.deepcopy(base)
    mutate(doc)
    path = out / name
    path.write_text(json.dumps(doc, indent=2) + "\n")
    return path

def run(path, subject=fixture):
    return subprocess.run(
        [py, "-m", "logion_runner.cli", "eval", "run", str(path),
         "--subject", str(subject)],
        capture_output=True, text=True,
    )

def two_steps(doc):
    doc["steps"].append({"id": "second_step", "action": "execute_subject",
        "params": {"entrypoint": "other", "input": "normalize_input.json"}})

def two_outputs(doc):
    doc["outputs"].append({"name": "second_output", "path": "outputs/second.json"})

def duration_assertion(doc):
    doc["assertions"].append({"id": "under_one_millisecond", "operator": "lte",
        "metric": "duration_ms", "expected": 1})

def empty_assertions(doc):
    doc["assertions"] = []

def metric_kind_mismatch(doc):
    doc["metrics"][0]["kind"] = "cost_usd"

def missing_observation(doc):
    doc["metrics"] = [m for m in doc["metrics"] if m["id"] != "cases_passed"]
    doc["assertions"] = [{"id": "not_zero", "operator": "ne",
        "metric": "cases_passed", "expected": 0}]

def bad_entrypoint(doc):
    doc["steps"][0]["params"]["entrypoint"] = "other"

def invalid_expected_contract(doc):
    doc["assertions"] = [{"id": "zero_cases", "operator": "eq",
        "metric": "cases_passed", "expected": 0}]

def make_subject_contract(name, subject_document, mutate):
    sub = out / (name + "_subject")
    sub.mkdir(exist_ok=True)
    raw = json.dumps(subject_document, sort_keys=True).encode()
    subject = sub / "normalize_input.json"
    subject.write_bytes(raw)
    doc = copy.deepcopy(base)
    doc["fixtures"][0]["digest"] = hashlib.sha256(raw).hexdigest()
    mutate(doc)
    path = sub / (name + ".json")
    path.write_text(json.dumps(doc, indent=2) + "\n")
    return path, subject

for name, mutate in (("two_steps", two_steps), ("two_outputs", two_outputs),
                     ("duration_assertion", duration_assertion),
                     ("empty_assertions", empty_assertions),
                     ("metric_kind_mismatch", metric_kind_mismatch)):
    proc = run(make(name + ".json", mutate))
    payload = json.loads(proc.stdout)
    assert proc.returncode == 2, (name, proc.returncode)
    assert payload["ok"] is False and payload["failure"] == "eval_contract_unsupported"
    assert "result" not in payload and payload.get("executed") is not True
    print("Reject %s: exit=%s ok=%s failure=%s" % (
        name, proc.returncode, payload["ok"], payload["failure"]))

wrong_subject = {
    "input": {"name": " Grace Hopper ", "email": "GRACE@NAVY.MIL"},
    "expected": {"input": {"name": "Wrong", "email": "wrong@example.com"}},
}
path, subject = make_subject_contract("wrong_subject", wrong_subject, lambda _d: None)
proc = run(path, subject)
payload = json.loads(proc.stdout)
assert proc.returncode == 0 and payload["ok"] is True
assert payload["result"]["outcome"] == "failed"
print("Wrong subject: exit=0 ok=True outcome=failed")

path, subject = make_subject_contract(
    "missing_observation", wrong_subject, missing_observation)
proc = run(path, subject)
payload = json.loads(proc.stdout)
assert proc.returncode == 1 and payload["ok"] is False
assert payload["failure"] == "eval_execution_failed" and "result" not in payload
print("Missing observation: exit=1 ok=False failure=eval_execution_failed")

path, subject = make_subject_contract(
    "invalid_expected",
    {
        "input": {"name": " Grace Hopper ", "email": "GRACE@NAVY.MIL"},
        "expected": {},
    },
    invalid_expected_contract,
)
proc = run(path, subject)
payload = json.loads(proc.stdout)
assert proc.returncode == 1 and payload["ok"] is False
assert payload["failure"] == "eval_execution_failed" and "result" not in payload
print("Invalid expected structure: exit=1 ok=False failure=eval_execution_failed")

proc = run(make("bad_entrypoint.json", bad_entrypoint))
payload = json.loads(proc.stdout)
assert proc.returncode == 1 and payload["ok"] is False
assert payload["failure"] == "eval_execution_failed" and "result" not in payload
print("Invalid entrypoint: exit=%s ok=%s failure=%s" % (
    proc.returncode, payload["ok"], payload["failure"]))
print("Demo duration seconds: %.3f" % (time.monotonic() - start))
PY

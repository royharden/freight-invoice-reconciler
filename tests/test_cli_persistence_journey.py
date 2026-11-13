"""Builder-only persistence journey through the shipped CLI process entry.

The human actor label below is local attribution for the ruling branch.
It is not an observed human session, an admission, or a sent dispute.
"""

from copy import deepcopy
import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
FIXTURE = ROOT / "fixtures" / "builder" / "simple-shipment.json"


def _outside_source_and_onedrive(path):
    resolved = path.resolve()
    root = ROOT.resolve()
    if resolved == root or root in resolved.parents:
        return False
    parts = {part.casefold() for part in resolved.parts}
    if any(part == "onedrive" or part.startswith("onedrive - ") or part.startswith("onedrive(") for part in parts):
        return False
    return resolved.is_absolute()


def _unresolved(bundle):
    value = deepcopy(bundle)
    invoice = json.loads(value["invoices"][0])
    for line in invoice["lines"]:
        if line["line_id"] == "BUILDER-LH":
            line["shipment_ref"] = "BUILDER-MANUAL-REFERENCE"
    value["invoices"] = [json.dumps(invoice)]
    return value


def _invoke(args):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "freightrec.cli", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _run(args):
    proc = _invoke(args)
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    return proc


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _line(payload, line_id):
    return next(item for item in payload["findings"] if item["occurrence"]["line_id"] == line_id)


def test_shipped_cli_persists_ruling_across_a_new_process(tmp_path):
    """what_bug_this_catches: a new process must still show the stored ruling.

    Two real CLI processes share one state file outside the checkout and OneDrive.
    """
    state = tmp_path / "freightrec.sqlite"
    assert _outside_source_and_onedrive(state)
    bundle = _unresolved(_load(FIXTURE))
    source = tmp_path / "bundle.json"
    source.write_text(json.dumps(bundle), encoding="utf-8")

    first_out = tmp_path / "findings-1.json"
    _run(["reconcile", "--builder-only", "--input", str(source), "--state", str(state), "--out", str(first_out)])
    first = _load(first_out)
    assert first["findings"]
    unresolved = _line(first, "BUILDER-LH")
    assert unresolved["expected_cents"] is None
    occurrence = unresolved["occurrence_id"]

    prepared = tmp_path / "prepare.json"
    _run(["prepare-link", "--builder-only", "--input", str(source), "--state", str(state),
          "--occurrence-id", occurrence, "--out", str(prepared)])
    binding = _load(prepared)["binding"]
    intent = dict(
        binding,
        request_id="builder-persistence-ruling",
        action="link",
        actor_id="builder-persistence-journey",
        actor_kind="human",
        target_shipment_id="BUILDER-SHIPMENT-1",
        note="Local builder attribution for persistence; not an observed human session.",
    )
    event = tmp_path / "intent.json"
    event.write_text(json.dumps(intent), encoding="utf-8")
    receipt_path = tmp_path / "receipt.json"
    _run(["link", "--builder-only", "--input", str(source), "--state", str(state),
          "--occurrence-id", occurrence, "--event", str(event), "--out", str(receipt_path)])
    receipt = _load(receipt_path)
    assert receipt["action"] == "link"
    assert receipt["target_shipment_id"] == "BUILDER-SHIPMENT-1"
    assert state.is_file() and state.stat().st_size > 0

    second_out = tmp_path / "findings-2.json"
    _run(["reconcile", "--builder-only", "--input", str(source), "--state", str(state), "--out", str(second_out)])
    second = _load(second_out)
    assert second["data_origin"] == "builder_non_independent"
    assert second["findings"]
    ruled = _line(second, "BUILDER-LH")
    assert ruled["expected_cents"] is not None
    assert ruled["disputed_cents"] > 0
    assert any(step.get("method") == "trusted_code_ruling" and step.get("shipment_id") == "BUILDER-SHIPMENT-1"
               for step in ruled["trace"])
    assert receipt["context_id"] == binding["context_id"]

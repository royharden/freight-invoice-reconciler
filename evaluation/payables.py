"""Synthetic scenario evaluation. Gold values are independent of parser output."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile

from freightrec.desk import run, penny

ROOT = Path(__file__).resolve().parents[1]
LAYOUTS = {"pipe": "INV-10", "columns": "INV-11", "labelled": "INV-12"}


def cases(layout):
    packet = json.loads((ROOT / "fixtures/payables" / (layout + ".json")).read_text())
    for label in ("clean", "penny", "order", "missing", "short", "shipment", "total", "duplicate"):
        data = deepcopy(packet)
        rows = [("LH", 0, 1, 12500, 12500), ("FS", 0, 1, 1250, 1250),
                ("DETENTION", 1, 1, 6000, 6000)]
        total = 19750
        if label == "penny":
            data = penny(data)
            total += 1
            rows[0] = ("LH", 0, 1, 12501, 12501)
        elif label == "order":
            data["order"]["lines"][0]["unit"] -= 1
        elif label == "missing":
            del data["receipt"]
        elif label == "short":
            data["receipt"]["lines"][1]["qty"] = 0
        elif label == "shipment":
            data["receipt"]["shipment"] = "OTHER"
        elif label == "total":
            data["text"] = data["text"].replace("197.50", "197.49")
            total -= 1
        elif label == "duplicate":
            data["text"] += "\n" + next(r for r in data["text"].splitlines() if "LH" in r)
            rows.append(rows[0])
        gold = dict(invoice=LAYOUTS[layout], po="PO-91", carrier="Saffron Meadow Demo Carrier",
                    shipment="BUILDER-SHIPMENT-1", issued="2026-01-07", total=total)
        yield label, data, gold, rows


def evaluate():
    intake = approved = false = errors = 0
    with tempfile.TemporaryDirectory() as folder:
        for layout in LAYOUTS:
            scores = {}
            for label, data, gold, rows in cases(layout):
                intake += 1
                result = run(Path(folder) / f"{intake}.db", "submit", data)
                auto = result["state"] == "approved"
                approved += auto
                false += auto and label != "clean"
                errors += auto != (label == "clean")
                ev = result["evidence"]
                for key, value in gold.items():
                    scores.setdefault(key, []).append(ev.get(key) == value)
                for i, row in enumerate(rows):
                    actual = ev["lines"][i] if i < len(ev["lines"]) else {}
                    for key, value in zip(("code", "stop", "qty", "unit", "billed"), row):
                        scores.setdefault(key, []).append(actual.get(key) == value)
            print(layout, " ".join(f"{k}={sum(v)}/{len(v)}" for k, v in scores.items()))
        print(f"approved={approved}/{intake} false={false}/{approved} decision_errors={errors}/{intake}")
        print(f"simulated seconds manual={intake*120} exception_only={(intake-approved)*60}")
        return errors


if __name__ == "__main__":
    raise SystemExit(bool(evaluate()))

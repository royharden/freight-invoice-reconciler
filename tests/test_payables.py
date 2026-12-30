from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import json
import pytest

from evaluation.payables import LAYOUTS, cases
from freightrec import desk
from freightrec.payables import match


@pytest.fixture
def packet():
    return next(cases("pipe"))[1]


@pytest.mark.parametrize("layout", LAYOUTS)
def test_labelled_outcomes(tmp_path, layout):
    for label, packet, gold, rows in cases(layout):
        case = desk.run(tmp_path / (label + ".db"), "submit", packet)
        ev = case["evidence"]
        assert case["state"] == ("approved" if label == "clean" else "queued")
        assert bool(ev["reasons"]) == (label != "clean")
        assert all(ev[k] == v for k, v in gold.items())
        assert [tuple(line[k] for k in ("code", "stop", "qty", "unit", "billed"))
                for line in ev["lines"]] == rows
        if label == "penny":
            assert ev["lines"][0]["delta"] == 1
            assert "order_mismatch" in " ".join(ev["reasons"])


def test_reversal_retry_and_denial(tmp_path, packet, monkeypatch):
    path = tmp_path / "desk.db"
    case = desk.run(path, "submit", desk.penny(packet))
    key = case["id"]
    assert desk.run(path, "submit", desk.penny(packet)) == case
    desk.run(path, "reject", key=key, version=1, reason="incorrect")
    with pytest.raises(ValueError):
        desk.run(path, "reopen", key=key, version=1, reason="recheck")
    desk.run(path, "reopen", key=key, version=2, reason="recheck")
    assert [r[1] for r in desk.run(path, "list")[0]["history"]] == ["queued", "rejected", "queued"]
    with pytest.raises(ValueError):
        desk.run(path, "approve", key=key, version=3, reason="override")
    monkeypatch.setattr(desk, "actor", lambda: "different-operator")
    with pytest.raises(PermissionError):
        desk.run(path, "list")


def test_serial_duplicate_and_auto_reversal(tmp_path, packet):
    path = tmp_path / "desk.db"
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda p: desk.run(path, "submit", p),
                                [packet, next(cases("columns"))[1]]))
    assert sorted(r["state"] for r in results) == ["approved", "queued"]
    first = next(r for r in results if r["state"] == "approved")
    assert desk.run(path, "reopen", key=first["id"], version=1, reason="recheck")["state"] == "queued"


@pytest.mark.parametrize("extra", ["\nPO: PO-91", "\nDiscount 1.00", "\nTotal USD: 197.50"])
def test_unparsed_input_never_approved(packet, extra):
    packet["text"] += extra
    assert match(packet)["reasons"] == ["unreadable_invoice"]


def test_balanced_errors_and_missing_proof(packet):
    packet["text"] = packet["text"].replace("125.00", "125.01").replace("12.50", "12.49")
    for line, delta in zip(packet["order"]["lines"], (1, -1)):
        line["unit"] += delta
    assert [x["delta"] for x in match(packet)["lines"]] == [1, -1, 0]
    assert len(match(packet)["reasons"]) == 2
    packet["freight"]["shipments"] = []
    assert "shipment_evidence_invalid" in match(packet)["reasons"]


def test_strict_types_and_evidence(packet):
    for field, value in (("signed", 1), ("status", "pending"), ("delivered", "2026-01-05")):
        data = deepcopy(packet)
        data["receipt"][field] = value
        assert match(data)["reasons"]
    packet["order"]["lines"][0]["qty"] = True
    assert match(packet)["reasons"]


def test_malformed_packet_does_not_echo(tmp_path, monkeypatch, capsys):
    path = tmp_path / "bad.json"
    path.write_text('{"sensitive":1,"sensitive":2}')
    monkeypatch.setattr("sys.argv", ["desk", "submit", "--synthetic", "--db", str(tmp_path / "desk.db"),
                                     "--packet", str(path)])
    assert desk.main() == 2
    assert "sensitive" not in capsys.readouterr().err


@pytest.mark.parametrize("change", [
    {"delivery_ts": "2026-01-06NOT-A-TIMESTAMP"},
    {"pickup_ts": "2026-01-08T10:00:00+00:00"},
    {"delivery_ts": "2026-01-06T10:00:00+00:00"},
    {"delivery_timezone": "Asia/Tokyo"},
    {"delivery_ts": "2026-01-04T10:00:00+00:00"},
])
def test_invalid_timeline(packet, change):
    source = packet["freight"]["shipments"]
    shipment = json.loads(source[0])
    shipment.update(change)
    packet["receipt"]["delivered"] = shipment["delivery_ts"][:10]
    source[0] = json.dumps(shipment)
    assert "shipment_evidence_invalid" in match(packet)["reasons"]


def test_demo_detects_misleading_success(monkeypatch, capsys):
    original = desk.match

    def unavailable(packet):
        ev = original(packet)
        ev["reasons"].append("unavailable")
        return ev

    monkeypatch.setattr(desk, "match", unavailable)
    monkeypatch.setattr("sys.argv", ["desk", "demo"])
    assert desk.main() == 2
    assert not capsys.readouterr().out


def test_mode_required_before_read(monkeypatch):
    monkeypatch.setattr(desk, "_read", lambda _: pytest.fail("read before guard"))
    monkeypatch.setattr("sys.argv", ["desk", "submit"])
    assert desk.main() == 2


def test_sparse_stop_and_late_departure(packet):
    source = packet["freight"]["shipments"]
    shipment = json.loads(source[0])
    stop = shipment["stops"][0]
    stop["stop_seq"] = 8
    packet["text"] = packet["text"].replace("DETENTION | 1", "DETENTION | 8")
    for key in ("order", "receipt"):
        packet[key]["lines"][2]["stop"] = 8
    source[0] = json.dumps(shipment)
    assert not match(packet)["reasons"]
    stop["depart_ts"] = "2026-01-06T11:01:00+00:00"
    source[0] = json.dumps(shipment)
    assert "shipment_evidence_invalid" in match(packet)["reasons"]

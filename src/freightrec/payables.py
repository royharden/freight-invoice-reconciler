"""Strict text intake and three-way matching against the shipment engine."""
import json
import re
from datetime import date

from .bundles import hydrate_original_bundle
from .timeutil import _checked_timestamp
from .money import rounded_cents, decimal_string
from .reconcile.reconcile import reconcile_batch

ALIASES = {"invoice": "invoice", "bill no": "invoice", "carrier": "carrier",
           "vendor": "carrier", "order": "po", "po": "po", "shipment": "shipment",
           "load": "shipment", "issued": "issued", "date": "issued",
           "total usd": "total", "usd due": "total"}
ID = r"[A-Z0-9][A-Z0-9-]{0,47}"


def amount(value):
    if not re.fullmatch(r"\$?(?:[0-9]{1,9}|[0-9]{1,3}(?:,[0-9]{3}){1,2})\.[0-9]{2}", value):
        raise ValueError("invalid USD")
    return rounded_cents(decimal_string(value.lstrip("$").replace(",", "")))


def extract(text):
    if type(text) is not str or len(text) > 64000:
        raise ValueError("input size")
    fields, items = {}, []
    for number, raw in enumerate(text.splitlines(), 1):
        row = " ".join(raw.split())
        if not row or re.fullmatch(r"[-=]{3,}", row):
            continue
        header = re.fullmatch(r"([A-Za-z ]+?)\s*[:=#]\s*(.+)", row)
        if header and header[1].lower() in ALIASES:
            key = ALIASES[header[1].lower()]
            if key in fields:
                raise ValueError("duplicate field")
            fields[key] = header[2]
            continue
        if "|" in row:
            parts = [v.strip() for v in row.split("|")]
        elif row.startswith("Charge "):
            m = re.fullmatch(r"Charge (\S+) at stop ([0-9]+) x ([0-9]+) @ (\S+) = (\S+)", row)
            if not m:
                raise ValueError("invalid charge")
            parts = m.groups()
        else:
            parts = row.split()
        code, stop, qty, unit, billed = parts
        if (code not in {"LH", "FS", "DETENTION", "LIFTGATE"}
                or not re.fullmatch("[0-9]{1,3}", stop)
                or not re.fullmatch("[1-9][0-9]{0,4}", qty)):
            raise ValueError("invalid line")
        items.append(dict(code=code, stop=int(stop), qty=int(qty), unit=amount(unit),
                          billed=amount(billed), row=number))
    if (set(fields) != set(ALIASES.values()) or not 1 <= len(items) <= 100
            or any(not re.fullmatch(ID, fields[k]) for k in ("invoice", "shipment", "po"))
            or not re.fullmatch(r"[A-Za-z0-9 .&-]{1,100}", fields["carrier"])
            or date.fromisoformat(fields["issued"]).isoformat() != fields["issued"]):
        raise ValueError("invalid fields")
    return dict(fields, total=amount(fields["total"]), lines=items)


def indexed(doc, keys):
    lines = doc.get("lines")
    if type(lines) is not list or not 1 <= len(lines) <= 100:
        raise ValueError("missing evidence")
    result = {}
    for line in lines:
        if (type(line) is not dict or set(line) != keys or type(line["code"]) is not str
                or any(type(line[k]) is not int or not 0 <= line[k] <= 10**12
                       for k in keys - {"code"}) or not line["qty"]):
            raise ValueError("invalid evidence")
        key = line["code"], line["stop"]
        if key in result:
            raise ValueError("duplicate evidence")
        result[key] = line
    return result


def price(inv, freight):
    # Only the parsed invoice can supply billed lines. Never trust an upstream verdict.
    lines = [dict(line_id=str(i), shipment_ref=inv["shipment"], code=x["code"],
                  stop_seq=x["stop"], billed_cents=x["billed"], currency="USD")
             for i, x in enumerate(inv["lines"])]
    wire = dict(invoice_id=inv["invoice"], carrier=inv["carrier"], currency="USD",
                invoice_issue_ts=inv["issued"] + "T12:00:00+00:00",
                total_cents=inv["total"], lines=lines)
    if set(freight) != {"contracts", "shipments", "fuel_index"} or len(freight["shipments"]) != 1:
        raise ValueError("shipment scope")
    resolver, docs = hydrate_original_bundle(dict(freight, invoices=[json.dumps(wire)]))
    shipment = docs["shipments"][0]
    pickup = _checked_timestamp(shipment["pickup_ts"], shipment["pickup_timezone"])
    delivery = _checked_timestamp(shipment["delivery_ts"], shipment["delivery_timezone"])
    if (shipment["shipment_id"] != inv["shipment"] or shipment["carrier"] != inv["carrier"]
            or pickup > delivery or delivery.date() > date.fromisoformat(inv["issued"])
            or delivery.date().isoformat() != inv.get("delivered")):
        raise ValueError("shipment identity or date")
    previous = pickup
    sequences = [stop["stop_seq"] for stop in shipment["stops"]]
    if any(type(seq) is not int or seq <= 0 for seq in sequences) or len(set(sequences)) != len(sequences):
        raise ValueError("invalid stop identity")
    for stop in sorted(shipment["stops"], key=lambda item: item["stop_seq"]):
        arrival = _checked_timestamp(stop["arrive_ts"], stop["timezone"])
        departure = _checked_timestamp(stop["depart_ts"], stop["timezone"])
        if not previous <= arrival <= departure <= delivery:
            raise ValueError("invalid stop sequence")
        previous = departure
    findings = reconcile_batch(docs["contracts"], docs["shipments"], docs["invoices"],
                               docs["fuel_index"], sources=resolver, tolerance_cents=0)
    return {int(f["occurrence"]["line_id"]): f for f in findings}


def match(packet):
    try:
        inv = extract(packet["text"])
    except (ValueError, TypeError, KeyError):
        return {"reasons": ["unreadable_invoice"], "lines": []}
    reasons = []
    result = dict(schema="freight.lines.v1", reasons=reasons, **inv)
    if sum(x["billed"] for x in inv["lines"]) != inv["total"] or not inv["total"]:
        reasons.append("total_mismatch_or_zero")
    keys = {(x["code"], x["stop"]) for x in inv["lines"]}
    if len(keys) != len(inv["lines"]):
        reasons.append("duplicate_charge")
    if set(packet) != {"text", "order", "receipt", "freight"}:
        reasons.append("packet_fields")
    receipt = packet.get("receipt")
    doc_date = receipt.get("delivered") if type(receipt) is dict else None
    inv["delivered"] = result["delivered"] = doc_date if type(doc_date) is str else None
    for name, extra, fields in [
        ("order", {"currency": "USD", "status": "open"}, {"unit"}),
        ("receipt", {"status": "delivered", "signed": True, "delivered": doc_date}, set()),
    ]:
        doc = packet.get(name)
        expected = {k: inv[k] for k in ("carrier", "shipment", "po")} | extra
        if (type(doc) is not dict or set(doc) != set(expected) | {"id", "lines"}
                or (name == "receipt" and doc.get("signed") is not True)
                or any(doc[k] != value for k, value in expected.items())
                or type(doc["id"]) is not str or not re.fullmatch(ID, doc["id"])
                or (name == "order" and doc["id"] != inv["po"])):
            reasons.append(name + "_identity_or_status")
            continue
        result[name + "_id"] = doc["id"]
        try:
            evidence = indexed(doc, {"code", "stop", "qty"} | fields)
        except ValueError:
            reasons.append(name + "_invalid_lines")
            continue
        if keys != evidence.keys():
            reasons.append(name + "_charge_set")
        for x in inv["lines"]:
            source = evidence.get((x["code"], x["stop"]))
            x[name] = source
            if source and any(source[k] != x[k] for k in {"qty"} | fields):
                reasons.append(f"row {x['row']} {name}_mismatch")
    try:
        pricing = price(inv, packet["freight"])
    except (ValueError, TypeError, ArithmeticError, KeyError, IndexError, AttributeError, RecursionError):
        pricing = {}
        reasons.append("shipment_evidence_invalid")
    for i, x in enumerate(inv["lines"]):
        if x["qty"] * x["unit"] != x["billed"]:
            reasons.append(f"row {x['row']} arithmetic")
        finding = pricing.get(i, {})
        expected = finding.get("expected_cents")
        x.update(expected=expected, delta=None if expected is None else x["billed"] - expected,
                 clause=finding.get("clause_id"), verdict=finding.get("verdict", "unknown"))
        if x["verdict"] != "justified" or x["delta"] != 0:
            reasons.append(f"row {x['row']} rate_{x['verdict']}")
    return result

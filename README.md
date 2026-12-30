# Freight invoice reconciliation

Payables clerks can compare a carrier bill with an open purchase order, signed delivery receipt and shipment rates. The local desk approves exact matches and queues discrepancies. A one-cent linehaul overcharge stays visible even when another line offsets it. No payments, messages or live model calls occur. Use synthetic records only.

## Run the demo

From the checkout root in PowerShell, use Python 3.12 and a fresh environment outside any checkout or sync folder. This setup also installs the dependencies used by the legacy PDF and reporting tests.

```powershell
$venv = Join-Path $env:TEMP ("freight-" + [guid]::NewGuid())
py -3.12 -m venv $venv
$python = Join-Path $venv Scripts/python.exe
& $python -m pip install pytest==8.4.2 tzdata==2026.6 Jinja2==3.1.6 pdfplumber==0.11.10
$env:PYTHONPATH = "$PWD/src;$PWD"
$env:PYTHONDONTWRITEBYTECODE = "1"
```

Run the synthetic demonstration with one command after setup.

```powershell
& $python -m freightrec.desk demo
```

Read the first case's history from queued to rejected to queued. The linehaul charge is 12,501 cents against 12,500 expected. The second case uses a separate temporary desk and approves the clean bill. The demo checks both outcomes and removes its temporary databases.

## Operate the desk

Use a new file in an existing private directory. The following example uses a unique local file. Keep that path for later sessions.

```powershell
$db = Join-Path $env:LOCALAPPDATA ("freight-" + [guid]::NewGuid() + ".db")
$case = & $python -m freightrec.desk submit --synthetic --db $db --packet fixtures/payables/pipe.json | ConvertFrom-Json
& $python -m freightrec.desk reopen --synthetic --db $db --id $case.id --version 1 --reason recheck
& $python -m freightrec.desk reject --synthetic --db $db --id $case.id --version 2 --reason incorrect
& $python -m freightrec.desk list --synthetic --db $db
```

Use the current version to reopen an approval or rejection for fresh review. Reject a queued case as incorrect or duplicate. Correct the source and resubmit after rejecting the superseded case. Exact packet retries return the stored case and preserve its current state. A changed packet sharing an active invoice, shipment, PO or receipt queues as a possible duplicate. There is no manual bypass for disputed charges. Stale versions refuse the action. Refresh with list before retrying.

SQLite serializes case and history writes in one transaction. History columns are version, resulting state, local operator, reason and UTC time. The first operator owns the desk. Use OS file permissions to restrict access to that account. This is a local safeguard, not tamper-proof identity or a multi-user authorization service. Keep files off shared drives, synced directories and Git trees. The path guard checks ordinary local paths, known sync names, source roots, Git markers and resolved targets. It cannot discover every custom synchronization service or prevent concurrent hostile path replacement.

Close writers before backing up the database and its sidecars together. Restore to a fresh private directory and verify history with list. For rollback, retain the new database separately and return to the previous checkout with its own backup. Never give an older version a newer database.

## Evidence and design

The [pipe](fixtures/payables/pipe.json), [column](fixtures/payables/columns.json) and [labelled](fixtures/payables/labelled.json) examples show the complete packet format. The parser accepts UTF-8 invoice text with reordered headers, aliases, uneven spaces, optional dollar signs and separators. It requires a USD total, issue date, carrier, invoice, PO and shipment IDs. A row identifies charge code, stop, quantity, unit price and billed amount. Unrecognized rows and ambiguous headers queue the invoice. Malformed JSON or duplicate JSON keys fail intake before storage. Retain the original packet privately for recovery.

The matcher indexes order and receipt lines by charge and stop, compares quantities and prices, checks multiplication and totals, and passes normalized lines through the existing carrier link and rate engine at zero tolerance. It validates pickup, stop and delivery instants against declared time zones. Issue and receipt dates use the delivery-local calendar. The signed flag is a supplied assertion. The desk assumes trusted evidence input and does not verify signatures or perform OCR. The separate [legacy CLI](docs/CLI.md) covers the fixed PDF template and dispute tooling.

For consumers, read the evidence object with schema `freight.lines.v1` from submit or list. Each line includes source row, charge, stop, quantity, unit and billed cents, available order and receipt values, contract clause, expected cents, signed delta (billed minus expected) and verdict. Unknown rates have null deltas. Use the case state and reasons alongside the lines. Unreadable invoices have no parsed lines. Extend layouts in [payables.py](src/freightrec/payables.py) with explicit grammar and negative tests before enabling new fields.

## Synthetic evaluation

```powershell
& $python -m evaluation.payables
& $python -m pytest -q -p no:cacheprovider tests
```

The [scenario runner](evaluation/payables.py) uses one underlying synthetic shipment, three renderings and independent temporary databases. Each layout has one clean case and seven exceptions covering a balanced penny increase, PO rate, absent receipt, short delivery, wrong shipment, bad total and duplicate charge. These are developer-authored regression cases with predefined labels. They share examples with development and provide no independent estimate of production accuracy.

| Layout | Invoice | PO | Carrier | Shipment | Date | Total | Code | Stop | Quantity | Unit | Billed |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Pipe | 8/8 | 8/8 | 8/8 | 8/8 | 8/8 | 8/8 | 25/25 | 25/25 | 25/25 | 25/25 | 25/25 |
| Columns | 8/8 | 8/8 | 8/8 | 8/8 | 8/8 | 8/8 | 25/25 | 25/25 | 25/25 | 25/25 | 25/25 |
| Labelled | 8/8 | 8/8 | 8/8 | 8/8 | 8/8 | 8/8 | 25/25 | 25/25 | 25/25 | 25/25 | 25/25 |

The desk approved 3/24 invoices (12.5%), with 0/3 false approvals and 21/21 exceptions queued. The 25% intake target was missed. Only three scenarios were eligible for approval. Manual routing would send 24/24 for review. At assumed times of 120 seconds per manual bill and 60 seconds per queued exception, the simulated workload is 48 versus 21 minutes. Human review time and savings remain unmeasured. Model cost and model latency are inapplicable because extraction and pricing run locally in code.

The implementation extends this project's existing shipment pricing, evidence handling and synthetic examples. No external reference application was incorporated. Redistribution rights remain unresolved.

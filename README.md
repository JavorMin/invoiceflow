<div align="center">

# invoiceflow

**Read an invoice, examine each value with code, and send only the problem invoices to a person.**

[![ci](https://github.com/JavorMin/invoiceflow/actions/workflows/ci.yml/badge.svg)](https://github.com/JavorMin/invoiceflow/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-1D4E89)
![React 19](https://img.shields.io/badge/React-19-1D4E89)
![License AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-5B6472)

![The invoiceflow review window: an invoice with a box around each value, and a red message that the total is not correct](docs/screenshot.jpg)

</div>

> [!IMPORTANT]
> **This build operates in offline mode.** A local program replaces Claude and reads the fields with fixed patterns.
> The OCR, the page check, the 16 rules, the routing and the review window are real.
> The Claude adapter is complete, but its tests use a simulated API. It did not call the live API.

## Contents

1. [Purpose](#1-purpose)
2. [How the pipeline operates](#2-how-the-pipeline-operates)
3. [Test results](#3-test-results)
4. [Start the system](#4-start-the-system)
5. [Use the system](#5-use-the-system)
6. [Connect Claude](#6-connect-claude)
7. [Do the tests](#7-do-the-tests)
8. [API](#8-api)
9. [Limits](#9-limits)
10. [Files and documents](#10-files-and-documents)

## 1. Purpose

A model can read a difficult invoice, but it can also give an incorrect total. An incorrect total costs money.

The primary rule of this project is: **the model reads, and the code decides.**

- The model gives each value together with the exact text from the page.
- Code finds that text on the page. If the text is not there, the value is not safe.
- Code does 16 rules. The result is "approved", "review" or "rejected".
- A person makes the decision for each invoice in review.

All invoices are synthetic. They do not contain real personal data or company data.

## 2. How the pipeline operates

![Pipeline diagram: the AI step reads the fields. Code finds each value on the page and does 16 rules. The rules select approve, review or reject.](docs/architecture.svg)

| Step | File | Function |
|---|---|---|
| 1. Intake check | `invoiceflow/pipeline.py` | Examines the type, the size and the page count. Finds identical files with SHA-256. |
| 2. Read pages | `invoiceflow/pages.py` | Uses the PDF text. For a scan, it turns the page to the correct position and uses RapidOCR. |
| 3. Extract | `invoiceflow/extract.py` | Claude gives each field, its source text and its confidence. |
| 4. Ground | `invoiceflow/ground.py` | Finds each source text on the page and records the box. |
| 5. Rules | `invoiceflow/rules.py` | Does the rules V01 to V16. |
| 6. Route | `invoiceflow/rules.py` | Selects `auto_approved`, `needs_review` or `rejected`. |
| 7. Review | `web/src/Review.tsx` | A person edits, approves or rejects. After each edit, the rules run again. |
| 8. Export | `invoiceflow/main.py` | Gives the approved invoices as CSV or JSON. |

### The 16 rules

| Rule | Check | Rule | Check |
|---|---|---|---|
| V01 | All necessary fields are there | V09 | The invoice is not a duplicate |
| V02 | Subtotal + tax = total | V10 | The vendor is in the vendor list |
| V03 | The lines add up to the subtotal | V11 | The currency agrees with the symbols |
| V04 | Tax = base x rate | V12 | Only a credit note has a negative total |
| V05 | The date is a real date | V13 | The total is not more than 10,000 |
| V06 | The day and the month are clear | V14 | The OCR quality is sufficient |
| V07 | The date is not in the future and not too old | V15 | The model reported no problem |
| V08 | Each important value is on the page | V16 | The document is an invoice |

`rules.toml` contains the limits. You can change them without a change to the code.

## 3. Test results

Date of the test: 2026-12-13. The test used a clean copy of this repository and the offline mode.

| Check | Result |
|---|---|
| Automatic tests | 74 of 74 pass |
| Files in one batch | 102 files in 52 seconds (0.51 seconds for each file) |
| Approved, review, rejected, failed | 87, 14, 1, 0 |
| Approved invoices with an incorrect important value | 0 of 87 |
| Invoices with one planted problem or special case | 17 of 17 get the correct status |
| Correct invoices that went to review | 0 |
| Browser check | A person corrected a total, the V02 error went away, and the approval is in the audit log |
| Accuracy and cost with Claude | **Not measured** (a key is necessary) |

> [!NOTE]
> The offline program reads all fields correctly (100%). But its patterns agree with the six layouts of the test data.
> This result shows that the pipeline operates. It does not predict the accuracy with real invoices.

### The 17 special cases

These are some examples:

- a total that is not correct
- an invoice with no number
- the date 03/04/2026, which has two possible meanings
- a second copy of an invoice
- a scan that a person cannot read
- a delivery note
- an invoice that gives instructions to the model.

Two of the 17 cases are unusual but correct. The system approves these two.

### OCR selection

| Engine | Device | Words found | Time for each page | Installation size |
|---|---|---|---|---|
| **RapidOCR** (selected) | CPU | 100% | 1.75 s | 388 MB |
| PaddleOCR | CPU | 100% | 19.68 s | 884 MB |
| EasyOCR | GPU | 94% | 0.67 s | 4,766 MB |

`bakeoff/` contains the program and the results of this comparison.

## 4. Start the system

You must have [uv](https://docs.astral.sh/uv/) and Node 20.19 or a later version. Keys are not necessary.

1. Copy the repository.

   ```bash
   git clone https://github.com/JavorMin/invoiceflow.git
   cd invoiceflow
   ```

2. Install the Python packages.

   ```bash
   uv sync
   ```

3. Build the user interface.

   ```bash
   npm --prefix web ci
   npm --prefix web run build
   ```

4. Process the 102 demo invoices.

   ```bash
   uv run invoiceflow ingest data/labelled
   ```

5. Start the server.

   ```bash
   uv run invoiceflow serve
   ```

6. Open <http://127.0.0.1:8103> in a browser.

## 5. Use the system

1. Click **needs review**. The list shows 14 invoices and the rule that stopped each one.
2. Click `x001.pdf`. The total on this invoice is incorrect by 10.00.
3. Change the total to `2353.98` and push **Enter**. The V02 message goes away.
4. Click **Approve**. The audit log records the old value, the new value and the name of the reviewer.
5. Click **Export CSV** to get the approved invoices.

You cannot approve an invoice with a failed rule unless you write a reason.

| Key | Function |
|---|---|
| `f` | Go to the next field with a problem |
| `Enter` | Save the field and go to the next one |
| `a` | Approve |
| `n` | Go to the next invoice |
| `Esc` | Go back to the list |

### Use your invoices

> [!WARNING]
> Real invoices contain personal data and financial data. Do not put them in this repository.

1. Put the files in a folder.
2. Add your vendors to `data/vendors.json`.
3. Use the command `uv run invoiceflow ingest <folder>`.

## 6. Connect Claude

> [!CAUTION]
> Claude calls cost money. The cost for each invoice is not measured. First do a test with a small number of files.

1. Copy `.env.example` to `.env`.
2. Write your key in `ANTHROPIC_API_KEY`.
3. Use the command `uv run invoiceflow eval`. It shows the accuracy, the tokens and the cost for each invoice.

## 7. Do the tests

| Task | Command |
|---|---|
| Do all automatic tests | `uv run pytest` |
| Measure the accuracy and the routing | `uv run invoiceflow eval` |
| Measure with your data | `uv run invoiceflow eval --data <folder>` |
| Make the synthetic invoices again | `uv run invoiceflow generate` |

For your data, put a `<name>.truth.json` file adjacent to each invoice. Use the files in `data/labelled/` as an example.

## 8. API

| Method | Path | Function |
|---|---|---|
| POST | `/api/invoices` | Adds one or more files. The answer is 202. |
| GET | `/api/invoices?status=&reason=` | Gives the list with filters. |
| GET | `/api/invoices/{id}` | Gives the fields, the rule results and the audit log. |
| GET | `/api/invoices/{id}/pages/{n}/image` | Gives the page image. |
| PATCH | `/api/invoices/{id}/fields` | Changes fields and runs the rules again. |
| POST | `/api/invoices/{id}/approve`, `reject`, `reopen`, `retry` | Changes the status. |
| GET | `/api/export.csv`, `/api/export.json` | Gives the approved invoices. |
| GET | `/api/metrics`, `/health` | Gives the statistics and the mode. |

## 9. Limits

- **The live Claude path has no real test.** The tests use a simulated API.
- The offline program knows only common labels. For other invoices, most of the results go to review.
- The test data is in English, with USD and EUR only.
- There is no measurement for real telephone photographs, stamps or handwriting.
- The system uses one process and SQLite. If the server stops during a file, that file gets the status `failed`. You can start it again.
- There is no hosted demo.

## 10. Files and documents

```text
invoiceflow/   intake, pages, extract, ground, rules, server, command line
generator/     program that makes the synthetic invoices
data/          102 invoices with correct answers, vendor list
bakeoff/       comparison of three OCR engines
web/           React user interface
tests/         automatic tests
rules.toml     limits for the rules
docs/          diagram, screenshot, presentation
```

- [Presentation (PDF)](docs/presentation.pdf): a short description of the project with pictures.
- [DECISIONS.md](DECISIONS.md): each technical decision, the options and the data.

**Language:** This file follows the writing rules of ASD-STE100 Simplified Technical English. It has no formal STE certification.

**License:** [AGPL-3.0](LICENSE), because PyMuPDF uses this license.

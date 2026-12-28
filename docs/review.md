# Review a receipt or statement

The CLI prepares **unapproved drafts**. Compare each one with its source before
exporting. It does not open an app, upload a document or modify a ledger.
Keep receipts, configuration, review JSON, URLs and exports in a private folder
outside the repository. The files contain readable transaction details.

## Start with the example

Run these commands from the repository root with `uv` and Python 3.9–3.11.
Each `--output` must be a new file in an existing directory. Keep the same
shell open while trying the examples.

```sh
uv sync --frozen --dev
work="$(mktemp -d)"
uv run --frozen python -m src.review prepare examples/receipt.txt \
  --config examples/hk.json --account Wallet --output "$work/review.json"
```

Compare the result with the [fictional receipt](../examples/receipt.txt).
The final amount is HKD 19.90. Cash tendered was HKD 50.00, with HKD 30.10 in
change. The expected subcategory is `咖啡` under `餐飲`.

1. Inspect `warnings`, then compare the top-level fields of each record with
   the original. `evidence` is a snapshot of the suggestions. Editing it
   does not change the exported fields.
2. Correct `date` (`YYYY-MM-DD`), optional `time` (`HH:MM`), `merchant`,
   `amount`, `currency`, `account`, `kind`, `category` and `subcategory`.
   Use positive decimal amounts with up to two fractional digits.
3. Set `"approved": true` only on records you verified. Leave duplicates and
   uncertain entries at `false`. Credits, repayments and interest require a
   separate decision about how to record them.

### Create prefilled links

```sh
uv run --frozen python -m src.review preview "$work/review.json" \
  --config examples/hk.json --output "$work/preview.txt"
```

The output has one `moze://new` URL per approved record. Check the direction,
account, category and amount in the app before saving. An empty selection or
an invalid approved record stops the entire operation before output is written.

### Export a CSV

Use CSV as an alternative to the MOZE route for each transaction. Exporting
twice under different filenames can produce duplicates. Check that the receiving
app has the same accounts, currencies and unique subcategory names.

```sh
uv run --frozen python -m src.review export "$work/review.json" \
  --config examples/hk.json --output "$work/import.csv"
```

This command **intentionally refuses the example amount of 19.90** because
some importers truncate `Double × 100` to 1989 cents. Use the following
command only for a destination verified to read decimal amounts exactly.
The switch declares a capability of the destination. It cannot fix an importer.

```sh
uv run --frozen python -m src.review export "$work/review.json" \
  --config examples/hk.json --exact-cents-importer --output "$work/exact.csv"
```

The UTF-8 header is `日期,类型,金额,货币,分类,账户,描述,标签,地点,状态`.
Rows use `expense` or `income`, time defaults to midnight, the category column
contains the subcategory and the description contains the merchant. Tags and
location are blank. Status is `未核对`. The exporter rejects ambiguous
subcategories, unprintable names, embedded quotes and formula-like prefixes.

## Choose the input

| Source | How to prepare it | What to verify |
| --- | --- | --- |
| UTF-8 `.txt` | Use the example command with the receipt path. | The printed total, currency, date and merchant. |
| PNG, JPEG, HEIC | Replace the input with the image. Use Tesseract or the optional Vision helper. HEIC uses macOS `sips`. | Orientation, faint print and decimal points. |
| Credit card `.pdf` | Select the billing account and currency via `--account` and `--config`. | Original totals, unparsed rows, dates, credits, FX and possible duplicates. |

The default OCR backend needs Tesseract on `PATH`. Use `tesseract --list-langs`
to check installed language packs. English is the default. For a bilingual
image, pass `--language chi_tra+eng` after installing both language packs.
Both backends reject very small, blank or oversized images and can retry
alternate orientations. Large JPEGs are reduced during decoding when possible.
`OCRProcessor().process_batch(paths)` returns a result for each image in order.

### Optional Apple Vision on macOS

After `uv sync`, build the [standalone Swift helper](../scripts/vision_ocr.swift)
with a macOS 12 or newer SDK and the Swift command line tools.

```sh
swiftc -O scripts/vision_ocr.swift -o .venv/bin/expense-vision-ocr
```

Add `--ocr vision` to `prepare` for images or scanned PDF pages. `uv run`
puts the helper on `PATH`. It reads PNG pixels on standard input and returns
text and a confidence score. The helper uses the local Vision framework.
Recognition languages vary by OS version. `eng`, `chi_tra+eng` and `chi_sim+eng`
were accepted on the test Mac. The first invocation can take much longer than
a warm run. If the helper is missing, use the default `--ocr tesseract` or
rebuild the helper after recreating the environment.

### Receipt and statement rules

Receipt rules recognize common English and Chinese labels and year-first dates.
Unknown dates stay blank. Optional `--model MODEL_NAME` sends receipt text to
the local Ollama chat endpoint at `127.0.0.1:11434`. Use a locally installed
model and check the service's own privacy settings first. Printed values take
priority. Model-only suggestions get lower scores and must be checked.
Invalid responses fall back to the printed fields. The CLI does not train on
history. All confidence scores are heuristics.

The PDF reader extracts text first and tries local OCR on image-only pages.
It expects one transaction per line, a US month/day or ISO date and a final
two-decimal amount. A date without a year needs an unambiguous billing period.
Foreign amounts and references remain in `evidence`. Identical rows with
the same reference are collapsed within one statement. Repeated rows without
a reference remain visible. Bank detection is a hint. Unsupported layouts,
mixed text and image pages, and multi-line descriptions may omit transactions.
Reconcile counts and totals independently before approving.

## Customize accounts and categories

Start with the [HKD](../examples/hk.json) or [USD](../examples/us.json)
template. Replace the example account and category names with the exact names
shown in your ledger. Currency codes use three uppercase letters.

| Setting | Meaning |
| --- | --- |
| `accounts` | Maps account names to `type` and `currency`. The transaction currency must match. |
| `categories` | Maps each parent name to a list of child names. |
| `merchant_mapping` | Gives confirmed merchant aliases priority over other rules. |
| `keyword_rules` | Separates alternatives with `\|`. Conflicting matches leave the category blank. |

Matching normalizes case, spacing, accents and trailing store numbers.
Long names can fall back to a close spelling if there is one clear category.
The `config` command validates version 1 or an unversioned template, then saves
a new versioned copy. Use `--correct` to remember an explicit choice.

```sh
uv run --frozen python -m src.review config examples/hk.json \
  --output "$work/settings.json"
uv run --frozen python -m src.review config "$work/settings.json" \
  --correct "Harbour Diner" 餐飲 午餐 --output "$work/corrected.json"
```

Use the new file for later `--config` arguments. Existing drafts are unchanged.

## Use the MOZE library

The [published MOZE scheme](https://urlscheme.moze.app/) uses `moze://`.
Action parameters require Premium. Transfer prefill requires MOZE 4.4.3 or
later. `MOZEIntegrator(scheme="moze3")` supports generating legacy links.
The library validates fields and URL length. It cannot verify that an account
or category exists on the device.

```python
from src.core.moze_integrator import MOZEIntegrator

moze = MOZEIntegrator()
entry = {"amount": "19.90", "account": "Wallet", "subcategory": "Coffee"}
preview = moze.build_preview_url(entry)
expense = moze.build_expense_url({**entry, "tags": ["Lunch"], "fee": "0.10"})
income = moze.build_income_url({**entry, "subcategory": "Rebate"})
transfer = moze.build_transfer_url({
    "sourceAccount": "Bank", "targetAccount": "Wallet",
    "sourceAmount": "20.00", "subcategory": "Top Up",
})
assert all(moze.validate_url(url) for url in (preview, expense, income, transfer))
```

Building a URL does not dispatch it. `launch_moze(url)` asks the operating
system to open a preview. Direct actions can create entries immediately
and require `confirm=True`. A false return indicates a failed handoff.
Even a successful handoff does not confirm that an entry was saved.

## Verification and limits

Run `uv run --frozen python -m pytest -q` from the repository root. The tests
use fictional receipts, generated PDFs and a loopback test server. OCR tests
for each backend are skipped if the corresponding executable is absent.
HEIC testing requires `sips`.

The following checks were run on macOS on 2026-12-28. No personal records
were used. Real model inference and recording in the MOZE app were not tested.

| Check | Observed result |
| --- | --- |
| Twelve generated English receipts, including HEIC, rotation and dim light | All amounts matched. The slowest took 0.47 seconds. |
| Synthetic searchable PDFs with 50 and 120 transactions | All rows extracted. The 50-row run took 21 ms and the 120-row run took 53 ms. |
| [Amex public sample](https://online.americanexpress.com/myca/shared/summary/AccountProfile/sdo/html/SampleStatement.pdf) | 39 entries. Purchases of USD 1,387.84, interest of USD 19.84 and combined payments and credits of USD 1,530.00 reconciled. |
| [Citi sample](https://www.citibank.com/tts/solutions/commercial-cards/assets/docs/govt/Account-Statement-Memo-Statement.pdf) and [Chase sample](https://www.chase.com/content/dam/chase-ux/documents/digital/resources/paperless_statements_chase_sample.pdf) | Both had zero usable transaction rows. Neither produced false transactions. Populated versions of these layouts remain unverified. |

For a receipt check, we used the [ICDAR 2019 SROIE data](https://huggingface.co/datasets/jsdnrs/ICDAR2019-SROIE)
from the public `test` split. Earlier rows informed development. This comparison
uses the same final 61 receipts (zero-based rows 300–360) for all three inputs.
Of these, 25 large JPEGs exposed a decoding limit, which was fixed before
rerunning the entire group. Merchant comparison ignored case, punctuation
and spaces. Amounts required an exact decimal match. Missing fields counted as
misses. No language model was used.

| Input | Exact amount | Merchant | Both |
| --- | ---: | ---: | ---: |
| Annotated text grouped by line | 55/61 | 54/61 | 50/61 |
| Scans via Tesseract 5.5.5 in English | 34/61 | 29/61 | 14/61 |
| Scans via Apple Vision in English | 51/61 | 48/61 | 40/61 |

Vision's text contained the expected decimal digits in all 61 cases. The
parser left eight amounts blank and chose a different amount twice. The
largest file was 1.82 MB. Warm processing took up to 590 ms for Vision and
680 ms for Tesseract on this Mac. The first Vision test took about 46 seconds
including initialization. These measurements do not guarantee performance
on other devices, languages or layouts. Selecting the correct total from
real scans fell short of 85%, and joint field accuracy fell short of 90%.
Always verify the source receipt.

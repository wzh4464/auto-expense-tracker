# auto-expense-tracker

Turn a receipt photo, UTF-8 receipt text or a card statement PDF into a local
review file. Check the details before creating a MOZE prefill link or a CSV.
The CLI never opens MOZE or writes to a ledger.

## Try a synthetic receipt

```sh
uv sync --frozen --dev
work="$(mktemp -d)"
uv run --frozen python -m src.review prepare examples/receipt.txt \
  --config examples/hk.json --account Wallet --output "$work/review.json"
cat "$work/review.json"
```

The example shows HKD 19.90 with `approved` set to `false`. The text example
works without Tesseract or a language model. See the [review guide](docs/review.md)
for image support, configuration, approval, CSV compatibility and measured limits.

## Contributing

See the [contribution guidelines](CONTRIBUTING.md).

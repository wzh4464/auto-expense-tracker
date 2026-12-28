"""Build and validate MOZE record links without sending transactions."""

import re
import webbrowser
from datetime import datetime
from decimal import Decimal
from typing import Callable, Mapping, Optional
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

_COMMON = set("subcategory name store note tags date time reward".split())
_ENTRY = _COMMON | set(
    "amount currency account project category fee feeName bonus bonusName".split()
)
_SIDES = {
    side + suffix
    for side in ("source", "target")
    for suffix in (
        "Amount Currency Account Project Fee FeeName Bonus BonusName".split()
    )
}
_REQUIRED = {
    "expense": {"amount", "account", "subcategory"},
    "income": {"amount", "account", "subcategory"},
    "transfer": {"sourceAmount", "sourceAccount", "targetAccount", "subcategory"},
    "new": set(),
}


def _value(key: str, raw: object) -> str:
    if isinstance(raw, (tuple, list)) and key in {"tags", "reward"}:
        if any(not isinstance(x, str) or not x.strip() or "," in x for x in raw):
            raise ValueError(f"Ambiguous {key}")
        raw = ",".join(item.strip() for item in raw)
    if not isinstance(raw, (str, Decimal, float, int)) or isinstance(raw, bool):
        raise ValueError(f"Invalid type for {key}")
    value = str(raw)
    if not value.strip() or re.search(r"[\x00-\x1f\x7f]", value):
        raise ValueError(f"Blank or invalid {key}")
    value = value.strip()
    if key.lower().endswith(("amount", "fee", "bonus")):
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
            raise ValueError(f"Expected a decimal {key}")
        if key.lower().endswith("amount") and Decimal(value) <= 0:
            raise ValueError(f"Expected a positive {key}")
    if key.lower().endswith("currency") and not re.fullmatch("[A-Z]{3}", value):
        raise ValueError(f"Invalid {key} code")
    if key in {"date", "time"}:
        fmt = "%Y.%m.%d" if key == "date" else "%H:%M"
        if datetime.strptime(value, fmt).strftime(fmt) != value:
            raise ValueError(f"Invalid {key} format")
    return value


def _check_transfer(fields: Mapping[str, str], preview: bool) -> None:
    source, target = fields.get("sourceAccount"), fields.get("targetAccount")
    if source and source == target:
        raise ValueError("Transfer accounts must differ")
    left, right = fields.get("sourceCurrency"), fields.get("targetCurrency")
    amount, other = fields.get("sourceAmount"), fields.get("targetAmount")
    if left and right:
        if left != right and not (amount and (other or preview)):
            raise ValueError("Missing exchange amount")
        if left == right and amount and other and Decimal(amount) != Decimal(other):
            raise ValueError("Amounts must match for the same currency")


class MOZEIntegrator:
    """Make a MOZE link from reviewed data."""

    def __init__(self, *, scheme: str = "moze", max_length: int = 2048):
        """Choose the installed scheme and an encoded URL size budget."""
        if scheme not in ("moze", "moze3") or max_length < 1:
            raise ValueError("Invalid scheme or length limit")
        self.scheme = scheme
        self.max_length = max_length

    def _build(self, action: str, data: Mapping[str, object]) -> str:
        transfer = action == "transfer" or (
            action == "new" and bool(_SIDES.intersection(data))
        )
        allowed = _COMMON | _SIDES if transfer else _ENTRY
        if action == "income":
            allowed = allowed - {"reward"}
        if set(data) - allowed:
            raise ValueError("Unsupported fields for this MOZE action")
        fields = {k: _value(k, v) for k, v in data.items() if v is not None}
        missing = _REQUIRED[action] - fields.keys()
        if missing:
            raise ValueError("Missing " + ", ".join(sorted(missing)))
        if transfer:
            _check_transfer(fields, action == "new")
        query = urlencode(fields, quote_via=quote)
        link = f"{self.scheme}://{action}" + (f"?{query}" if query else "")
        if len(link) > self.max_length:
            raise ValueError("Encoded URL is too long, shorten the optional fields")
        return link

    def build_expense_url(self, expense_data: Mapping[str, object]) -> str:
        """Build a direct expense URL."""
        return self._build("expense", expense_data)

    def build_income_url(self, income_data: Mapping[str, object]) -> str:
        """Build a direct income URL."""
        return self._build("income", income_data)

    def build_transfer_url(self, transfer_data: Mapping[str, object]) -> str:
        """Build a direct transfer URL."""
        return self._build("transfer", transfer_data)

    def build_preview_url(self, data: Mapping[str, object]) -> str:
        """Prefill the record page, allowing missing fields for manual review."""
        return self._build("new", data)

    def validate_url(self, url: str) -> bool:
        """Check the action, encoding, size, required fields and amounts."""
        if (
            not url.isascii()
            or len(url) > self.max_length
            or re.search(r"[\x00-\x20\x7f#]|%(?![0-9a-fA-F]{2})", url)
        ):
            return False
        try:
            parts = urlsplit(url)
            if (
                parts.scheme != self.scheme
                or parts.netloc not in _REQUIRED
                or parts.path
            ):
                return False
            pairs = parse_qsl(
                parts.query,
                keep_blank_values=True,
                strict_parsing=True,
                errors="strict",
            )
            fields = dict(pairs)
            if len(fields) != len(pairs):
                return False
            self._build(parts.netloc, fields)
        except ValueError:
            return False
        return True

    def launch_moze(
        self,
        url: str,
        *,
        confirm: bool = False,
        opener: Optional[Callable[[str], bool]] = None,
    ) -> bool:
        """Dispatch only on request. Success means the OS accepted the link."""
        if not self.validate_url(url):
            raise ValueError("Invalid MOZE link")
        if urlsplit(url).netloc != "new" and confirm is not True:
            raise ValueError("Direct recording requires explicit confirmation")
        try:
            return bool((opener or webbrowser.open)(url))
        except (OSError, webbrowser.Error):
            return False

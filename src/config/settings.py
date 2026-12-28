"""Local merchant rules for a reviewed transaction."""

import os
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing_extensions import Annotated


def _key(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name).casefold()
    folded = "".join(c for c in decomposed if not unicodedata.combining(c))
    folded = re.sub(r"\s+#\d+$", "", folded.strip())
    return " ".join(re.findall(r"[^\W_]+", folded))


def _name(name: str) -> str:
    if not _key(name) or name != name.strip() or not name.isprintable():
        raise ValueError("Expected a nonblank, printable name without outer spaces")
    return name


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Account(_Strict):
    """Currency and local account type. Names must match the ledger."""

    type: str = Field(min_length=1, pattern=r"\S")
    currency: str = Field(pattern="^[A-Z]{3}$")


class Category(_Strict):
    """A pair of parent and child category names."""

    category: str
    subcategory: str


class Settings(_Strict):
    """User-editable account and category preferences."""

    version: Literal[1] = 1
    accounts: Annotated[Dict[str, Account], Field(min_length=1)]
    categories: Annotated[Dict[str, List[str]], Field(min_length=1)]
    merchant_mapping: Annotated[Dict[str, Category], Field(default_factory=dict)]
    keyword_rules: Annotated[Dict[str, Category], Field(default_factory=dict)]

    @model_validator(mode="after")
    def check_rules(self) -> "Settings":
        """Reject missing targets, ambiguous merchant aliases and empty keywords."""
        for name in self.accounts:
            _name(name)
        for parent, children in self.categories.items():
            _name(parent)
            if not children or len({_name(c) for c in children}) != len(children):
                raise ValueError("Each parent needs distinct subcategories")
        rule_groups = ((self.merchant_mapping, False), (self.keyword_rules, True))
        for rules, split in rule_groups:
            seen = set()
            for label, pair in rules.items():
                if pair.subcategory not in self.categories.get(pair.category, []):
                    raise ValueError("Rule references an unknown subcategory")
                for term in label.split("|") if split else [label]:
                    key = _key(_name(term))
                    if key in seen:
                        raise ValueError("Duplicate rule after normalization")
                    seen.add(key)
        return self

    @classmethod
    def load(cls, path: Path) -> "Settings":
        """Read v1 or an unversioned configuration. Preserve the input file."""
        return cls.model_validate_json(path.read_bytes())

    def save(self, path: Path) -> None:
        """Export a versioned copy without overwriting an existing file."""
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(self.model_dump_json(indent=2) + "\n")

    def corrected(self, merchant: str, category: str, subcategory: str) -> "Settings":
        """Return a new configuration with one explicitly confirmed correction."""
        data = self.model_dump()
        aliases = data["merchant_mapping"]
        old = next((k for k in aliases if _key(k) == _key(merchant)), merchant)
        aliases[old] = {"category": category, "subcategory": subcategory}
        return Settings.model_validate(data)

    def suggest(self, merchant: str) -> Optional[Category]:
        """Prioritize confirmed merchants, then keywords, then close spellings."""
        key = _key(merchant)
        aliases = {_key(name): pair for name, pair in self.merchant_mapping.items()}
        if key in aliases:
            return aliases[key]
        found = set()
        for words, pair in self.keyword_rules.items():
            for word in words.split("|"):
                token = _key(word)
                match = f" {token} " in f" {key} " if token.isascii() else token in key
                if match:
                    found.add(pair)
        if found:
            return next(iter(found)) if len(found) == 1 else None
        if len(key) >= 8:
            matches = {
                pair
                for name, pair in aliases.items()
                if SequenceMatcher(None, name, key).ratio() >= 0.92
            }
            if len(matches) == 1:
                return next(iter(matches))
        return None

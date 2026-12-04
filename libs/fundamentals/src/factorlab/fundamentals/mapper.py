"""Concept mappers: one vendor taxonomy -> canonical metrics (ADR-0019, F-052).

:class:`ConceptMapper` is the abstract layer between a statements vendor and everything
downstream. :class:`UsGaapMapper` reads SEC XBRL (us-gaap / dei) facts; a later EODHD or
FMP statements feed gets its own mapper over its own field names, and models never see
the difference.

``map`` is stateless and pure: given the facts known at one moment (the latest version of
each reported value), it returns every canonical value they support, with the
single-quarter, TTM and formula derivations applied. Point-in-time history is built on top
by :func:`factorlab.fundamentals.standardize.standardize_history`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from importlib import resources
from typing import ClassVar

import yaml

from factorlab.fundamentals.model import Basis, ReportedFact, StandardizedFact
from factorlab.fundamentals.periods import FiscalCalendar, contiguous, months

# Bump whenever concepts_us_gaap.yaml or the derivation rules change output.
MAPPING_VERSION = "us-gaap-1"


@dataclass(frozen=True, slots=True)
class ConceptSpec:
    metric: str
    statement: str
    kind: str  # 'duration' | 'instant'
    unit: str  # 'currency' | 'per_share' | 'shares' | 'ratio'
    tags: tuple[str, ...]
    additive: bool = True
    formula: tuple[tuple[int, str], ...] = ()
    partial: bool = False


def load_concepts(text: str, *, default_taxonomy: str) -> dict[str, ConceptSpec]:
    raw = yaml.safe_load(text)["metrics"]
    specs: dict[str, ConceptSpec] = {}
    for metric, body in raw.items():
        tags = tuple(
            tag if ":" in tag else f"{default_taxonomy}:{tag}" for tag in body.get("tags") or ()
        )
        formula = tuple((int(sign), str(term)) for sign, term in body.get("formula") or ())
        specs[metric] = ConceptSpec(
            metric=metric,
            statement=body["statement"],
            kind=body["kind"],
            unit=body["unit"],
            tags=tags,
            additive=bool(body.get("additive", True)),
            formula=formula,
            partial=bool(body.get("partial", False)),
        )
    for spec in specs.values():
        unknown = [term for _, term in spec.formula if term not in specs]
        if unknown:
            raise ValueError(f"{spec.metric}: formula names unknown metrics {unknown}")
    return specs


@dataclass(slots=True)
class _Value:
    value: Decimal
    start: date | None
    method: str
    tags: tuple[str, ...]
    inputs: list[ReportedFact] = field(default_factory=list)

    @property
    def last(self) -> ReportedFact:
        return max(self.inputs, key=lambda f: (f.accepted_at, f.filing))


_Key = tuple[Basis, date]  # (basis, period_end)


class ConceptMapper(ABC):
    """Capability: map one vendor taxonomy's reported facts to canonical metrics."""

    taxonomies: ClassVar[frozenset[str]]
    version: ClassVar[str]

    @property
    @abstractmethod
    def metrics(self) -> Mapping[str, ConceptSpec]:
        """The canonical metrics this mapper can produce."""

    @abstractmethod
    def map(self, facts: Sequence[ReportedFact]) -> Sequence[StandardizedFact]:
        """Facts known at one moment (one entity, latest version each) -> canonical values."""


class UsGaapMapper(ConceptMapper):
    taxonomies: ClassVar[frozenset[str]] = frozenset({"us-gaap", "dei"})
    version: ClassVar[str] = MAPPING_VERSION

    def __init__(self, concepts: Mapping[str, ConceptSpec] | None = None) -> None:
        if concepts is None:
            text = (
                resources.files("factorlab.fundamentals")
                .joinpath("concepts_us_gaap.yaml")
                .read_text(encoding="utf-8")
            )
            concepts = load_concepts(text, default_taxonomy="us-gaap")
        self._specs = dict(concepts)
        self._wanted = {tag for spec in self._specs.values() for tag in spec.tags}

    @property
    def metrics(self) -> Mapping[str, ConceptSpec]:
        return self._specs

    # -- helpers ------------------------------------------------------------------

    @staticmethod
    def _currency(facts: Iterable[ReportedFact]) -> str | None:
        counts = Counter(
            f.unit for f in facts if len(f.unit) == 3 and f.unit.isalpha() and f.unit.isupper()
        )
        return counts.most_common(1)[0][0] if counts else None

    @staticmethod
    def _unit_ok(spec: ConceptSpec, unit: str, currency: str | None) -> bool:
        if spec.unit == "currency":
            return unit == currency
        if spec.unit == "per_share":
            return unit == f"{currency}/shares"
        if spec.unit == "shares":
            return unit == "shares"
        return unit == "pure"

    def _tag_series(self, spec: ConceptSpec, facts: list[ReportedFact]) -> dict[_Key, _Value]:
        """One tag's values by (basis, end), with year-to-date differences for quarters."""
        out: dict[_Key, _Value] = {}
        if spec.kind == "instant":
            for f in facts:
                if f.period_start is None:
                    out[("instant", f.period_end)] = _Value(
                        f.value, None, "reported", (f.tag,), [f]
                    )
            return out
        cumulative: dict[date, dict[int, ReportedFact]] = defaultdict(dict)
        for f in facts:
            if f.period_start is None:
                continue
            span = months(f.period_start, f.period_end)
            if span is None:
                continue
            if span == 3:
                out[("quarter", f.period_end)] = _Value(
                    f.value, f.period_start, "reported", (f.tag,), [f]
                )
            if span == 12:
                out[("annual", f.period_end)] = _Value(
                    f.value, f.period_start, "reported", (f.tag,), [f]
                )
            cumulative[f.period_start][span] = f
        if not spec.additive:
            return out
        for by_span in cumulative.values():
            for shorter, longer in ((3, 6), (6, 9), (9, 12)):
                a, b = by_span.get(shorter), by_span.get(longer)
                if a is None or b is None or ("quarter", b.period_end) in out:
                    continue
                out[("quarter", b.period_end)] = _Value(
                    b.value - a.value,
                    a.period_end + timedelta(days=1),
                    "fy_minus_9m" if longer == 12 else "ytd_difference",
                    (b.tag,) if a.tag == b.tag else (b.tag, a.tag),
                    [a, b],
                )
        return out

    @staticmethod
    def _ttm(quarters: dict[_Key, _Value]) -> dict[_Key, _Value]:
        ordered = sorted(
            ((end, v) for (basis, end), v in quarters.items() if basis == "quarter"),
            key=lambda item: item[0],
        )
        out: dict[_Key, _Value] = {}
        for i in range(3, len(ordered)):
            window = ordered[i - 3 : i + 1]
            if any(v.start is None for _, v in window):
                continue
            if not all(
                contiguous(window[j][0], window[j + 1][1].start)  # type: ignore[arg-type]
                for j in range(3)
            ):
                continue
            values = [v for _, v in window]
            out[("ttm", window[-1][0])] = _Value(
                sum((v.value for v in values), Decimal(0)),
                values[0].start,
                "sum_4q",
                tuple(dict.fromkeys(t for v in values for t in v.tags)),
                [f for v in values for f in v.inputs],
            )
        return out

    # -- map ----------------------------------------------------------------------

    def map(self, facts: Sequence[ReportedFact]) -> Sequence[StandardizedFact]:
        if not facts:
            return []
        entities = {f.entity for f in facts}
        if len(entities) != 1:
            raise ValueError(f"map() takes one entity at a time, got {len(entities)}")
        [entity] = entities
        currency = self._currency(facts)
        calendar = FiscalCalendar.from_periods((f.period_start, f.period_end) for f in facts)
        by_tag: dict[str, list[ReportedFact]] = defaultdict(list)
        for f in facts:
            if f.tag in self._wanted:
                by_tag[f.tag].append(f)

        series: dict[str, dict[_Key, _Value]] = {}
        for metric, spec in self._specs.items():
            merged: dict[_Key, _Value] = {}
            for tag in spec.tags:  # first candidate wins per period
                usable = [f for f in by_tag.get(tag, ()) if self._unit_ok(spec, f.unit, currency)]
                for key, value in self._tag_series(spec, usable).items():
                    merged.setdefault(key, value)
            if spec.kind == "duration" and spec.additive:
                merged.update({k: v for k, v in self._ttm(merged).items() if k not in merged})
            series[metric] = merged

        # Formula fallbacks, repeated until nothing new appears (formulas may chain).
        formulas = [spec for spec in self._specs.values() if spec.formula]
        for _ in range(len(formulas) + 1):
            added = False
            for spec in formulas:
                own = series[spec.metric]
                keys: set[_Key] = set[_Key]().union(
                    *(series[term].keys() for _, term in spec.formula)
                )
                for key in keys - own.keys():
                    terms = [(sign, series[term].get(key)) for sign, term in spec.formula]
                    if terms[0][1] is None:
                        continue
                    if not spec.partial and any(v is None for _, v in terms):
                        continue
                    present = [(sign, v) for sign, v in terms if v is not None]
                    own[key] = _Value(
                        sum((sign * v.value for sign, v in present), Decimal(0)),
                        present[0][1].start,
                        "formula",
                        tuple(dict.fromkeys(t for _, v in present for t in v.tags)),
                        [f for _, v in present for f in v.inputs],
                    )
                    added = True
            if not added:
                break

        out: list[StandardizedFact] = []
        for metric, values in series.items():
            spec = self._specs[metric]
            for (basis, end), v in sorted(values.items(), key=lambda kv: (kv[0][1], kv[0][0])):
                last = v.last
                out.append(
                    StandardizedFact(
                        entity=entity,
                        metric=metric,
                        basis=basis,
                        period_end=end,
                        period_start=v.start,
                        value=v.value,
                        unit=spec.unit,
                        currency=currency if spec.unit in ("currency", "per_share") else None,
                        statement=spec.statement,
                        fiscal_year=calendar.fiscal_year(end),
                        fiscal_quarter=calendar.fiscal_quarter(end) if basis == "quarter" else None,
                        method=v.method,
                        source_tags=v.tags,
                        filing=last.filing,
                        as_of=last.accepted_at,
                    )
                )
        return out


_MAPPERS: dict[str, type[ConceptMapper]] = {"us-gaap": UsGaapMapper}


def mapper_for(taxonomy: str) -> ConceptMapper:
    """The mapper registered for a statements source's primary taxonomy."""
    try:
        return _MAPPERS[taxonomy]()
    except KeyError:
        raise KeyError(f"no ConceptMapper for taxonomy {taxonomy!r}") from None


def register_mapper(taxonomy: str, cls: type[ConceptMapper]) -> None:
    _MAPPERS[taxonomy] = cls


__all__ = [
    "MAPPING_VERSION",
    "ConceptMapper",
    "ConceptSpec",
    "UsGaapMapper",
    "load_concepts",
    "mapper_for",
    "register_mapper",
]

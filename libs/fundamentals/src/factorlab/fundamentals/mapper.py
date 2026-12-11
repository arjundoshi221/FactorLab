"""Concept mappers: one vendor taxonomy -> canonical metrics (ADR-0019, F-052).

:class:`ConceptMapper` is the abstract layer between a statements vendor and everything
downstream. :class:`YamlConceptMapper` implements it over a packaged concepts YAML (tag
priority, units, derivations); :class:`UsGaapMapper` is the one for SEC XBRL (us-gaap /
dei) facts, and an Ind-AS or EODHD mapper is another subclass naming its own YAML, so
models never see the difference.

``map`` is stateless and pure: given the facts known at one moment (the latest version of
each reported value), it returns every canonical value they support, with the
single-quarter, TTM and formula derivations applied. Point-in-time history is built on top
by :func:`factorlab.fundamentals.standardize.standardize_history`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from importlib import resources
from typing import ClassVar

import yaml

from factorlab.fundamentals.model import Basis, ReportedFact, StandardizedFact
from factorlab.fundamentals.periods import FiscalCalendar, contiguous, months

# Bump whenever concepts_us_gaap.yaml or the derivation rules change output.
MAPPING_VERSION = "us-gaap-1"
# Bump whenever concepts_ind_as.yaml, IndAsMapper or the derivation rules change output.
IND_AS_MAPPING_VERSION = "ind-as-1"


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


class YamlConceptMapper(ConceptMapper):
    """A mapper driven by a packaged concepts YAML; subclasses name the file.

    Subclasses set ``concepts_file`` (a resource of ``factorlab.fundamentals``),
    ``default_taxonomy`` (prefix for unqualified tags in it), ``taxonomies`` and
    ``version``. The derivations (year-to-date differences, TTM, formulas, dominant
    currency) are shared by every taxonomy.
    """

    concepts_file: ClassVar[str]
    default_taxonomy: ClassVar[str]

    def __init__(self, concepts: Mapping[str, ConceptSpec] | None = None) -> None:
        if concepts is None:
            text = (
                resources.files("factorlab.fundamentals")
                .joinpath(self.concepts_file)
                .read_text(encoding="utf-8")
            )
            concepts = load_concepts(text, default_taxonomy=self.default_taxonomy)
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

    def _calendar(self, facts: Sequence[ReportedFact]) -> FiscalCalendar:
        """The fiscal calendar the labels come from (default: the 12-month periods)."""
        return FiscalCalendar.from_periods((f.period_start, f.period_end) for f in facts)

    # -- map ----------------------------------------------------------------------

    def map(self, facts: Sequence[ReportedFact]) -> Sequence[StandardizedFact]:
        if not facts:
            return []
        entities = {f.entity for f in facts}
        if len(entities) != 1:
            raise ValueError(f"map() takes one entity at a time, got {len(entities)}")
        [entity] = entities
        currency = self._currency(facts)
        calendar = self._calendar(facts)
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


class UsGaapMapper(YamlConceptMapper):
    """SEC XBRL facts (us-gaap / dei) over ``concepts_us_gaap.yaml``."""

    concepts_file: ClassVar[str] = "concepts_us_gaap.yaml"
    default_taxonomy: ClassVar[str] = "us-gaap"
    taxonomies: ClassVar[frozenset[str]] = frozenset({"us-gaap", "dei"})
    version: ClassVar[str] = MAPPING_VERSION


class IndAsMapper(YamlConceptMapper):
    """NSE/SEBI results XBRL (Ind-AS) over ``concepts_ind_as.yaml`` (F-056, ADR-0021).

    Indian companies file consolidated and standalone results side by side; the NSE
    source tags them ``ind-as`` and ``ind-as-sa``. One company is mapped on one basis:
    consolidated whenever any consolidated fact is known at that moment, standalone
    otherwise (a company without subsidiaries files only standalone). Mixing the two
    would sum quarters from different reporting entities into one TTM.
    """

    concepts_file: ClassVar[str] = "concepts_ind_as.yaml"
    default_taxonomy: ClassVar[str] = "ind-as"
    taxonomies: ClassVar[frozenset[str]] = frozenset({"ind-as", "ind-as-sa"})
    version: ClassVar[str] = IND_AS_MAPPING_VERSION
    STANDALONE: ClassVar[str] = "ind-as-sa"

    def _calendar(self, facts: Sequence[ReportedFact]) -> FiscalCalendar:
        """Year ends from annual periods, plus those implied by year-to-date periods.

        Every SEBI results filing reports year-to-date flows that start on the first day
        of the fiscal year, so its year end (start + 1 year - 1 day) is known from the
        first quarter on; US filers have to wait for their first 10-K. Indian fiscal
        years are a fixed calendar (almost always April to March), so the latest year end
        is repeated over every year the facts span: an old filing that reports only its
        quarter is labelled too, rather than against the next known year end.
        """
        ends = set(super()._calendar(facts).year_ends)
        for f in facts:
            if f.period_start is not None and months(f.period_start, f.period_end) in (6, 9):
                ends.add(_day_before_next_year(f.period_start))
        if not ends:
            return FiscalCalendar(())
        anchor = max(ends)
        years = range(min(f.period_end for f in facts).year, max(ends).year + 1)
        return FiscalCalendar({*ends, *(_same_day(anchor, year) for year in years)})

    def map(self, facts: Sequence[ReportedFact]) -> Sequence[StandardizedFact]:
        consolidated = [f for f in facts if f.taxonomy == self.default_taxonomy]
        if consolidated:
            return super().map(consolidated)
        standalone = [
            replace(f, tag=f"{self.default_taxonomy}:{f.concept}")
            for f in facts
            if f.taxonomy == self.STANDALONE
        ]
        return super().map(standalone)


def _day_before_next_year(start: date) -> date:
    return _same_day(start, start.year + 1) - timedelta(days=1)


def _same_day(day: date, year: int) -> date:
    """``day`` moved to ``year`` (29 February becomes 28 February)."""
    return date(year, day.month, min(day.day, 28 if day.month == 2 else day.day))


_MAPPERS: dict[str, type[ConceptMapper]] = {"us-gaap": UsGaapMapper, "ind-as": IndAsMapper}


def mapper_for(taxonomy: str) -> ConceptMapper:
    """The mapper registered for a statements source's primary taxonomy."""
    try:
        return _MAPPERS[taxonomy]()
    except KeyError:
        raise KeyError(f"no ConceptMapper for taxonomy {taxonomy!r}") from None


def register_mapper(taxonomy: str, cls: type[ConceptMapper]) -> None:
    _MAPPERS[taxonomy] = cls


__all__ = [
    "IND_AS_MAPPING_VERSION",
    "MAPPING_VERSION",
    "ConceptMapper",
    "ConceptSpec",
    "IndAsMapper",
    "UsGaapMapper",
    "YamlConceptMapper",
    "load_concepts",
    "mapper_for",
    "register_mapper",
]

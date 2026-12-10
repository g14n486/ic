"""Transparent lexicon of clearly non-economics topics, used to screen for homonym works.

Why a lexicon of what is *foreign* instead of a list of what is relevant: OpenAlex topic
names for economics are specific ("Monetary Policy and Economic Impact", "Labor market
dynamics and wage inequality") and a relevant-term whitelist rejects most of them. A
whitelist version of this screen labelled 718 of 822 topic-bearing works as off-topic,
almost all of them economics. Clearly clinical, laboratory and engineering vocabulary is
a far narrower, higher-precision signal, and every match is shown to the reviewer.

This is a screening aid with known limits: it misses off-topic works whose topic names use
none of these stems (false negatives) and may flag a legitimate cross-disciplinary paper
(false positives). Precision must be measured on the gold set before it is relied upon.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Stems matched at a word start, so "surg" matches "surgical" but not "insurgent".
NON_ECONOMICS_STEMS: dict[str, tuple[str, ...]] = {
    "clinical medicine": (
        "cancer", "carcinom", "tumor", "tumour", "oncolog", "surg", "endoscop", "colorectal", "anorectal",
        "rectal", "gastro", "intestin", "bowel", "hepat", "cardiac", "cardio", "arrhythm", "anesthe",
        "dental", "tooth", "periodont", "orthop", "ophthalm", "dermat", "patient", "therap", "pelvic floor",
        "prostate", "urolog", "obstetric", "pediatric",
    ),
    "infectious disease & pharmacology": (
        "infect", "virus", "viral", "bacteri", "mycolog", "parasit", "vaccin", "pharmacolog", "antibiotic",
    ),
    "biology & biochemistry": (
        "protein", "enzyme", "molecul", "electrophysiolog", "endocrin", "hormon", "testosterone", "genetic factors",
    ),
    "chemistry, materials & engineering": (
        "polymer", "nanomaterial", "catalys", "hydroxide", "spectroscop", "chromatograph", "crystal",
        "machining", "welding", "semiconductor", "food chemistry", "food composition",
        "nutrient",
    ),
}

# If the topic text also contains one of these, it is treated as economics of the subject
# (e.g. "Economic evaluation of cancer treatment") and is not flagged.
ECONOMICS_CONTEXT_STEMS: tuple[str, ...] = (
    "econom", "financ", "fiscal", "monetary", "labor", "labour", "wage", "poverty", "inequality",
    "policy", "polic", "price", "market", "insurance", "cost", "tax",
)


def _compile(stems: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"\b(" + "|".join(re.escape(stem) for stem in stems) + ")", re.IGNORECASE)


_NON_ECONOMICS = _compile(tuple(stem for group in NON_ECONOMICS_STEMS.values() for stem in group))
_ECONOMICS_CONTEXT = _compile(ECONOMICS_CONTEXT_STEMS)


def find_non_economics_terms(*texts: str | None) -> tuple[str, ...]:
    """Return the non-economics stems found in the topic text, or none if economics context is present."""
    combined = " ".join(text for text in texts if text)
    if not combined.strip() or _ECONOMICS_CONTEXT.search(combined):
        return ()
    return tuple(sorted({match.group(1).lower() for match in _NON_ECONOMICS.finditer(combined)}))


def has_topic_text(*texts: str | None) -> bool:
    return any(text and text.strip() for text in texts)


# --- Career text (education/employment records) -------------------------------------------------
#
# Career text comes from ORCID records and is mostly Portuguese or Spanish ("Doutorado em
# Dentística", "Licenciado en Biologia"), unlike OpenAlex topic names. It therefore has its own
# accent-folded, multilingual lexicon, kept apart from the work-topic lexicon above so that
# changing it never shifts the work-level screening baseline.
#
# The vocabulary is limited to the domains where homonyms were actually observed (health, life
# sciences, chemistry, food/agronomy). Physics and engineering are deliberately left out: many
# economists have those backgrounds, and flagging them would mostly produce false alarms.

CAREER_NON_ECONOMICS_STEMS: tuple[str, ...] = (
    "odontolog", "dentist", "dental", "medicin", "medical", "enfermag", "nursing", "veterin",
    "farmac", "pharmac", "fisioterap", "fonoaudiolog", "nutricao", "psicolog", "psycholog",
    "biolog", "bioquim", "biochem", "genetic", "quimic", "chemistry", "agronom", "zootecn",
    "ciencia dos alimentos", "food science", "tecnologia de alimentos",
)
CAREER_ECONOMICS_STEMS: tuple[str, ...] = (
    "econom", "administra", "contabil", "accounting", "atuari", "actuar", "financ", "business",
    "public policy", "politica publica",
)
CAREER_ECONOMICS_TOKENS: tuple[str, ...] = ("fea", "fipe")


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


_CAREER_NON_ECONOMICS = _compile(CAREER_NON_ECONOMICS_STEMS)
_CAREER_ECONOMICS_STEM = _compile(CAREER_ECONOMICS_STEMS)
_CAREER_ECONOMICS_TOKEN = re.compile(r"\b(" + "|".join(CAREER_ECONOMICS_TOKENS) + r")\b")


@dataclass(frozen=True)
class CareerReading:
    non_economics_terms: tuple[str, ...]
    economics_terms: tuple[str, ...]

    @property
    def has_text(self) -> bool:
        return bool(self.non_economics_terms or self.economics_terms)


def read_career_text(*texts: str | None) -> CareerReading:
    """Find economics and non-economics vocabulary in education/employment text (accent-insensitive)."""
    folded = _fold(" ".join(text for text in texts if text))
    non_economics = {m.group(1) for m in _CAREER_NON_ECONOMICS.finditer(folded)}
    economics = {m.group(1) for m in _CAREER_ECONOMICS_STEM.finditer(folded)}
    economics |= {m.group(1) for m in _CAREER_ECONOMICS_TOKEN.finditer(folded)}
    return CareerReading(tuple(sorted(non_economics)), tuple(sorted(economics)))

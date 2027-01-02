"""HUGUR Local AI Text Detection, Humanization, Grammar & Plagiarism Engine.

Compatibility facade re-exporting public and internal symbols from
``research._humanizer_engine_pkg``.
"""

from __future__ import annotations

from research._facade_utils import enable_facade_patch_propagation
from research._humanizer_engine_pkg import (
    checkers as _checkers,
)
from research._humanizer_engine_pkg import (
    detectors as _detectors,
)
from research._humanizer_engine_pkg import (
    humanizer as _humanizer,
)
from research._humanizer_engine_pkg import (
    semantic_guard as _semantic_guard,
)
from research._humanizer_engine_pkg import (
    text_utils as _text_utils,
)
from research._humanizer_engine_pkg.checkers import (
    GrammarChecker,
    PlagiarismChecker,
)
from research._humanizer_engine_pkg.detectors import (
    FEATURE_CALIBRATION,
    FEATURE_WEIGHTS,
    AIDetector,
    PyODStylometricScorer,
)
from research._humanizer_engine_pkg.humanizer import TextHumanizer
from research._humanizer_engine_pkg.semantic_guard import (
    MODAL_CERTAINTY,
    MODAL_UNCERTAINTY,
    NEGATION_WORDS,
    SemanticGuard,
    SemanticVerification,
)
from research._humanizer_engine_pkg.text_utils import (
    ADJ_NOUN_PAIR_RE,
    AI_BUZZWORD_REPLACEMENTS,
    CHAT_LEFTOVERS_RE,
    CJK_AI_REPLACEMENTS,
    CJK_CHAR_RE,
    CJK_NEGATIVE_PARALLEL_RE,
    CONTRACTIONS_MAP,
    FORCED_TRIAD_RE,
    FORMAL_CONNECTOR_STARTERS,
    GRAND_CLOSERS_RE,
    NBSP_CHARS,
    NEGATIVE_PARALLELISM_RE,
    NOMINALIZATION_PATTERNS,
    PARTICIPIAL_OPENER_RE,
    PARTICIPIAL_TAIL_DETECT_RE,
    PARTICIPLE_SPLIT_RE,
    PARTICIPLE_TAIL_MAP,
    PASSIVE_BE_RE,
    STAGED_OPENERS_RE,
    SUPERFICIAL_PARTICIPLE_RE,
    VAGUE_ATTRIBUTION_RE,
    WITH_PARTICIPLE_TAIL_RE,
    ZERO_WIDTH_CHARS,
    OllamaLogprobScorer,
    compute_zippy_metrics,
    scrub_watermarks,
    split_sentences,
    strip_llm_artifacts,
    tokenize_words,
)

__all__ = [
    "ADJ_NOUN_PAIR_RE",
    "AI_BUZZWORD_REPLACEMENTS",
    "AIDetector",
    "CHAT_LEFTOVERS_RE",
    "CJK_AI_REPLACEMENTS",
    "CJK_CHAR_RE",
    "CJK_NEGATIVE_PARALLEL_RE",
    "CONTRACTIONS_MAP",
    "FEATURE_CALIBRATION",
    "FEATURE_WEIGHTS",
    "FORCED_TRIAD_RE",
    "FORMAL_CONNECTOR_STARTERS",
    "GRAND_CLOSERS_RE",
    "GrammarChecker",
    "MODAL_CERTAINTY",
    "MODAL_UNCERTAINTY",
    "NBSP_CHARS",
    "NEGATION_WORDS",
    "NEGATIVE_PARALLELISM_RE",
    "NOMINALIZATION_PATTERNS",
    "OllamaLogprobScorer",
    "PARTICIPLE_SPLIT_RE",
    "PARTICIPLE_TAIL_MAP",
    "PARTICIPIAL_OPENER_RE",
    "PARTICIPIAL_TAIL_DETECT_RE",
    "PASSIVE_BE_RE",
    "PlagiarismChecker",
    "PyODStylometricScorer",
    "STAGED_OPENERS_RE",
    "SUPERFICIAL_PARTICIPLE_RE",
    "SemanticGuard",
    "SemanticVerification",
    "TextHumanizer",
    "VAGUE_ATTRIBUTION_RE",
    "WITH_PARTICIPLE_TAIL_RE",
    "ZERO_WIDTH_CHARS",
    "compute_zippy_metrics",
    "scrub_watermarks",
    "split_sentences",
    "strip_llm_artifacts",
    "tokenize_words",
]

enable_facade_patch_propagation(
    __name__,
    (_text_utils, _semantic_guard, _detectors, _humanizer, _checkers),
)

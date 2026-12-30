"""Meaning-Preserving AI Text Humanizer & PyOD-Inspired AI Detector (v2).

Synthesizes four reference methodologies plus local neural logprob scoring:
1. blader/humanizer: WikiProject AI Cleanup tell taxonomy (negative parallelisms,
   forced triads, staged openers, grand closers, em-dash spam, superficial
   participle tails, stacked adjective-noun pairs, voice matching, and 180+
   AI buzzwords/cliches).
2. AhmadHassan-BTed/Turnitout-Humanizer: Zero-hallucination deterministic
   restructuring, zero-width watermark scrubbing, ZipPy cross-compression
   entropy, syntactic clause inversion, collocation disruption, and
   protected-span locking.
3. op7418/Humanizer-zh: Strict semantic-invariant hierarchy (preserve facts,
   negations, epistemic modality, proper entities, and scope), selective
   editing, post-edit diff verification, and CJK AI-pattern rules.
4. yzhao062/pyod: Unsupervised outlier detection mathematics (ECOD empirical
   tail scoring, COPOD skewness-adjusted copula tails, Cosine-KNN centroid
   margin, plus SciPy per-sentence outlier dispersion) fused with local
   Ollama token-logprob predictability (Fast-DetectGPT curvature spirit).
"""

from __future__ import annotations

import bisect
import hashlib
import json
import lzma
import math
import re
import statistics
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

try:
    import numpy as _np  # type: ignore
except Exception:  # pragma: no cover - stdlib fallback always supported
    _np = None

try:
    from scipy import stats as _scipy_stats  # type: ignore
except Exception:  # pragma: no cover
    _scipy_stats = None


# ---------------------------------------------------------------------------
# 1. Watermark & Tracking Character Scrubbing (Turnitout-Humanizer)
# ---------------------------------------------------------------------------

ZERO_WIDTH_CHARS: dict[str, str] = {
    "\u200b": "ZERO WIDTH SPACE",
    "\u200c": "ZERO WIDTH NON-JOINER",
    "\u200d": "ZERO WIDTH JOINER",
    "\u200e": "LEFT-TO-RIGHT MARK",
    "\u200f": "RIGHT-TO-LEFT MARK",
    "\u202a": "LRE",
    "\u202b": "RLE",
    "\u202c": "PDF",
    "\u202d": "LRO",
    "\u202e": "RLO",
    "\u2060": "WORD JOINER",
    "\u2061": "FUNCTION APPLICATION",
    "\u2062": "INVISIBLE TIMES",
    "\u2063": "INVISIBLE SEPARATOR",
    "\u2064": "INVISIBLE PLUS",
    "\ufeff": "BOM / ZERO WIDTH NO-BREAK SPACE",
    "\u00ad": "SOFT HYPHEN",
    "\u180e": "MONGOLIAN VOWEL SEPARATOR",
}

NBSP_CHARS = ("\u00a0", "\u2007", "\u202f", "\u2002", "\u2003", "\u2009", "\u200a")


def scrub_watermarks(text: str) -> tuple[str, dict[str, Any]]:
    """Strip invisible Unicode watermarks and normalize tracking spaces."""
    if not text:
        return "", {
            "total_removed": 0,
            "zero_width_removed": 0,
            "nbsp_normalized": 0,
            "kinds": [],
        }

    zw_counts: dict[str, int] = {}
    out_chars: list[str] = []
    nbsp_count = 0

    for ch in text:
        if ch in ZERO_WIDTH_CHARS:
            name = ZERO_WIDTH_CHARS[ch]
            zw_counts[name] = zw_counts.get(name, 0) + 1
            continue
        if ch in NBSP_CHARS:
            nbsp_count += 1
            out_chars.append(" ")
            continue
        out_chars.append(ch)

    cleaned = "".join(out_chars)
    zw_total = sum(zw_counts.values())
    return cleaned, {
        "total_removed": zw_total + nbsp_count,
        "zero_width_removed": zw_total,
        "nbsp_normalized": nbsp_count,
        "kinds": sorted(zw_counts.keys()),
    }


def strip_llm_artifacts(text: str) -> str:
    """Remove <think> traces, markdown fences, preambles, and trailing meta-notes."""
    s = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE).strip()
    preamble_rx = re.compile(
        r"^(?:(?:sure|certainly|of\s+course|alright|okay|ok)[,!\s-]+)?(?:here(?:'s| is)|below\s+is)\s+"
        r"(?:a|the|your)?\s*(?:rewritten|humanized|revised|updated|paraphrased|edited|improved)\b[^:\n]{0,120}:\s*",
        re.IGNORECASE | re.MULTILINE,
    )
    s = preamble_rx.sub("", s).strip()
    s = re.sub(
        r"^```(?:text|markdown|prose)?\s*|\s*```$", "", s, flags=re.IGNORECASE
    ).strip()
    # Strip trailing LLM self-commentary ("Changes made: ...", "I followed the strategy...")
    s = re.sub(
        r"\s*(?:Changes made|Key changes|Notes?|Explanation|What I changed)\s*:\s*[\s\S]*$",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s = re.sub(
        r"\s*I\s+(?:followed|applied|used|kept)\s+the\s+(?:strategy|rules|guidelines|instructions)\b[\s\S]*$",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    # Collapse accidental single mid-paragraph newlines from LLMs while keeping double-newline paragraph breaks
    s = re.sub(r"(?<!\n)\n(?!\n)", " ", s)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()
    return s


# ---------------------------------------------------------------------------
# 2. ZipPy Reference Corpora (Cross-Compression Perplexity Proxy)
# ---------------------------------------------------------------------------

_AI_REFERENCE_CORPUS = (
    b"It is worth noting that modern systems play a crucial role in today's ever-evolving "
    b"technological landscape. Moreover, these robust and seamless solutions leverage multifaceted "
    b"frameworks to bolster performance and foster innovation. Furthermore, it is essential to "
    b"delve into the intricate complexities of these paradigms, ensuring optimal outcomes and "
    b"paving the way for transformative advancements. Additionally, organizations must navigate "
    b"a wide range of challenges in order to unlock their full potential. Ultimately, this serves "
    b"as a testament to how cutting-edge methodologies bridge the gap between theory and practice. "
    b"Elephants are the largest land animals on Earth, admired across cultures for their immense "
    b"strength, notable intelligence, and deep family bonds. Roaming the savannas, forests, and "
    b"grasslands of Africa and Asia, these magnificent mammals have captured the human imagination "
    b"for centuries. Beyond their towering size and gentle presence, they play an irreplaceable role "
    b"in maintaining the balance of the natural world. Today, there are three recognized species, "
    b"easily identified by massive ears and towering frames. Habitat loss caused by expanding "
    b"agriculture, settlements, and infrastructure has cut off traditional migration corridors, "
    b"forcing herds into smaller, isolated areas while sustaining biodiversity across vast landscapes."
)

_HUMAN_REFERENCE_CORPUS = (
    b"I tried running the build twice before lunch, and both attempts stalled on the same dependency "
    b"mismatch. Once we pinned the older wheel, compile time fell from four minutes to thirty-eight "
    b"seconds. That still feels sluggish on a laptop, though nobody on the team wants to rewrite the "
    b"parser right now. Earlier in the week, Sara noticed the logs were dropping timestamps whenever "
    b"two workers flushed at once. We patched it with a plain file lock. Is it pretty? Not really, "
    b"but it held steady through Friday's load test without a single dropped row. Next Tuesday we'll "
    b"check whether the cache stays warm overnight or needs a smaller batch window. "
    b"Walking out behind the ridge at dawn, you mostly hear wind in dry grass before any birds wake "
    b"up. My boots were soaked by seven. Still beats sitting in traffic on the bypass, honestly, even "
    b"when the fog hides half the trail markers and you have to double back near the creek."
)

_AI_REF_LZMA_LEN = len(lzma.compress(_AI_REFERENCE_CORPUS))
_HU_REF_LZMA_LEN = len(lzma.compress(_HUMAN_REFERENCE_CORPUS))


def compute_zippy_metrics(text: str) -> tuple[float, float]:
    """Return (compression_predictability [0..1], cross_compression_ai_bias [-1..1])."""
    raw = text.encode("utf-8", errors="replace")
    n = len(raw)
    if n < 35:
        return 0.50, 0.0

    zlib_ratio = len(zlib.compress(raw, level=9)) / n
    lzma_ratio = len(lzma.compress(raw)) / n
    avg_comp = 0.55 * zlib_ratio + 0.45 * lzma_ratio
    len_adj = min(1.0, n / 600.0)
    baseline_comp = 0.52 + (1.0 - len_adj) * 0.25
    self_pred = max(0.05, min(0.95, 0.5 + (baseline_comp - avg_comp) * 1.6))

    delta_ai = len(lzma.compress(_AI_REFERENCE_CORPUS + b" " + raw)) - _AI_REF_LZMA_LEN
    delta_hu = (
        len(lzma.compress(_HUMAN_REFERENCE_CORPUS + b" " + raw)) - _HU_REF_LZMA_LEN
    )
    cross_bias = max(-1.0, min(1.0, (delta_hu - delta_ai) / max(n * 0.30, 25.0)))

    combined_pred = max(
        0.05, min(0.96, 0.56 * self_pred + 0.44 * (0.5 + 0.48 * cross_bias))
    )
    return combined_pred, cross_bias


# ---------------------------------------------------------------------------
# 3. Local Ollama Token-Logprob Predictability Scorer (Fast-DetectGPT Spirit)
# ---------------------------------------------------------------------------

_CONTENT_STOPWORDS = frozenset(
    {
        "about",
        "above",
        "after",
        "again",
        "against",
        "because",
        "before",
        "being",
        "below",
        "between",
        "could",
        "during",
        "first",
        "found",
        "from",
        "further",
        "having",
        "other",
        "should",
        "since",
        "their",
        "there",
        "these",
        "those",
        "through",
        "under",
        "until",
        "where",
        "which",
        "while",
        "would",
        "across",
        "around",
        "behind",
        "often",
        "usually",
        "mostly",
        "generally",
        "still",
    }
)

_PREFERRED_FAST_LOGPROB_MODELS = (
    "llama3.2:1b",
    "qwen2.5-coder:1.5b",
    "qwen2.5:1.5b",
    "llama3.2:3b",
    "gemma3:1b",
    "phi3:mini",
)


class OllamaLogprobScorer:
    """Measures token-level conditional predictability via local Ollama raw logprobs."""

    BASE_URL = "http://127.0.0.1:11434"

    @classmethod
    def pick_fast_model(cls, timeout: float = 0.8) -> str | None:
        """Return a fast local Ollama model name if Ollama is online, else None."""
        try:
            try:
                from research.service_manager import fetch_ollama_tags
            except ImportError:
                from service_manager import fetch_ollama_tags
            data = fetch_ollama_tags(cls.BASE_URL, timeout=timeout)
        except Exception:
            return None

        names = [
            str(m.get("name", "")).strip()
            for m in data.get("models", [])
            if m.get("name")
        ]
        if not names:
            return None
        low_map = {n.lower(): n for n in names}
        for pref in _PREFERRED_FAST_LOGPROB_MODELS:
            if pref in low_map:
                return low_map[pref]
        for n in names:
            nl = n.lower()
            if not any(
                v in nl for v in ("llava", "moondream", "bakllava", "deepseek-r1")
            ):
                return n
        return names[0]

    @classmethod
    def score_text(
        cls,
        text: str,
        model: str | None = None,
        max_probes: int = 6,
        timeout: float = 4.0,
    ) -> dict[str, Any]:
        """Probe content-word positions for Top-5/Top-15 continuation match & logprob."""
        chosen_model = model or cls.pick_fast_model(timeout=0.7)
        if not chosen_model:
            return {
                "available": False,
                "model": None,
                "probes": 0,
                "top5_rate": 0.0,
                "top15_rate": 0.0,
                "mean_logprob": -5.0,
            }

        sents = split_sentences(text)
        probes: list[tuple[str, str]] = []
        pos = 0
        for s in sents:
            idx = text.find(s, pos)
            if idx < 0:
                continue
            words = s.split()
            if len(words) >= 6:
                for wi in range(2, len(words)):
                    w_clean = re.sub(r"^[^A-Za-z]+|[^A-Za-z]+$", "", words[wi]).lower()
                    if len(w_clean) >= 5 and w_clean not in _CONTENT_STOPWORDS:
                        pref = text[:idx] + " ".join(words[:wi])
                        probes.append((pref[-450:], w_clean))
            pos = idx + len(s)

        if not probes:
            return {
                "available": False,
                "model": chosen_model,
                "probes": 0,
                "top5_rate": 0.0,
                "top15_rate": 0.0,
                "mean_logprob": -5.0,
            }

        if len(probes) > max_probes:
            step = len(probes) / max_probes
            probes = [probes[int(i * step)] for i in range(max_probes)]

        top5_hits = 0
        top15_hits = 0
        lps: list[float] = []
        completed = 0

        for idx_p, (pref, tgt) in enumerate(probes):
            payload = json.dumps(
                {
                    "model": chosen_model,
                    "prompt": pref,
                    "raw": True,
                    "stream": False,
                    "logprobs": True,
                    "top_logprobs": 15,
                    "options": {"num_predict": 1, "temperature": 0.0},
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{cls.BASE_URL}/api/generate",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                # Allow extra time on first probe when Ollama swaps models in VRAM
                probe_timeout = max(timeout, 12.0) if idx_p == 0 else timeout
                with urllib.request.urlopen(req, timeout=probe_timeout) as resp:
                    d = json.loads(resp.read().decode("utf-8"))
            except Exception:
                break

            completed += 1
            tops = (d.get("logprobs") or [{}])[0].get("top_logprobs") or []
            cand_tokens = [str(t.get("token", "")).strip().lower() for t in tops]
            hit_idx = next(
                (
                    k
                    for k, ct in enumerate(cand_tokens)
                    if ct and (ct == tgt or (len(ct) >= 4 and tgt.startswith(ct)))
                ),
                None,
            )
            if hit_idx is not None:
                if hit_idx < 5:
                    top5_hits += 1
                top15_hits += 1
                lps.append(float(tops[hit_idx].get("logprob", -3.0)))
            else:
                floor_lp = float(tops[-1].get("logprob", -5.0)) - 2.0 if tops else -7.0
                lps.append(floor_lp)

        if completed == 0:
            return {
                "available": False,
                "model": chosen_model,
                "probes": 0,
                "top5_rate": 0.0,
                "top15_rate": 0.0,
                "mean_logprob": -5.0,
            }

        return {
            "available": True,
            "model": chosen_model,
            "probes": completed,
            "top5_rate": round(top5_hits / completed, 3),
            "top15_rate": round(top15_hits / completed, 3),
            "mean_logprob": round(sum(lps) / completed, 3),
        }


# ---------------------------------------------------------------------------
# 4. Taxonomies: AI Tells (blader/humanizer + Humanizer-zh + Turnitout)
# ---------------------------------------------------------------------------

AI_BUZZWORD_REPLACEMENTS: dict[str, tuple[str, str]] = {
    "it is crucial to note that": ("", ""),
    "it is essential to note that": ("", ""),
    "it is important to remember that": ("", ""),
    "it has become increasingly evident that": (
        "evidence suggests that",
        "it is clear that",
    ),
    "there is a growing consensus that": (
        "many observers agree that",
        "most people agree that",
    ),
    "in the realm of": ("in", "within"),
    "in today's digital age": ("today", "nowadays"),
    "at the forefront of": ("leading", "ahead in"),
    "bridge the gap between": ("connect", "link"),
    "shed light on": ("clarify", "explain"),
    "tap into": ("use", "draw on"),
    "navigate the complexities of": ("handle", "work through"),
    "unlock the full potential of": ("get more from", "make full use of"),
    "foster a sense of": ("build", "create"),
    "strike a balance between": ("balance", "weigh"),
    "take into account": ("consider", "factor in"),
    "with that being said": ("even so", "that said"),
    "having said that": ("still", "that said"),
    "by the same token": ("similarly", "likewise"),
    "in essence": ("fundamentally", "basically"),
    "all things considered": ("overall", "on balance"),
    "moving forward": ("ahead", "from here on"),
    "going forward": ("from now on", "next"),
    "pave the way for": ("enable", "open the door for"),
    "paving the way for": ("enabling", "opening the door for"),
    "underscore the importance of": ("highlight", "show why it matters to"),
    "gain traction": ("spread", "catch on"),
    "delve deeper into": ("examine closely", "look closer at"),
    "delve into": ("examine", "look into"),
    "delving into": ("examining", "looking into"),
    "delves into": ("examines", "looks into"),
    "delved into": ("examined", "dug into"),
    "delve": ("explore", "look"),
    "dive into": ("examine", "look at"),
    "poised to": ("ready to", "set to"),
    "catalyst for": ("driver of", "spark for"),
    "linchpin of": ("anchor of", "key part of"),
    "serves as a testament to": ("demonstrates", "shows"),
    "stand as a testament to": ("demonstrate", "show"),
    "stands as a testament to": ("demonstrates", "shows"),
    "testament to": ("evidence of", "proof of"),
    "plays a crucial role in": ("matters for", "shapes"),
    "plays a vital role in": ("is central to", "drives"),
    "plays a pivotal role in": ("is central to", "drives"),
    "plays a significant role in": ("influences", "shapes"),
    "play an irreplaceable role in": ("have a unique part in", "matter deeply for"),
    "plays an irreplaceable role in": ("has a unique part in", "matters deeply for"),
    "play a crucial role in": ("matter for", "shape"),
    "play a vital role in": ("drive", "shape"),
    "vital role in": ("major part in", "key part in"),
    "irreplaceable role in": ("unique part in", "major part in"),
    "serves as a versatile tool for": (
        "works as a multi-use tool for",
        "acts like a flexible tool for",
    ),
    "serves as a": ("works as a", "acts as a"),
    "act as true": ("work like", "behave like"),
    "acts as a": ("works as a", "functions like a"),
    "uniquely adapted for": ("well suited for", "built for"),
    "easily identified by": ("easy to spot by", "recognized by"),
    "captured the human imagination": ("fascinated people", "held people's attention"),
    "for centuries": ("for hundreds of years", "for ages"),
    "face severe threats to their survival": (
        "face serious danger",
        "are in real danger",
    ),
    "severe threats to their survival": ("serious dangers", "real danger"),
    "severe threats": ("serious danger", "real danger"),
    "across vast landscapes": ("over wide stretches of land", "across wide ground"),
    "vast landscapes": ("wide stretches of land", "open country"),
    "traditional migration corridors": (
        "old travel routes",
        "long-used seasonal routes",
    ),
    "connected wildlife corridors": (
        "linked wildlife paths",
        "connected habitat paths",
    ),
    "gentle giants": ("large animals", "huge animals"),
    "gentle nature": ("calm temperament", "quiet nature"),
    "massive size": ("huge build", "sheer bulk"),
    "iconic symbol": ("familiar animal", "well-known creature"),
    "held people's attention": ("caught people's interest", "stuck in people's minds"),
    "are able to": ("can", "can"),
    "is able to": ("can", "can"),
    "were able to": ("could", "could"),
    "their ability to": ("how they", "how well they"),
    "valued in many cultures": ("appreciated in many places", "loved around the world"),
    "ecosystem engineers": (
        "animals that reshape habitats",
        "creatures that reshape their surroundings",
    ),
    "fertile dung": ("rich droppings", "nutrient-rich droppings"),
    "illegal poaching": ("poaching", "unlawful hunting"),
    "wild populations": ("wild herds", "herds in the wild"),
    "natural spaces": ("wild habitats", "wild land"),
    "expanding agriculture": ("growing farms", "spreading farmland"),
    "isolated areas": ("small pockets", "cut-off pockets"),
    "practical solutions": ("real-world fixes", "workable fixes"),
    "coexist peacefully": ("live side by side", "get along"),
    "retaliatory encounters": ("clashes with farmers", "run-ins with people"),
    "in search of": ("looking for", "hunting for"),
    "continues to endanger": ("still threatens", "keeps threatening"),
    "recognized species": ("known species", "distinct species"),
    "smaller cousin": ("smaller relative", "smaller relative"),
    "towering frame": ("tall build", "tall body"),
    "massive ears": ("huge ears", "broad ears"),
    "dense tropical forests": ("thick tropical forests", "heavy rain forests"),
    "dense forests": ("thick forests", "heavy woods"),
    "thick vegetation": ("dense brush", "heavy brush"),
    "clear pathways": ("open trails", "clear paths"),
    "essential seed dispersers": ("key seed spreaders", "major spreaders of seeds"),
    "sustain biodiversity": ("support species variety", "keep wildlife varied"),
    "generally found only in": ("mostly seen only in", "usually seen only in"),
    "caused by expanding": ("driven by growing", "from growing"),
    "in the wild,": ("outside captivity,", "in the bush,"),
    "today, there are": ("right now, there are", "we count"),
    "despite their": ("even with their", "even with their"),
    "a wide range of": ("many", "all sorts of"),
    "a wide array of": ("many", "various"),
    "a broad spectrum of": ("many", "different"),
    "a myriad of": ("many", "dozens of"),
    "on a daily basis": ("daily", "every day"),
    "in the context of": ("within", "for"),
    "with the aim of": ("to", "aiming to"),
    "for the purpose of": ("to", "for"),
    "in order to": ("to", "to"),
    "due to the fact that": ("because", "since"),
    "in light of the fact that": ("because", "given that"),
    "with respect to": ("regarding", "about"),
    "in terms of": ("for", "on"),
    "at the end of the day": ("ultimately", "in practice"),
    "on the other hand": ("however", "then again"),
    "notwithstanding": ("despite", "even with"),
    "inextricably linked": ("closely tied", "bound together"),
    "it goes without saying": ("clearly", "of course"),
    "last but not least": ("finally", "also"),
    "significantly changed": ("altered", "reshaped"),
    "must be addressed": ("need attention", "have to be handled"),
    "needs to be addressed": ("requires attention", "needs fixing"),
    "efficiently": ("effectively", "cleanly"),
    "has intensified": ("has grown worse", "has heated up"),
    "moral responsibility": ("shared duty", "ethical duty"),
    "immense strength": ("raw strength", "sheer power"),
    "notable intelligence": ("sharp memory", "keen intelligence"),
    "deep family bonds": ("tight family ties", "close herds"),
    "magnificent mammals": ("huge animals", "remarkable creatures"),
    "towering size": ("huge size", "massive scale"),
    "gentle presence": ("calm presence", "quiet demeanor"),
    "natural world": ("wild ecosystems", "outdoors"),
    "admired across cultures": (
        "respected around the world",
        "well liked in many places",
    ),
    "tapestry": ("mix", "blend"),
    "landscape": ("field", "space"),
    "realm": ("area", "field"),
    "pivotal": ("key", "central"),
    "crucial": ("important", "key"),
    "vital": ("essential", "key"),
    "imperative": ("necessary", "urgent"),
    "indispensable": ("essential", "needed"),
    "unprecedented": ("rare", "unmatched"),
    "transformative": ("major", "far-reaching"),
    "revolutionary": ("major", "new"),
    "nuanced": ("subtle", "detailed"),
    "comprehensive": ("thorough", "full"),
    "meticulous": ("careful", "close"),
    "meticulously": ("carefully", "closely"),
    "intricately": ("closely", "tightly"),
    "intricate": ("complex", "detailed"),
    "burgeoning": ("growing", "rising"),
    "ubiquitous": ("widespread", "everywhere"),
    "noteworthy": ("notable", "worth noting"),
    "remarkable": ("notable", "striking"),
    "commendable": ("strong", "solid"),
    "leverage": ("use", "apply"),
    "leveraging": ("using", "applying"),
    "leveraged": ("used", "applied"),
    "leverages": ("uses", "applies"),
    "bolster": ("strengthen", "back up"),
    "bolstering": ("strengthening", "backing up"),
    "bolstered": ("strengthened", "backed up"),
    "foster": ("encourage", "support"),
    "fostering": ("encouraging", "building"),
    "fostered": ("encouraged", "supported"),
    "underscore": ("highlight", "show"),
    "underscoring": ("highlighting", "showing"),
    "underscores": ("highlights", "shows"),
    "underscored": ("highlighted", "showed"),
    "showcase": ("show", "display"),
    "showcasing": ("showing", "displaying"),
    "showcases": ("shows", "displays"),
    "showcased": ("showed", "displayed"),
    "streamline": ("simplify", "speed up"),
    "streamlining": ("simplifying", "speeding up"),
    "streamlined": ("simplified", "faster"),
    "seamless": ("smooth", "easy"),
    "seamlessly": ("smoothly", "cleanly"),
    "robust": ("strong", "reliable"),
    "multifaceted": ("varied", "many-sided"),
    "holistic": ("complete", "full"),
    "paradigm": ("model", "approach"),
    "synergy": ("cooperation", "teamwork"),
    "game-changer": ("major shift", "big change"),
    "game changer": ("major shift", "big change"),
    "groundbreaking": ("new", "original"),
    "cutting-edge": ("modern", "latest"),
    "state-of-the-art": ("modern", "current"),
    "ever-evolving": ("changing", "shifting"),
    "fast-paced": ("rapid", "busy"),
    "paramount": ("essential", "critical"),
    "overarching": ("main", "broad"),
    "cornerstone": ("foundation", "base"),
    "beacon": ("example", "guide"),
    "vibrant": ("lively", "active"),
    "embark on": ("begin", "start"),
    "embarking on": ("beginning", "starting"),
    "spearhead": ("lead", "run"),
    "spearheading": ("leading", "running"),
    "utilize": ("use", "apply"),
    "utilizing": ("using", "applying"),
    "utilized": ("used", "applied"),
    "utilizes": ("uses", "applies"),
    "utilization": ("use", "usage"),
    "facilitate": ("enable", "help"),
    "facilitating": ("enabling", "helping"),
    "facilitated": ("enabled", "supported"),
    "elucidate": ("clarify", "explain"),
    "commence": ("begin", "start"),
    "ascertain": ("determine", "find out"),
    "endeavor": ("effort", "attempt"),
    "myriad": ("many", "dozens of"),
    "plethora": ("many", "plenty of"),
    "aforementioned": ("earlier", "above"),
    "heretofore": ("until now", "so far"),
}

_BUZZWORD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (phrase, re.compile(rf"\b{re.escape(phrase)}\b", re.IGNORECASE))
    for phrase in sorted(AI_BUZZWORD_REPLACEMENTS.keys(), key=len, reverse=True)
)

# Morphological + curated adjective-noun stacking detector (Copyleaks/Turnitin cue)
_LLM_ADJECTIVES = (
    "immense|notable|deep|magnificent|towering|gentle|natural|massive|dense|tropical|"
    "straighter|rounder|smaller|prominent|muscular|traditional|severe|practical|vast|"
    "vital|crucial|robust|seamless|intricate|multifaceted|holistic|pivotal|paramount|"
    "unique|irreplaceable|versatile|recognized|growing|modern|digital|complex|diverse|"
    "essential|important|significant|remarkable|transformative|comprehensive|connected"
)
ADJ_NOUN_PAIR_RE = re.compile(
    rf"\b(?:(?:{_LLM_ADJECTIVES})|[a-z]{{4,}}(?:ful|ous|ive|ic|able|ible|ant|ent))\s+[a-z]{{3,}}(?:s|es)?\b",
    re.IGNORECASE,
)

NOMINALIZATION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bthe\s+utilization\s+of\b", re.IGNORECASE), "using"),
    (re.compile(r"\bthe\s+implementation\s+of\b", re.IGNORECASE), "implementing"),
    (re.compile(r"\bthe\s+optimization\s+of\b", re.IGNORECASE), "optimizing"),
    (re.compile(r"\bthe\s+development\s+of\b", re.IGNORECASE), "developing"),
    (re.compile(r"\bthe\s+integration\s+of\b", re.IGNORECASE), "integrating"),
    (re.compile(r"\bthe\s+preservation\s+of\b", re.IGNORECASE), "protecting"),
    (re.compile(r"\bmake\s+a\s+decision\b", re.IGNORECASE), "decide"),
    (re.compile(r"\bconduct\s+an\s+analysis\s+of\b", re.IGNORECASE), "analyze"),
    (re.compile(r"\bperform\s+an\s+evaluation\s+of\b", re.IGNORECASE), "evaluate"),
    (re.compile(r"\bprovide\s+an\s+overview\s+of\b", re.IGNORECASE), "summarize"),
]

STAGED_OPENERS_RE: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"^\s*(?:it is|it's)\s+(?:worth|important|crucial|essential)\s+(?:noting|to\s+note|to\s+mention)\s+that\s+",
            re.IGNORECASE,
        ),
        "",
    ),
    (
        re.compile(
            r"^\s*in\s+today's\s+(?:fast-paced|ever-evolving|digital|modern|interconnected)\s+(?:world|landscape|era|society),?\s*",
            re.IGNORECASE,
        ),
        "",
    ),
    (re.compile(r"^\s*in\s+an\s+era\s+where\s+", re.IGNORECASE), "When "),
    (re.compile(r"^\s*against\s+this\s+backdrop,\s*", re.IGNORECASE), ""),
    (re.compile(r"^\s*here's\s+the\s+thing[:,\s]+", re.IGNORECASE), ""),
    (re.compile(r"^\s*let's\s+(?:delve|dive)\s+into\s+", re.IGNORECASE), "Consider "),
    (re.compile(r"^\s*in\s+fact,\s*", re.IGNORECASE), ""),
    (re.compile(r"^\s*indeed,\s*", re.IGNORECASE), ""),
    (re.compile(r"^\s*essentially,\s*", re.IGNORECASE), ""),
    (re.compile(r"^\s*at\s+its\s+core,\s*", re.IGNORECASE), ""),
    (re.compile(r"^\s*to\s+put\s+it\s+simply,\s*", re.IGNORECASE), ""),
    (re.compile(r"^\s*needless\s+to\s+say,\s*", re.IGNORECASE), ""),
    (
        re.compile(
            r"^\s*it\s+is\s+(?:clear|evident|apparent)\s+that\s+", re.IGNORECASE
        ),
        "",
    ),
]

GRAND_CLOSERS_RE: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"^\s*(?:in\s+conclusion|ultimately|all\s+in\s+all|to\s+summarize|in\s+summary|to\s+conclude),\s*",
            re.IGNORECASE,
        ),
        "",
    ),
    (re.compile(r"\s*let\s+that\s+sink\s+in\.?\s*$", re.IGNORECASE), ""),
    (re.compile(r"^\s*as\s+we\s+move\s+forward,\s*", re.IGNORECASE), ""),
    (
        re.compile(r"^\s*only\s+time\s+will\s+tell\s+if\s+", re.IGNORECASE),
        "It remains unclear whether ",
    ),
]

CHAT_LEFTOVERS_RE: list[re.Pattern[str]] = [
    re.compile(
        r"^\s*(?:certainly|sure|of\s+course|great\s+question|absolutely)[!,.]\s+(?:here\s+(?:is|are)\s+[^.:\n]{0,80}[:.]\s*)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"\n*\s*(?:let\s+me\s+know\s+if\s+you\s+(?:need|have|would\s+like)\s+[^.!?\n]{0,80}[.!?]?)\s*$",
        re.IGNORECASE,
    ),
    re.compile(r"\n*\s*(?:i\s+hope\s+this\s+helps[!.]?)\s*$", re.IGNORECASE),
]

FORMAL_CONNECTOR_STARTERS: dict[str, tuple[str, str]] = {
    "moreover": ("Also,", "On top of that,"),
    "furthermore": ("Beyond that,", "What's more,"),
    "additionally": ("Also,", "On top of that,"),
    "consequently": ("As a result,", "So,"),
    "notably": ("In particular,", "Notably,"),
    "interestingly": ("", ""),
    "importantly": ("", ""),
    "nonetheless": ("Even so,", "Still,"),
    "nevertheless": ("Even so,", "Still,"),
    "therefore": ("So,", "Because of that,"),
    "however": ("Still,", "Even so,"),
    "meanwhile": ("At the same time,", ""),
    "similarly": ("Likewise,", "In the same way,"),
}

PARTICIPLE_TAIL_MAP: dict[str, str] = {
    "highlighting": "highlights",
    "underscoring": "points to",
    "ensuring": "keeps",
    "reflecting": "reflects",
    "demonstrating": "demonstrates",
    "paving the way for": "opens the door to",
    "solidifying": "strengthens",
    "fostering": "encourages",
    "enabling": "allows",
    "allowing": "allows",
    "forcing": "forces",
    "causing": "causes",
    "creating": "creates",
    "leaving": "leaves",
    "carrying": "carries",
    "making": "makes",
    "helping": "helps",
    "trapping": "traps",
    "confining": "confines",
    "threatening": "threatens",
    "disrupting": "disrupts",
    "pushing": "pushes",
    "cutting": "cuts",
}

PARTICIPLE_SPLIT_RE = re.compile(
    r",\s+(?:thereby\s+)?(highlighting|underscoring|ensuring|reflecting|demonstrating|paving\s+the\s+way\s+for|solidifying|fostering|enabling|allowing|forcing|causing|creating|leaving|carrying|making|helping|trapping|confining|threatening|disrupting|pushing|cutting)\s+([^.\n]{4,140})",
    re.IGNORECASE,
)

PARTICIPIAL_OPENER_RE = re.compile(
    r"^\s*(?:(?:By|While|When|As|Despite|Beyond)\s+[^,\n]{4,70}|[A-Z][a-z]+ing\s+[^,\n]{3,65}),\s+"
)
PARTICIPIAL_TAIL_DETECT_RE = re.compile(
    r",\s+(?:[a-z]+ing\s+[^.\n]{4,80}|with\s+[a-z]+\s+[a-z]+ing\s+[^.\n]{4,80}|(?:easily|often|generally|widely|commonly|usually|admired|known|found|suited)\s+[a-z]{3,}\b[^.\n]{2,60})",
    re.IGNORECASE,
)
WITH_PARTICIPLE_TAIL_RE = re.compile(
    r",\s+with\s+([A-Za-z0-9_-]+(?:\s+[A-Za-z0-9_-]+){0,3})\s+([a-z]+ing)\s+([^.\n]{4,120})",
    re.IGNORECASE,
)

NEGATIVE_PARALLELISM_RE = re.compile(
    r"\bnot\s+(?:just|only|merely|simply)\s+([^,;.\n]{2,90}?)\s*[,;]?\s*(?:but(?:\s+also)?|it(?:'s|\s+is)|rather)\s+([^.\n]{2,110})",
    re.IGNORECASE,
)
FORCED_TRIAD_RE = re.compile(
    r"\b([a-zA-Z-]{3,20}),\s+([a-zA-Z-]{3,20}),\s+and\s+([a-zA-Z-]{3,20})\b"
)
VAGUE_ATTRIBUTION_RE = re.compile(
    r"\b(?:experts\s+(?:widely\s+)?(?:agree|say|suggest|believe)|studies\s+show|research\s+(?:shows|indicates)|it\s+is\s+(?:widely|commonly|generally)\s+(?:recognized|believed|accepted|known)|many\s+people\s+believe)\b",
    re.IGNORECASE,
)
SUPERFICIAL_PARTICIPLE_RE = re.compile(
    r",\s+(?:highlighting|underscoring|ensuring|reflecting|demonstrating|paving\s+the\s+way\s+for|solidifying|fostering|forcing|leaving|carrying)\s+[^.\n]{3,80}",
    re.IGNORECASE,
)
PASSIVE_BE_RE = re.compile(
    r"\b(?:is|are|was|were|be|been|being)\s+(?:[a-z]+ed|[a-z]+en)\b",
    re.IGNORECASE,
)

CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
CJK_AI_REPLACEMENTS: dict[str, str] = {
    "此外，": "另外，",
    "总而言之，": "总的来说，",
    "综上所述，": "整体来看，",
    "值得注意的是，": "",
    "不可否认的是，": "",
    "显而易见，": "",
    "与此同时，": "同时，",
    "至关重要": "很关键",
    "发挥着至关重要的作用": "起着关键作用",
    "赋能": "支持",
    "颠覆性": "重大",
    "深刻变革": "明显变化",
    "业内专家认为": "一些从业者认为",
    "人们普遍认为": "常见看法是",
    "双刃剑": "有利有弊",
}
CJK_NEGATIVE_PARALLEL_RE = re.compile(r"不仅([^，。；\n]{2,40})，更([^。；\n]{2,50})")

CONTRACTIONS_MAP: dict[str, str] = {
    "do not": "don't",
    "does not": "doesn't",
    "did not": "didn't",
    "is not": "isn't",
    "are not": "aren't",
    "was not": "wasn't",
    "were not": "weren't",
    "cannot": "can't",
    "can not": "can't",
    "will not": "won't",
    "would not": "wouldn't",
    "should not": "shouldn't",
    "could not": "couldn't",
    "have not": "haven't",
    "has not": "hasn't",
    "it is": "it's",
    "that is": "that's",
    "there is": "there's",
    "they are": "they're",
    "we are": "we're",
    "you are": "you're",
}

_CONTRACTION_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = tuple(
    (full_form, short_form, re.compile(rf"\b{re.escape(full_form)}\b", re.IGNORECASE))
    for full_form, short_form in CONTRACTIONS_MAP.items()
)

_CORRELATIVE_RE = re.compile(r"\bnot\s+(?:only|just|merely|simply)\b", re.IGNORECASE)
_LITOTES_RE = re.compile(
    r"\b(?:never\s+fail(?:s|ed)?\s+to|no\s+ordinary|nothing\s+(?:else|short\s+of)|can(?:'t|not)\s+be\s+replaced|couldn't\s+be\s+replaced)\b",
    re.IGNORECASE,
)
_IMPLICIT_NEG_RE = re.compile(
    r"\b(?:irreplaceable|impossible|unmatched|unable|without|lack(?:ing|s)?|beyond|hardly|rarely)\b",
    re.IGNORECASE,
)
_TRIAD_CTX_RE = re.compile(
    r"\b([a-zA-Z-]{3,20}),\s+([a-zA-Z-]{3,20}),\s+and\s+([a-zA-Z-]{3,20})(\s+[a-z]{3,})?"
)
_EM_DASH_PAIR_RE = re.compile(r"\s*(?:—|--)\s*([^—\n]{3,70}?)\s*(?:—|--)\s*")
_EM_DASH_SINGLE_RE = re.compile(r"\s*(?:—|--)\s*")
_DOUBLE_COMMA_RE = re.compile(r",\s*,")
_FIX_A_AN_RE = re.compile(r"\b(an?)\s+([A-Za-z][A-Za-z-]*)\b")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:!?])")
_MULTI_DOT_RE = re.compile(r"\.\.+")
_MULTI_SPACE_RE = re.compile(r"\s{2,}")


# ---------------------------------------------------------------------------
# 5. Text Segmentation Helpers (English + CJK aware)
# ---------------------------------------------------------------------------

_ABBREV_SAFE = re.compile(
    r"\b(?:Dr|Mr|Mrs|Ms|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e|Fig|Eq|Vol|No|al)\.",
    re.IGNORECASE,
)


def split_sentences(text: str) -> list[str]:
    """Split text into sentences cleanly while avoiding breaks inside abbreviations or decimals."""
    clean = text.strip()
    if not clean:
        return []

    dot_tok = "\ue000"
    protected = re.sub(r"(\d)\.(\d)", rf"\1{dot_tok}\2", clean)
    protected = _ABBREV_SAFE.sub(lambda m: m.group(0).replace(".", dot_tok), protected)

    raw_parts = re.split(r"(?<=[.!?。！？])\s+|(?<=[。！？])(?=[^\s])|\n+", protected)
    sentences: list[str] = []
    for p in raw_parts:
        s = p.replace(dot_tok, ".").strip()
        if s:
            sentences.append(s)
    return sentences


def tokenize_words(text: str) -> list[str]:
    """Tokenize English words or CJK characters for statistical analysis."""
    if CJK_CHAR_RE.search(text):
        return re.findall(r"[A-Za-z0-9_'-]+|[\u4e00-\u9fff]", text)
    return re.findall(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*", text)


# ---------------------------------------------------------------------------
# 6. Semantic Guard & Entity/Anchor Locking (Turnitout + Humanizer-zh)
# ---------------------------------------------------------------------------

NEGATION_WORDS = frozenset(
    {
        "not",
        "no",
        "never",
        "neither",
        "nor",
        "none",
        "nothing",
        "nowhere",
        "without",
        "cannot",
        "can't",
        "don't",
        "doesn't",
        "didn't",
        "isn't",
        "aren't",
        "wasn't",
        "weren't",
        "won't",
        "wouldn't",
        "shouldn't",
        "couldn't",
        "hardly",
        "scarcely",
        "barely",
        "unless",
        "except",
    }
)

MODAL_UNCERTAINTY = frozenset(
    {
        "may",
        "might",
        "could",
        "possibly",
        "perhaps",
        "likely",
        "unlikely",
        "suggests",
        "indicates",
        "appears",
        "seems",
        "correlates",
        "associated",
        "approximately",
        "around",
        "roughly",
        "about",
    }
)

MODAL_CERTAINTY = frozenset(
    {
        "will",
        "must",
        "always",
        "definitely",
        "certainly",
        "proves",
        "causes",
        "guarantees",
        "undoubtedly",
    }
)

_PROPER_NON_ENTITIES = frozenset(
    {
        "The",
        "This",
        "That",
        "These",
        "Those",
        "There",
        "Here",
        "Today",
        "Meanwhile",
        "Moreover",
        "Furthermore",
        "Additionally",
        "However",
        "Although",
        "Because",
        "While",
        "Since",
        "Despite",
        "Beyond",
        "When",
        "Where",
        "And",
        "But",
        "For",
        "With",
        "In",
        "On",
        "At",
        "By",
        "As",
        "It",
        "Its",
        "They",
        "Their",
        "We",
        "Our",
        "Every",
        "Some",
        "Many",
        "Most",
        "All",
        "Both",
        "Each",
        "Even",
        "Also",
        "Still",
        "Yet",
        "So",
        "Then",
        "Thus",
        "Therefore",
        "Consequently",
        "Notably",
        "Ultimately",
        "Overall",
        "Indeed",
        "Certainly",
        "Sure",
        "Earth",
        "World",
        "Nature",
        "Internet",
    }
)


@dataclass
class SemanticVerification:
    fidelity_score: float
    passed: bool
    similarity_score: float
    anchor_retention: float
    missing_anchors: list[str] = field(default_factory=list)
    polarity_warnings: list[str] = field(default_factory=list)
    modality_warnings: list[str] = field(default_factory=list)


class SemanticGuard:
    """Locks immutable spans & proper entities and validates meaning preservation."""

    LOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(r"```[\s\S]*?```"),
        re.compile(r"`[^`\n]+`"),
        re.compile(r"\$\$[\s\S]*?\$\$|\$[^$\n]+\$"),
        re.compile(r"https?://[^\s<>()]+"),
        re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
        re.compile(r"\[\d+(?:[,\s–-]+\d+)*\]"),
        re.compile(r"\([A-Z][A-Za-z\-]+(?:\s+et\s+al\.?)?,\s*\d{4}[a-z]?\)"),
    )

    NUMBER_TOKEN_RE = re.compile(
        r"(?<![A-Za-z_])[$€£¥]?\d+(?:[.,:/-]\d+)*(?:%|(?:[kKmMbBtT])?\b)"
    )
    PROPER_ENTITY_RE = re.compile(
        r"(?<=[a-z0-9,;:\(\s])\b([A-Z][a-zA-Z]{2,}(?:\s+[A-Z][a-zA-Z]{2,})*)\b"
    )
    SCOPE_NOUN_RE = re.compile(
        r"\b(?:only|primarily|mostly|exclusively|mainly)\s+(?:in|by|for|among)\s+([a-z]{3,18})\b",
        re.IGNORECASE,
    )

    @classmethod
    def lock_spans(
        cls,
        text: str,
        protected_terms: Sequence[str] | None = None,
    ) -> tuple[str, dict[str, str]]:
        """Replace code, math, URLs, citations, and protected terms with immutable tokens."""
        locks: dict[str, str] = {}
        counter = 0
        masked = text

        def _store(match_str: str) -> str:
            nonlocal counter
            token = f"__PAILOCK{counter}__"
            counter += 1
            locks[token] = match_str
            return token

        for pat in cls.LOCK_PATTERNS:
            masked = pat.sub(lambda m: _store(m.group(0)), masked)

        if protected_terms:
            clean_terms = sorted(
                {t.strip() for t in protected_terms if t and t.strip()},
                key=len,
                reverse=True,
            )
            for term in clean_terms:
                escaped = re.escape(term)
                boundary_re = re.compile(rf"(?<!\w){escaped}(?!\w)", re.IGNORECASE)
                masked = boundary_re.sub(lambda m: _store(m.group(0)), masked)

        return masked, locks

    @staticmethod
    def unlock_spans(text: str, locks: dict[str, str]) -> str:
        """Restore locked tokens back to their exact original strings."""
        restored = text
        for token in sorted(
            locks.keys(), key=lambda k: int(re.findall(r"\d+", k)[0]), reverse=True
        ):
            restored = restored.replace(token, locks[token])
        return restored

    @classmethod
    def extract_entities(cls, text: str) -> list[str]:
        """Extract mid-sentence capitalized proper nouns / places / species."""
        seen: set[str] = set()
        entities: list[str] = []
        for s in split_sentences(text):
            # Skip index 0 word (sentence start capitalization)
            words = s.split()
            tail = " ".join(words[1:]) if len(words) > 1 else ""
            for m in cls.PROPER_ENTITY_RE.finditer(tail):
                ent = m.group(1).strip()
                if ent in _PROPER_NON_ENTITIES or ent.lower() in seen:
                    continue
                seen.add(ent.lower())
                entities.append(ent)
        return entities[:20]

    @classmethod
    def extract_anchors(
        cls,
        text: str,
        protected_terms: Sequence[str] | None = None,
        include_proper_entities: bool = True,
    ) -> list[str]:
        """Extract factual anchors (numbers, dates, citations, URLs, terms, entities)."""
        anchors: list[str] = []
        for pat in cls.LOCK_PATTERNS:
            anchors.extend(pat.findall(text))
        anchors.extend(cls.NUMBER_TOKEN_RE.findall(text))
        if include_proper_entities:
            anchors.extend(cls.extract_entities(text))
            anchors.extend(cls.SCOPE_NOUN_RE.findall(text))
        if protected_terms:
            for term in protected_terms:
                t = term.strip()
                if t and re.search(
                    rf"(?<!\w){re.escape(t)}(?!\w)", text, re.IGNORECASE
                ):
                    anchors.append(t.lower())
        dedup: list[str] = []
        seen: set[str] = set()
        for a in anchors:
            low = a.strip().lower()
            if low and low not in seen:
                seen.add(low)
                dedup.append(a.strip())
        return dedup

    @staticmethod
    def _char_ngram_cosine(a: str, b: str, n: int = 3) -> float:
        a_norm = re.sub(r"\s+", " ", a.lower()).strip()
        b_norm = re.sub(r"\s+", " ", b.lower()).strip()
        if not a_norm or not b_norm:
            return 1.0 if a_norm == b_norm else 0.0
        if len(a_norm) < n or len(b_norm) < n:
            wa, wb = set(tokenize_words(a_norm)), set(tokenize_words(b_norm))
            if not wa or not wb:
                return 0.0
            return len(wa & wb) / math.sqrt(len(wa) * len(wb))

        va: dict[str, int] = {}
        vb: dict[str, int] = {}
        for i in range(len(a_norm) - n + 1):
            g = a_norm[i : i + n]
            va[g] = va.get(g, 0) + 1
        for i in range(len(b_norm) - n + 1):
            g = b_norm[i : i + n]
            vb[g] = vb.get(g, 0) + 1

        dot = sum(cnt * vb.get(k, 0) for k, cnt in va.items())
        norm_a = math.sqrt(sum(c * c for c in va.values()))
        norm_b = math.sqrt(sum(c * c for c in vb.values()))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return dot / (norm_a * norm_b)

    @staticmethod
    def _content_word_overlap(a: str, b: str) -> float:
        stop = {
            "the",
            "a",
            "an",
            "is",
            "are",
            "was",
            "were",
            "be",
            "been",
            "being",
            "of",
            "in",
            "to",
            "for",
            "on",
            "at",
            "by",
            "with",
            "and",
            "or",
            "but",
            "that",
            "this",
            "it",
            "as",
            "from",
            "into",
            "which",
            "also",
            "plus",
        }
        wa = [
            w.lower() for w in tokenize_words(a) if w.lower() not in stop and len(w) > 2
        ]
        wb = [
            w.lower() for w in tokenize_words(b) if w.lower() not in stop and len(w) > 2
        ]
        if not wa or not wb:
            return 1.0 if wa == wb else 0.5
        sa, sb = set(wa), set(wb)
        return len(sa & sb) / max(len(sa | sb), 1)

    @classmethod
    def verify_preservation(
        cls,
        original: str,
        candidate: str,
        protected_terms: Sequence[str] | None = None,
        allow_heavy_paraphrase: bool = False,
    ) -> SemanticVerification:
        """Check whether candidate preserves numbers, entities, polarity, and meaning."""
        orig_anchors = cls.extract_anchors(
            original, protected_terms, include_proper_entities=True
        )
        cand_lower = candidate.lower()
        missing: list[str] = []
        for anc in orig_anchors:
            if anc.lower() not in cand_lower:
                missing.append(anc)

        anchor_retention = (
            1.0
            if not orig_anchors
            else max(0.0, (len(orig_anchors) - len(missing)) / len(orig_anchors))
        )

        orig_neg_src = _CORRELATIVE_RE.sub("", original)
        cand_neg_src = _CORRELATIVE_RE.sub("", candidate)
        if allow_heavy_paraphrase:
            cand_neg_src = _LITOTES_RE.sub("", cand_neg_src)
        orig_words = [w.lower() for w in tokenize_words(original)]
        cand_words = [w.lower() for w in tokenize_words(candidate)]
        orig_neg = sum(
            1 for w in tokenize_words(orig_neg_src) if w.lower() in NEGATION_WORDS
        )
        cand_neg = sum(
            1 for w in tokenize_words(cand_neg_src) if w.lower() in NEGATION_WORDS
        )

        polarity_warnings: list[str] = []
        implicit_neg_credit = (
            1
            if (
                allow_heavy_paraphrase
                and orig_neg == 0
                and _IMPLICIT_NEG_RE.search(original)
            )
            else 0
        )
        if orig_neg > cand_neg or (cand_neg - orig_neg) > implicit_neg_credit:
            polarity_warnings.append(
                f"Negation marker count shifted ({orig_neg} -> {cand_neg}); verify polarity."
            )

        orig_unc = sum(1 for w in orig_words if w in MODAL_UNCERTAINTY)
        cand_unc = sum(1 for w in cand_words if w in MODAL_UNCERTAINTY)
        orig_cert = sum(1 for w in orig_words if w in MODAL_CERTAINTY)
        cand_cert = sum(1 for w in cand_words if w in MODAL_CERTAINTY)

        modality_warnings: list[str] = []
        if orig_unc > cand_unc and cand_cert > orig_cert:
            modality_warnings.append(
                "Uncertainty qualifier weakened while certainty escalated (e.g. 'may' -> 'will')."
            )

        char_sim = cls._char_ngram_cosine(original, candidate, n=3)
        word_sim = cls._content_word_overlap(original, candidate)
        similarity = 0.55 * char_sim + 0.45 * word_sim

        # Guard against heavy summarization/omission on multi-sentence LLM rewrites
        len_ratio = len(cand_words) / max(len(orig_words), 1)
        length_ok = True if not allow_heavy_paraphrase else (0.58 <= len_ratio <= 1.48)

        penalty = 0.0
        if missing:
            penalty += 0.35 * (1.0 - anchor_retention)
        if polarity_warnings:
            penalty += 0.15
        if modality_warnings:
            penalty += 0.15
        if not length_ok:
            penalty += 0.25

        sim_boost = 1.35 if allow_heavy_paraphrase else 1.22
        fidelity = max(
            0.0,
            min(
                100.0,
                (
                    0.55 * anchor_retention
                    + 0.45 * min(1.0, similarity * sim_boost)
                    - penalty
                )
                * 100.0,
            ),
        )
        min_fid = 54.0 if allow_heavy_paraphrase else 58.0
        passed = (
            (len(missing) == 0)
            and (not polarity_warnings)
            and (not modality_warnings)
            and length_ok
            and (fidelity >= min_fid)
        )

        return SemanticVerification(
            fidelity_score=round(fidelity, 1),
            passed=passed,
            similarity_score=round(similarity * 100.0, 1),
            anchor_retention=round(anchor_retention * 100.0, 1),
            missing_anchors=missing[:12],
            polarity_warnings=polarity_warnings,
            modality_warnings=modality_warnings,
        )


# ---------------------------------------------------------------------------
# 7. PyOD-Inspired Statistical, Outlier & Logprob AI Detector
# ---------------------------------------------------------------------------

# (human_mean, human_std, ai_mean, ai_std, ai_direction)
FEATURE_CALIBRATION: dict[str, tuple[float, float, float, float, int]] = {
    "compression_predictability": (0.46, 0.08, 0.62, 0.08, 1),
    "zippy_cross_bias": (-0.15, 0.18, 0.24, 0.18, 1),
    "burstiness_cv": (0.54, 0.15, 0.27, 0.10, -1),
    "avg_sentence_length": (14.5, 4.0, 22.5, 4.5, 1),
    "short_sentence_ratio": (0.28, 0.14, 0.04, 0.06, -1),
    "long_sentence_ratio": (0.14, 0.10, 0.48, 0.18, 1),
    "sentence_length_entropy": (2.05, 0.40, 1.45, 0.38, -1),
    "ai_vocab_density": (0.003, 0.005, 0.028, 0.018, 1),
    "adj_noun_stack_density": (0.022, 0.014, 0.065, 0.022, 1),
    "rhetorical_template_density": (0.04, 0.06, 0.35, 0.20, 1),
    "participial_clause_density": (0.10, 0.09, 0.52, 0.22, 1),
    "connector_starter_ratio": (0.04, 0.05, 0.22, 0.14, 1),
    "em_dash_density": (0.004, 0.007, 0.018, 0.014, 1),
    "ngram_repetition": (0.06, 0.04, 0.16, 0.07, 1),
    "starter_repetition": (0.09, 0.08, 0.28, 0.15, 1),
    "passive_nominal_density": (0.040, 0.024, 0.095, 0.038, 1),
    "contraction_absence_score": (0.45, 0.25, 0.94, 0.10, 1),
    "paragraph_uniformity": (0.45, 0.22, 0.85, 0.12, 1),
}

FEATURE_WEIGHTS: dict[str, float] = {
    "compression_predictability": 1.15,
    "zippy_cross_bias": 1.50,
    "burstiness_cv": 1.35,
    "avg_sentence_length": 1.35,
    "short_sentence_ratio": 1.45,
    "long_sentence_ratio": 1.35,
    "sentence_length_entropy": 0.95,
    "ai_vocab_density": 1.55,
    "adj_noun_stack_density": 1.55,
    "rhetorical_template_density": 1.45,
    "participial_clause_density": 1.65,
    "connector_starter_ratio": 1.10,
    "em_dash_density": 0.70,
    "ngram_repetition": 0.95,
    "starter_repetition": 0.90,
    "passive_nominal_density": 0.85,
    "contraction_absence_score": 1.05,
    "paragraph_uniformity": 1.00,
}


def _normal_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _sigmoid(x: float) -> float:
    if x >= 35:
        return 1.0
    if x <= -35:
        return 0.0
    return 1.0 / (1.0 + math.exp(-x))


class PyODStylometricScorer:
    """Implements PyOD ECOD, COPOD, Cosine-KNN, and Logprob fusion."""

    @staticmethod
    def _compute_sentence_ecod_dispersion(sentences: list[str]) -> float:
        """Use SciPy/NumPy empirical CDF (PyOD ECOD) across sentence lengths & modifiers."""
        if len(sentences) < 3:
            return 0.5
        lens = [len(tokenize_words(s)) for s in sentences]
        if _np is not None and _scipy_stats is not None:
            arr = _np.array(lens, dtype=float)
            ranks = _scipy_stats.rankdata(arr, method="average") / (len(arr) + 1.0)
            # Low tail spread around mean indicates robotic sentence uniformity
            iqr = float(_np.percentile(arr, 75) - _np.percentile(arr, 25))
            skew_val = abs(float(_scipy_stats.skew(arr))) if len(arr) >= 4 else 0.0
            uniformity = max(
                0.0,
                min(
                    1.0,
                    1.0
                    - (iqr / max(float(_np.mean(arr)), 1.0))
                    - 0.12 * skew_val
                    + 0.1 * float(_np.std(ranks)),
                ),
            )
            return round(uniformity, 4)
        return 0.5

    @classmethod
    def extract_features(
        cls, text: str, watermarks_found: int = 0
    ) -> tuple[dict[str, float], list[dict[str, Any]]]:
        words = tokenize_words(text)
        sentences = split_sentences(text)
        n_words = max(len(words), 1)
        n_sents = max(len(sentences), 1)

        comp_pred, zippy_cross = compute_zippy_metrics(text)

        sent_lens = [max(len(tokenize_words(s)), 1) for s in sentences] or [n_words]
        mean_len = statistics.mean(sent_lens)
        if len(sent_lens) >= 2 and mean_len > 0:
            std_len = statistics.pstdev(sent_lens)
            burstiness_cv = min(1.2, std_len / mean_len)
        else:
            burstiness_cv = 0.40

        short_sentence_ratio = sum(1 for l in sent_lens if l <= 10) / len(sent_lens)  # noqa: E741
        long_sentence_ratio = sum(1 for l in sent_lens if l >= 20) / len(sent_lens)  # noqa: E741

        bins: dict[int, int] = {}
        for l in sent_lens:  # noqa: E741
            b = min(8, l // 6)
            bins[b] = bins.get(b, 0) + 1
        sent_entropy = 0.0
        for cnt in bins.values():
            p = cnt / len(sent_lens)
            if p > 0:
                sent_entropy -= p * math.log2(p)

        lower_text = text.lower()
        patterns_found: list[dict[str, Any]] = []
        vocab_hits = 0
        span_starts: list[int] = []
        span_ends: list[int] = []

        for phrase, pat in _BUZZWORD_PATTERNS:
            if phrase not in lower_text:
                continue
            non_overlapping: list[re.Match[str]] = []
            for m in pat.finditer(text):
                start, end = m.start(), m.end()
                pos = bisect.bisect_left(span_starts, start)
                if (pos > 0 and span_ends[pos - 1] > start) or (
                    pos < len(span_starts) and span_starts[pos] < end
                ):
                    continue
                span_starts.insert(pos, start)
                span_ends.insert(pos, end)
                non_overlapping.append(m)
            if non_overlapping:
                vocab_hits += len(non_overlapping)
                patterns_found.append(
                    {
                        "category": "AI Phrase / Collocation",
                        "pattern": phrase,
                        "count": len(non_overlapping),
                        "sample": non_overlapping[0].group(0),
                    }
                )

        for cjk_pat in CJK_AI_REPLACEMENTS:
            cnt = text.count(cjk_pat)
            if cnt > 0:
                vocab_hits += cnt
                patterns_found.append(
                    {
                        "category": "CJK AI Marker",
                        "pattern": cjk_pat,
                        "count": cnt,
                        "sample": cjk_pat,
                    }
                )

        ai_vocab_density = min(0.25, vocab_hits / n_words)

        adj_pairs = list(ADJ_NOUN_PAIR_RE.finditer(text))
        adj_noun_stack_density = min(0.20, len(adj_pairs) / n_words)
        if len(adj_pairs) >= 4:
            patterns_found.append(
                {
                    "category": "Stacked Adjective-Noun Pairs",
                    "pattern": "Descriptive modifier stacking",
                    "count": len(adj_pairs),
                    "sample": ", ".join(m.group(0) for m in adj_pairs[:3]),
                }
            )

        template_hits = 0
        for label, rx in (
            ("Negative Parallelism", NEGATIVE_PARALLELISM_RE),
            ("Forced Triad (Rule of Three)", FORCED_TRIAD_RE),
            ("Vague Attribution", VAGUE_ATTRIBUTION_RE),
            ("Superficial Participle Tail", SUPERFICIAL_PARTICIPLE_RE),
        ):
            found = list(rx.finditer(text))
            if found:
                template_hits += len(found)
                patterns_found.append(
                    {
                        "category": label,
                        "pattern": label,
                        "count": len(found),
                        "sample": found[0].group(0).strip()[:90],
                    }
                )

        nom_hits = sum(len(rx.findall(text)) for rx, _ in NOMINALIZATION_PATTERNS)
        if nom_hits:
            template_hits += nom_hits
            patterns_found.append(
                {
                    "category": "Nominalization / Padding",
                    "pattern": "the implementation/utilization/preservation of...",
                    "count": nom_hits,
                    "sample": f"{nom_hits} phrase(s)",
                }
            )

        part_hits = 0
        for s in sentences:
            if PARTICIPIAL_OPENER_RE.search(s):
                part_hits += 1
            if PARTICIPIAL_TAIL_DETECT_RE.search(s):
                part_hits += 1
        if part_hits:
            patterns_found.append(
                {
                    "category": "Participial Framing (Opener / Tail)",
                    "pattern": "By/As/Ing..., ... , forcing/carrying/found...",
                    "count": part_hits,
                    "sample": f"{part_hits} participial clause(s)",
                }
            )
        participial_clause_density = min(1.0, part_hits / n_sents)

        cjk_np = list(CJK_NEGATIVE_PARALLEL_RE.finditer(text))
        if cjk_np:
            template_hits += len(cjk_np)
            patterns_found.append(
                {
                    "category": "CJK Negative Parallelism",
                    "pattern": "不仅…更…",
                    "count": len(cjk_np),
                    "sample": cjk_np[0].group(0)[:60],
                }
            )

        staged_hits = 0
        for rx, _ in STAGED_OPENERS_RE + GRAND_CLOSERS_RE:
            for s in sentences:
                if rx.search(s):
                    staged_hits += 1
                    patterns_found.append(
                        {
                            "category": "Staged Opener / Closer",
                            "pattern": rx.pattern[:45],
                            "count": 1,
                            "sample": s[:90],
                        }
                    )
                    break
        template_hits += staged_hits
        rhetorical_template_density = min(1.0, template_hits / n_sents)

        connector_hits = 0
        starters: list[str] = []
        for s in sentences:
            s_words = tokenize_words(s)
            if not s_words:
                continue
            first = s_words[0].lower()
            starters.append(first)
            if first in FORMAL_CONNECTOR_STARTERS and re.match(
                rf"^\s*{re.escape(first)}\s*,", s, re.IGNORECASE
            ):
                connector_hits += 1
        if connector_hits:
            patterns_found.append(
                {
                    "category": "Formal Connector Opener",
                    "pattern": "Moreover / Furthermore / Meanwhile / ...",
                    "count": connector_hits,
                    "sample": f"{connector_hits} sentence(s)",
                }
            )
        connector_starter_ratio = min(1.0, connector_hits / n_sents)

        em_dashes = text.count("—") + text.count(" -- ")
        em_dash_density = min(0.15, em_dashes / n_words)
        if em_dashes >= 2:
            patterns_found.append(
                {
                    "category": "Em-Dash Overuse",
                    "pattern": "—",
                    "count": em_dashes,
                    "sample": f"{em_dashes} em-dashes",
                }
            )

        low_words = [w.lower() for w in words]
        if len(low_words) >= 6:
            bigrams = [
                f"{low_words[i]} {low_words[i + 1]}" for i in range(len(low_words) - 1)
            ]
            unique_bi = len(set(bigrams))
            ngram_repetition = max(0.0, min(1.0, 1.0 - (unique_bi / len(bigrams))))
        else:
            ngram_repetition = 0.08

        if len(starters) >= 2:
            starter_repetition = max(0.0, 1.0 - (len(set(starters)) / len(starters)))
        else:
            starter_repetition = 0.10

        unique_words = len(set(low_words))
        root_ttr = unique_words / math.sqrt(n_words)
        lexical_diversity = max(0.15, min(0.98, root_ttr / 11.0))

        passive_cnt = len(PASSIVE_BE_RE.findall(text))
        nominal_cnt = sum(
            1
            for w in low_words
            if len(w) > 6
            and w.endswith(("tion", "sion", "ment", "ness", "ity", "ance", "ence"))
        )
        passive_nominal_density = min(0.35, (passive_cnt + 0.5 * nominal_cnt) / n_words)

        contraction_hits = len(
            re.findall(r"\b\w+(?:'|’)(?:t|s|re|ve|ll|d|m)\b", text, re.IGNORECASE)
        )
        uncontracted_hits = sum(lower_text.count(k) for k in CONTRACTIONS_MAP)
        if contraction_hits + uncontracted_hits == 0:
            contraction_absence_score = 0.85 if n_words > 60 else 0.65
        else:
            contraction_absence_score = uncontracted_hits / (
                contraction_hits + uncontracted_hits
            )

        paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        if len(paras) >= 2:
            p_lens = [max(len(tokenize_words(p)), 1) for p in paras]
            p_cv = statistics.pstdev(p_lens) / max(statistics.mean(p_lens), 1.0)
            paragraph_uniformity = max(0.05, min(0.98, 1.0 - p_cv * 1.4))
        else:
            paragraph_uniformity = 0.55

        if watermarks_found > 0:
            patterns_found.append(
                {
                    "category": "Hidden Unicode Watermarks",
                    "pattern": "Zero-Width / Tracking Unicode",
                    "count": watermarks_found,
                    "sample": f"{watermarks_found} invisible char(s)",
                }
            )

        features = {
            "compression_predictability": round(comp_pred, 4),
            "zippy_cross_bias": round(zippy_cross, 4),
            "burstiness_cv": round(burstiness_cv, 4),
            "avg_sentence_length": round(mean_len, 2),
            "short_sentence_ratio": round(short_sentence_ratio, 4),
            "long_sentence_ratio": round(long_sentence_ratio, 4),
            "sentence_length_entropy": round(sent_entropy, 4),
            "ai_vocab_density": round(ai_vocab_density, 4),
            "adj_noun_stack_density": round(adj_noun_stack_density, 4),
            "rhetorical_template_density": round(rhetorical_template_density, 4),
            "participial_clause_density": round(participial_clause_density, 4),
            "connector_starter_ratio": round(connector_starter_ratio, 4),
            "em_dash_density": round(em_dash_density, 4),
            "ngram_repetition": round(ngram_repetition, 4),
            "starter_repetition": round(starter_repetition, 4),
            "lexical_diversity": round(lexical_diversity, 4),
            "passive_nominal_density": round(passive_nominal_density, 4),
            "contraction_absence_score": round(contraction_absence_score, 4),
            "paragraph_uniformity": round(paragraph_uniformity, 4),
            "sentence_ecod_uniformity": cls._compute_sentence_ecod_dispersion(
                sentences
            ),
        }
        return features, patterns_found

    @staticmethod
    def score_features(
        features: dict[str, float],
        word_count: int,
        watermarks_found: int,
        logprob_stats: dict[str, Any] | None = None,
    ) -> dict[str, float]:
        """Compute ECOD, COPOD, Cosine-KNN margin, and Logprob-fused AI probability."""
        ecod_ai_tail = 0.0
        ecod_human_tail = 0.0
        copod_joint = 0.0
        ai_vec: list[float] = []
        obs_vec: list[float] = []

        weighted_margin = 0.0
        total_weight = 0.0

        for fname, (
            h_mean,
            h_std,
            a_mean,
            a_std,
            direction,
        ) in FEATURE_CALIBRATION.items():
            val = features.get(fname, h_mean)
            w = FEATURE_WEIGHTS.get(fname, 1.0)

            z_h = (val - h_mean) / max(h_std, 1e-4)
            z_a = (val - a_mean) / max(a_std, 1e-4)

            p_human_non_ai = _normal_cdf(-direction * z_h)
            p_ai_non_human = _normal_cdf(direction * z_a)

            ecod_ai_tail += w * (-math.log(max(p_human_non_ai, 1e-4)))
            ecod_human_tail += w * (-math.log(max(p_ai_non_human, 1e-4)))

            skew_boost = 1.18 if direction * z_h > 1.0 else 0.90
            copod_joint += w * skew_boost * (-math.log(max(p_human_non_ai, 1e-4)))

            ll_h = -0.5 * (z_h**2) - math.log(max(h_std, 1e-4))
            ll_a = -0.5 * (z_a**2) - math.log(max(a_std, 1e-4))
            feat_llr = max(-2.2, min(2.6, ll_a - ll_h))
            weighted_margin += w * feat_llr
            total_weight += w

            scale = max(abs(a_mean - h_mean), h_std, 1e-3)
            obs_vec.append((val - h_mean) / scale)
            ai_vec.append((a_mean - h_mean) / scale)

        if _np is not None:
            vo = _np.array(obs_vec, dtype=float)
            va = _np.array(ai_vec, dtype=float)
            d_human = float(_np.linalg.norm(vo))
            d_ai = float(_np.linalg.norm(vo - va))
        else:
            d_human = math.sqrt(sum(x * x for x in obs_vec))
            d_ai = math.sqrt(
                sum((x - y) ** 2 for x, y in zip(obs_vec, ai_vec, strict=False))
            )

        knn_margin = (d_human - d_ai) / max(d_human + d_ai, 1e-6)

        ecod_diff = (ecod_ai_tail - ecod_human_tail) / max(total_weight, 1.0)
        llr_norm = weighted_margin / max(total_weight, 1.0)
        raw_logit = 0.65 * llr_norm + 0.50 * ecod_diff + 1.25 * knn_margin

        # Fuse real Ollama token-logprob predictability when available
        if logprob_stats and logprob_stats.get("available"):
            top5 = float(logprob_stats.get("top5_rate", 0.35))
            mean_lp = float(logprob_stats.get("mean_logprob", -4.5))
            # Human prose ~ top5 <= 0.32, mean_lp <= -4.6; AI prose ~ top5 >= 0.48, mean_lp >= -3.9
            lp_z = ((top5 - 0.38) / 0.14) + ((mean_lp - (-4.25)) / 0.70)
            raw_logit += 0.55 * max(-2.0, min(2.4, lp_z))

        if watermarks_found > 0:
            raw_logit += min(1.2, 0.35 * watermarks_found)

        if word_count < 45:
            damp = max(0.35, word_count / 45.0)
            raw_logit *= damp

        ai_prob = max(2.0, min(98.5, _sigmoid(raw_logit) * 100.0))
        return {
            "ai_probability": round(ai_prob, 1),
            "ecod_score": round(ecod_ai_tail / max(total_weight, 1.0), 3),
            "copod_score": round(copod_joint / max(total_weight, 1.0), 3),
            "knn_ai_margin": round(knn_margin, 3),
        }


class AIDetector:
    """Full document & sentence-level AI text detector."""

    @classmethod
    def analyze(cls, text: str, allow_ollama_probe: bool = False) -> dict[str, Any]:
        cleaned, wm_stats = scrub_watermarks(text or "")
        words = tokenize_words(cleaned)
        sentences = split_sentences(cleaned)
        word_count = len(words)
        sent_count = len(sentences)

        if word_count == 0:
            return {
                "ai_probability": 0.0,
                "verdict": "No Text",
                "risk_level": "human",
                "confidence": "Low",
                "metrics": {
                    "word_count": 0,
                    "sentence_count": 0,
                    "avg_sentence_length": 0.0,
                    "zippy_entropy": 0.0,
                    "zippy_cross_bias": 0.0,
                    "burstiness_cv": 0.0,
                    "lexical_diversity": 0.0,
                    "ecod_score": 0.0,
                    "copod_score": 0.0,
                    "knn_ai_margin": 0.0,
                    "ai_tell_count": 0,
                    "watermarks_found": wm_stats["total_removed"],
                    "logprob_model": None,
                    "logprob_top5_rate": None,
                    "logprob_mean": None,
                },
                "features": {},
                "detected_patterns": [],
                "sentence_analysis": [],
                "watermark_stats": wm_stats,
            }

        features, patterns = PyODStylometricScorer.extract_features(
            cleaned, watermarks_found=wm_stats["total_removed"]
        )
        logprob_stats = (
            OllamaLogprobScorer.score_text(cleaned)
            if (allow_ollama_probe and word_count >= 25)
            else {"available": False, "model": None}
        )
        if (
            logprob_stats.get("available")
            and logprob_stats.get("top5_rate", 0.0) >= 0.45
        ):
            patterns.append(
                {
                    "category": f"LLM Token Predictability ({logprob_stats.get('model')})",
                    "pattern": "High Top-5 continuation match",
                    "count": int(
                        round(
                            logprob_stats.get("top5_rate", 0)
                            * logprob_stats.get("probes", 1)
                        )
                    ),
                    "sample": f"Top-5={int(logprob_stats.get('top5_rate', 0) * 100)}%, mean logprob={logprob_stats.get('mean_logprob')}",
                }
            )

        scores = PyODStylometricScorer.score_features(
            features,
            word_count=word_count,
            watermarks_found=wm_stats["total_removed"],
            logprob_stats=logprob_stats,
        )

        sent_lens = [max(len(tokenize_words(s)), 1) for s in sentences]
        mean_sent_len = statistics.mean(sent_lens) if sent_lens else 15.0
        std_sent_len = statistics.pstdev(sent_lens) if len(sent_lens) > 1 else 6.0

        sentence_analysis: list[dict[str, Any]] = []
        for idx, sent in enumerate(sentences):
            s_words = tokenize_words(sent)
            s_flags: list[str] = []
            s_score = scores["ai_probability"] * 0.42

            sent_lower = sent.lower()
            for phrase, pat in _BUZZWORD_PATTERNS:
                if phrase in sent_lower and pat.search(sent):
                    s_flags.append(f"AI phrase: '{phrase}'")
                    s_score += 17.0
                    if len(s_flags) >= 4:
                        break
            for cjk_pat in CJK_AI_REPLACEMENTS:
                if cjk_pat in sent:
                    s_flags.append(f"CJK AI marker: '{cjk_pat}'")
                    s_score += 20.0

            adj_hits = len(ADJ_NOUN_PAIR_RE.findall(sent))
            if adj_hits >= 2:
                s_flags.append(f"Stacked modifiers ({adj_hits})")
                s_score += min(18.0, adj_hits * 6.0)

            if NEGATIVE_PARALLELISM_RE.search(sent) or CJK_NEGATIVE_PARALLEL_RE.search(
                sent
            ):
                s_flags.append("Negative parallelism ('not only/just ... but')")
                s_score += 20.0
            if FORCED_TRIAD_RE.search(sent):
                s_flags.append("Forced triad (rule of three)")
                s_score += 15.0
            if VAGUE_ATTRIBUTION_RE.search(sent):
                s_flags.append("Vague attribution")
                s_score += 15.0
            if PARTICIPIAL_OPENER_RE.search(sent):
                s_flags.append("Participial opener")
                s_score += 15.0
            if SUPERFICIAL_PARTICIPLE_RE.search(
                sent
            ) or PARTICIPIAL_TAIL_DETECT_RE.search(sent):
                s_flags.append("Participial tail")
                s_score += 16.0
            if any(rx.search(sent) for rx, _ in NOMINALIZATION_PATTERNS):
                s_flags.append("Nominalization padding")
                s_score += 12.0
            if any(rx.search(sent) for rx, _ in STAGED_OPENERS_RE + GRAND_CLOSERS_RE):
                s_flags.append("Staged opener / grand closer")
                s_score += 18.0

            if s_words:
                first_w = s_words[0].lower()
                if first_w in FORMAL_CONNECTOR_STARTERS and re.match(
                    rf"^\s*{re.escape(first_w)}\s*,", sent, re.IGNORECASE
                ):
                    s_flags.append(f"Formal starter: '{s_words[0]},'")
                    s_score += 14.0

            if "—" in sent or " -- " in sent:
                s_flags.append("Em-dash cadence")
                s_score += 9.0

            if len(s_words) >= 22:
                s_flags.append(f"Extended sentence ({len(s_words)} words)")
                s_score += 12.0
            elif (
                len(sent_lens) >= 3
                and features["burstiness_cv"] < 0.34
                and abs(len(s_words) - mean_sent_len) <= max(2.0, std_sent_len)
            ):
                s_flags.append("Uniform sentence length")
                s_score += 11.0

            if re.search(r"\b\w+(?:'|’)(?:t|s|re|ve|ll|d|m)\b", sent):
                s_score -= 12.0
            if len(s_words) <= 9 and not s_flags:
                s_score -= 15.0
            if "?" in sent and not s_flags:
                s_score -= 9.0

            s_score = max(3.0, min(98.0, s_score))
            s_label = (
                "ai" if s_score >= 60.0 else ("mixed" if s_score >= 35.0 else "human")
            )
            sentence_analysis.append(
                {
                    "index": idx,
                    "text": sent,
                    "word_count": len(s_words),
                    "ai_score": round(s_score, 1),
                    "label": s_label,
                    "flags": s_flags,
                }
            )

        ai_prob = scores["ai_probability"]
        if ai_prob >= 60.0:
            verdict = "Likely AI-Generated"
            risk_level = "ai"
        elif ai_prob >= 35.0:
            verdict = "Mixed / Lightly Edited"
            risk_level = "mixed"
        else:
            verdict = "Likely Human-Written"
            risk_level = "human"

        if word_count >= 100 and (ai_prob >= 72.0 or ai_prob <= 25.0):
            confidence = "High"
        elif word_count >= 40:
            confidence = "Medium"
        else:
            confidence = "Low"

        tell_count = sum(p.get("count", 1) for p in patterns)
        return {
            "ai_probability": ai_prob,
            "verdict": verdict,
            "risk_level": risk_level,
            "confidence": confidence,
            "metrics": {
                "word_count": word_count,
                "sentence_count": sent_count,
                "avg_sentence_length": features["avg_sentence_length"],
                "zippy_entropy": round(1.0 - features["compression_predictability"], 3),
                "zippy_cross_bias": features["zippy_cross_bias"],
                "burstiness_cv": features["burstiness_cv"],
                "lexical_diversity": features["lexical_diversity"],
                "ecod_score": scores["ecod_score"],
                "copod_score": scores["copod_score"],
                "knn_ai_margin": scores["knn_ai_margin"],
                "ai_tell_count": tell_count,
                "watermarks_found": wm_stats["total_removed"],
                "logprob_model": logprob_stats.get("model")
                if logprob_stats.get("available")
                else None,
                "logprob_top5_rate": logprob_stats.get("top5_rate")
                if logprob_stats.get("available")
                else None,
                "logprob_mean": logprob_stats.get("mean_logprob")
                if logprob_stats.get("available")
                else None,
            },
            "features": features,
            "detected_patterns": patterns,
            "sentence_analysis": sentence_analysis,
            "watermark_stats": wm_stats,
        }


# ---------------------------------------------------------------------------
# 8. Meaning-Preserving Text Humanizer (Deterministic + Adversarial Hybrid)
# ---------------------------------------------------------------------------


def _match_case(source: str, replacement: str) -> str:
    if not source or not replacement:
        return replacement
    if source.isupper() and len(source) > 1:
        return replacement.upper()
    if source[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


def _ensure_capital_start(text: str) -> str:
    s = text.lstrip()
    if not s:
        return s
    if s.startswith("__PAILOCK"):
        return s
    if s[0].islower():
        return s[0].upper() + s[1:]
    return s


def _lowercase_lead(text: str) -> str:
    s = text.strip()
    if not s or s.startswith("__PAILOCK"):
        return s
    if len(s) >= 2 and s[0].isupper() and s[1].isupper():
        return s
    if re.match(r"^I(?:\s|'|’|$)", s):
        return s
    return s[0].lower() + s[1:]


def _stable_variant_index(seed_text: str, salt: int, n_choices: int) -> int:
    digest = hashlib.sha256(
        f"{seed_text}:{salt}".encode("utf-8", errors="replace")
    ).digest()
    return digest[0] % max(n_choices, 1)


def _singular_present_verb(ing_word: str) -> str:
    w = ing_word.lower()
    if w in PARTICIPLE_TAIL_MAP:
        return PARTICIPLE_TAIL_MAP[w]
    if w.endswith("ing") and len(w) > 4:
        stem = w[:-3]
        if stem.endswith(("ss", "sh", "ch", "x", "z", "o")):
            return stem + "es"
        if len(stem) >= 2 and stem[-1] == stem[-2]:
            return stem[:-1] + "s"
        if stem in (
            "fac",
            "leav",
            "mak",
            "caus",
            "creat",
            "los",
            "us",
            "reduc",
            "produc",
            "increas",
            "decreas",
        ):
            return stem + "es"
        return stem + "s"
    return w


def _plural_present_verb(ing_word: str) -> str:
    w = ing_word.lower()
    if w.endswith("ing") and len(w) > 4:
        stem = w[:-3]
        if stem in (
            "fac",
            "leav",
            "mak",
            "caus",
            "creat",
            "los",
            "us",
            "reduc",
            "produc",
            "increas",
            "decreas",
            "surviv",
            "liv",
        ):
            return stem + "e"
        if len(stem) >= 2 and stem[-1] == stem[-2]:
            return stem[:-1]
        return stem
    return w


_VULGAR_SLANG_RE = re.compile(
    r"\b(?:[a-z]+-ass|badass|damn|damned|crap|crappy|shit|bullshit|fuck|fucking|helluva)\b",
    re.IGNORECASE,
)


class TextHumanizer:
    """Multi-pass syntactic, lexical & closed-loop adversarial humanizer."""

    SAFE_ALTERNATIVES: dict[str, tuple[str, ...]] = {
        "delve into": ("examine", "look into", "explore"),
        "delving into": ("examining", "looking into", "exploring"),
        "delves into": ("examines", "looks into", "explores"),
        "delve": ("look", "dig", "explore"),
        "leverage": ("use", "apply", "draw on"),
        "leveraging": ("using", "applying", "relying on"),
        "leveraged": ("used", "applied"),
        "leverages": ("uses", "applies"),
        "utilize": ("use", "apply"),
        "utilizing": ("using", "applying"),
        "utilized": ("used", "applied"),
        "utilizes": ("uses", "applies"),
        "bolster": ("strengthen", "support", "back up"),
        "bolstering": ("strengthening", "supporting", "backing up"),
        "bolstered": ("strengthened", "backed up"),
        "foster": ("encourage", "support", "build"),
        "fostering": ("encouraging", "building", "supporting"),
        "underscore": ("highlight", "show", "point to"),
        "underscoring": ("highlighting", "showing"),
        "underscores": ("highlights", "shows"),
        "showcase": ("show", "present", "display"),
        "showcasing": ("showing", "displaying"),
        "showcases": ("shows", "presents"),
        "streamline": ("simplify", "speed up"),
        "streamlining": ("simplifying", "speeding up"),
        "pivotal": ("key", "central", "major"),
        "crucial": ("important", "key", "main"),
        "vital": ("essential", "key", "core"),
        "paramount": ("essential", "critical", "central"),
        "multifaceted": ("complex", "varied", "layered"),
        "holistic": ("complete", "full", "broad"),
        "comprehensive": ("thorough", "full", "detailed"),
        "meticulous": ("careful", "close"),
        "meticulously": ("carefully", "closely"),
        "seamless": ("smooth", "clean", "direct"),
        "seamlessly": ("smoothly", "cleanly"),
        "robust": ("strong", "reliable", "solid"),
        "intricate": ("detailed", "complex"),
        "tapestry": ("mix", "blend"),
        "landscape": ("field", "area", "space"),
        "realm": ("area", "domain", "field"),
        "paradigm": ("model", "approach", "framework"),
        "synergy": ("coordination", "combined effect"),
        "cornerstone": ("foundation", "basis"),
        "beacon": ("example", "model"),
        "vibrant": ("active", "lively"),
        "ever-evolving": ("changing", "shifting"),
        "fast-paced": ("busy", "rapid"),
        "groundbreaking": ("original", "new"),
        "cutting-edge": ("modern", "recent"),
        "state-of-the-art": ("modern", "current"),
        "transformative": ("major", "far-reaching"),
        "unprecedented": ("rare", "unmatched"),
        "myriad": ("many", "numerous"),
        "plethora": ("many", "a range of"),
        "facilitate": ("support", "enable", "help"),
        "facilitating": ("supporting", "enabling"),
        "facilitated": ("enabled", "supported"),
        "serves as a testament to": ("shows", "demonstrates", "points to"),
        "stands as a testament to": ("shows", "demonstrates"),
        "stand as a testament to": ("show", "demonstrate"),
        "plays a crucial role in": ("matters for", "shapes"),
        "plays a vital role in": ("drives", "shapes"),
        "plays a pivotal role in": ("drives", "shapes"),
        "plays a significant role in": ("influences", "shapes"),
        "play an irreplaceable role in": ("have a unique part in", "matter deeply for"),
        "plays an irreplaceable role in": (
            "has a unique part in",
            "matters deeply for",
        ),
        "in order to": ("to",),
        "due to the fact that": ("because", "since"),
        "in light of the fact that": ("since", "because"),
        "with respect to": ("regarding", "on"),
        "a wide array of": ("many", "various"),
        "a wide range of": ("many", "different"),
        "a broad spectrum of": ("many", "different"),
        "a myriad of": ("many", "dozens of"),
    }

    @classmethod
    def _rewrite_sentence_deterministic(
        cls,
        sentence: str,
        sent_idx: int,
        tone: str,
        strength: str,
    ) -> str:
        s = sentence.strip()
        if not s:
            return s

        for rx in CHAT_LEFTOVERS_RE:
            s = rx.sub("", s).strip()
        for rx, repl in STAGED_OPENERS_RE:
            if rx.search(s):
                s = rx.sub(repl, s, count=1).strip()
                s = _ensure_capital_start(s)
        for rx, repl in GRAND_CLOSERS_RE:
            if rx.search(s):
                s = rx.sub(repl, s, count=1).strip()
                s = _ensure_capital_start(s)

        if not s:
            return ""

        m_conn = re.match(r"^\s*([A-Za-z]+)\s*,\s+(.*)$", s)
        if m_conn:
            conn_key = m_conn.group(1).lower()
            rest = m_conn.group(2).strip()
            if conn_key in FORMAL_CONNECTOR_STARTERS:
                acad_alt, cas_alt = FORMAL_CONNECTOR_STARTERS[conn_key]
                if strength == "strong" and sent_idx % 2 == 1:
                    s = _ensure_capital_start(rest)
                elif (
                    conn_key in ("moreover", "furthermore", "additionally", "meanwhile")
                    and strength in ("balanced", "strong")
                    and sent_idx % 3 == 0
                ):
                    s = _ensure_capital_start(rest)
                else:
                    chosen = acad_alt if tone in ("academic", "technical") else cas_alt
                    if chosen:
                        s = f"{chosen} {_lowercase_lead(rest)}".strip()
                    else:
                        s = _ensure_capital_start(rest)

        m_np = NEGATIVE_PARALLELISM_RE.search(s)
        if m_np:
            x_part = m_np.group(1).strip().rstrip(",;")
            y_part = m_np.group(2).strip()
            if tone == "academic":
                replacement = (
                    f"{x_part} along with {y_part}"
                    if sent_idx % 2 == 0
                    else f"both {x_part} and {y_part}"
                )
            else:
                replacement = f"{x_part} and {y_part}"
            s = s[: m_np.start()] + replacement + s[m_np.end() :]

        m_cjk_np = CJK_NEGATIVE_PARALLEL_RE.search(s)
        if m_cjk_np:
            s = CJK_NEGATIVE_PARALLEL_RE.sub(r"\1，同时也\2", s)

        if strength in ("balanced", "strong"):

            def _break_triad(m: re.Match[str]) -> str:
                a, b, c = m.group(1), m.group(2), m.group(3)
                after = m.group(4) or ""
                if after:
                    return f"{b}, {a}, and {c}{after}"
                if sent_idx % 2 == 0:
                    return f"{a} and {b}, plus {c}"
                return f"{a} and {b}, along with {c}"

            s = _TRIAD_CTX_RE.sub(_break_triad, s, count=1)

        if tone in ("standard", "casual") and "as well as" in s.lower():
            s = re.sub(r",?\s*\bas well as\b\s*", ", and ", s, flags=re.IGNORECASE)

        if "—" in s or " -- " in s:
            if _EM_DASH_PAIR_RE.search(s):
                s = _EM_DASH_PAIR_RE.sub(r", \1, ", s)
            s = _EM_DASH_SINGLE_RE.sub(", ", s)
            s = _DOUBLE_COMMA_RE.sub(",", s)

        for nom_rx, nom_rep in NOMINALIZATION_PATTERNS:
            if nom_rx.search(s):
                s = nom_rx.sub(lambda m, _rep=nom_rep: _match_case(m.group(0), _rep), s)

        if strength in ("balanced", "strong"):
            m_roam = re.match(
                r"^\s*(?:Beyond|Aside from|On top of)\s+([^,\n]{4,70}),\s+(elephants|they|people|animals|teams|systems)\s+(.+)$",
                s,
                re.IGNORECASE,
            )
            if m_roam:
                noun_p = m_roam.group(1).strip()
                subj_p = m_roam.group(2).strip()
                rest_p = m_roam.group(3).strip()
                s = f"{_ensure_capital_start(subj_p)} bring {noun_p}, and they also {rest_p}"
            m_part_op = re.match(
                r"^\s*Roaming\s+([^,\n]{4,75}),\s+(?:these|the)\s+([a-z\s]{3,30}?)\s+(have\s+.+|are\s+.+|live\s+.+)$",
                s,
                re.IGNORECASE,
            )
            if m_part_op:
                place_p = m_part_op.group(1).strip()
                subj_p = m_part_op.group(2).strip()
                rest_p = m_part_op.group(3).strip()
                s = f"{_ensure_capital_start(subj_p)} roam {place_p}, and they {rest_p}"

        if strength in ("balanced", "strong"):
            m_with = WITH_PARTICIPLE_TAIL_RE.search(s)
            if m_with and len(tokenize_words(s[: m_with.start()])) >= 6:
                subj = m_with.group(1).strip()
                ing_v = m_with.group(2).strip()
                rest_tail = m_with.group(3).strip().rstrip(".")
                lead = s[: m_with.start()].rstrip(",; ")
                if not lead.endswith((".", "!", "?")):
                    lead += "."
                is_plural = subj.lower().endswith("s") and not subj.lower().endswith(
                    ("ss", "us", "is")
                )
                v_finite = (
                    _plural_present_verb(ing_v)
                    if is_plural
                    else _singular_present_verb(ing_v)
                )
                rest_tail = re.sub(
                    r"\band\s+([a-z]{3,}ing)\b",
                    lambda m2: (
                        "and "
                        + (
                            _plural_present_verb(m2.group(1))
                            if is_plural
                            else _singular_present_verb(m2.group(1))
                        )
                    ),
                    rest_tail,
                    count=1,
                )
                s = f"{lead} {_ensure_capital_start(subj)} {v_finite} {rest_tail}."

        if strength in ("balanced", "strong"):
            m_pt = PARTICIPLE_SPLIT_RE.search(s)
            if m_pt:
                part_key = re.sub(r"\s+", " ", m_pt.group(1).lower().strip())
                tail_rest = m_pt.group(2).strip().rstrip(".")
                conj_verb = PARTICIPLE_TAIL_MAP.get(part_key)
                if conj_verb and len(tokenize_words(s[: m_pt.start()])) >= 7:
                    lead = s[: m_pt.start()].rstrip(",; ")
                    if not lead.endswith((".", "!", "?")):
                        lead += "."
                    pronoun = "This" if tone in ("academic", "technical") else "That"
                    s = f"{lead} {pronoun} {conj_verb} {tail_rest}."

        if strength in ("balanced", "strong"):
            m_by = re.match(
                r"^\s*By\s+([a-z]+ing)\s+([^,\n]{3,65}),\s+(they|we|it|people|teams|companies|animals|elephants)\s+([a-z]+)\s+(.+)$",
                s,
                re.IGNORECASE,
            )
            if m_by:
                ing_v = m_by.group(1)
                obj_x = m_by.group(2).strip()
                subj = m_by.group(3).strip()
                main_v = m_by.group(4).strip()
                rest_p = m_by.group(5).strip()
                is_plural = subj.lower() in (
                    "they",
                    "we",
                    "people",
                    "teams",
                    "companies",
                    "animals",
                    "elephants",
                )
                first_v = (
                    _plural_present_verb(ing_v)
                    if is_plural
                    else _singular_present_verb(ing_v)
                )
                s = f"{_ensure_capital_start(subj)} {first_v} {obj_x}. As a result, {_lowercase_lead(subj)} {main_v} {rest_p}"

        if strength == "strong" and len(tokenize_words(s)) >= 16 and sent_idx % 2 == 1:
            inv_m = re.match(
                r"^([^.;!?]{25,}?),\s+(because|although|while|since)\s+([^.;!?]{15,})([.!?])$",
                s,
                re.IGNORECASE,
            )
            if inv_m:
                main_c = inv_m.group(1).strip()
                conj = inv_m.group(2).strip()
                sub_c = inv_m.group(3).strip()
                punct = inv_m.group(4)
                s = f"{_ensure_capital_start(conj)} {sub_c}, {_lowercase_lead(main_c)}{punct}"

        s_lower = s.lower()
        for phrase, pat in _BUZZWORD_PATTERNS:
            if phrase in s_lower and pat.search(s):
                choices = cls.SAFE_ALTERNATIVES.get(phrase)
                if choices:
                    if tone in ("academic", "technical"):
                        pick = choices[0]
                    else:
                        pick = choices[_stable_variant_index(s, sent_idx, len(choices))]
                else:
                    acad_rep, cas_rep = AI_BUZZWORD_REPLACEMENTS[phrase]
                    pick = acad_rep if tone in ("academic", "technical") else cas_rep
                s = pat.sub(lambda m, _pick=pick: _match_case(m.group(0), _pick), s)
                s_lower = s.lower()

        for cjk_k, cjk_v in CJK_AI_REPLACEMENTS.items():
            if cjk_k in s:
                s = s.replace(cjk_k, cjk_v)

        if tone in ("standard", "casual") and strength in ("balanced", "strong"):
            s_lower = s.lower()
            for full_form, short_form, rx_c in _CONTRACTION_PATTERNS:
                if full_form in s_lower and rx_c.search(s):
                    s = rx_c.sub(
                        lambda m, _short=short_form: _match_case(m.group(0), _short), s
                    )
                    s_lower = s.lower()

        _an_to_a_exc = ("hour", "honest", "honor", "honour", "heir")
        _a_to_an_exc = (
            "use",
            "user",
            "used",
            "useful",
            "useless",
            "usual",
            "usually",
            "uni",
            "euro",
            "one",
            "once",
        )

        def _fix_a_an(m: re.Match[str]) -> str:
            art, nxt = m.group(1), m.group(2)
            low = nxt.lower()
            is_vowel_sound = low[0] in "aeiou" and not any(
                low.startswith(p) for p in _a_to_an_exc
            )
            if any(low.startswith(p) for p in _an_to_a_exc):
                is_vowel_sound = True
            target = "an" if is_vowel_sound else "a"
            if art[0].isupper():
                target = target.capitalize()
            return f"{target} {nxt}"

        s = _FIX_A_AN_RE.sub(_fix_a_an, s)
        s = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", s)
        s = _MULTI_DOT_RE.sub(".", s)
        s = _MULTI_SPACE_RE.sub(" ", s).strip()
        return _ensure_capital_start(s)

    @staticmethod
    def _rebalance_burstiness(sentences: list[str], strength: str) -> list[str]:
        if len(sentences) < 2 or strength == "light":
            return sentences

        split_threshold = 17 if strength == "strong" else 21
        out: list[str] = []
        i = 0
        while i < len(sentences):
            curr = sentences[i]
            w_curr = len(tokenize_words(curr))

            if w_curr >= split_threshold:
                split_m = re.search(
                    r"^(.{24,}?)(?:;\s+|,\s+(?:which|thereby|while|whereas|although)\s+|,\s+and\s+(?=(?:this|it|they|these|that|prominent|smaller|most|some|many)\b))(.{14,})$",
                    curr,
                )
                if split_m:
                    left = split_m.group(1).strip().rstrip(",;:")
                    right_raw = split_m.group(2).strip()
                    if not left.endswith((".", "!", "?")):
                        left += "."
                    mid_slice = curr[len(split_m.group(1)) : len(split_m.group(1)) + 16]
                    if re.search(r",\s+which\s+", mid_slice, re.IGNORECASE):
                        right_raw = "This " + right_raw
                    elif re.search(r",\s+thereby\s+", mid_slice, re.IGNORECASE):
                        right_raw = "Doing so " + right_raw
                    elif re.search(r",\s+while\s+", mid_slice, re.IGNORECASE):
                        right_raw = "At the same time, " + _lowercase_lead(right_raw)
                    out.append(left)
                    out.append(_ensure_capital_start(right_raw))
                    i += 1
                    continue

            if (
                strength == "strong"
                and i + 1 < len(sentences)
                and 7 <= w_curr <= 14
                and 7 <= len(tokenize_words(sentences[i + 1])) <= 14
                and i % 4 == 1
                and curr.endswith(".")
                and not curr.endswith("..")
            ):
                nxt = sentences[i + 1].strip()
                skip_starts = (
                    "__PAILOCK",
                    "Note ",
                    "Remember ",
                    "Consider ",
                    "Keep ",
                    "However,",
                    "Still,",
                    "Yet ",
                    "Also,",
                    "Plus,",
                    "Overall,",
                    "On balance,",
                    "Beyond that,",
                    "So,",
                    "This ",
                    "That ",
                    "On top of that,",
                    "Because of that,",
                    "What's more,",
                    "Even so,",
                    "As a result,",
                    "At the same time,",
                )
                if nxt and not any(nxt.startswith(p) for p in skip_starts):
                    merged = f"{curr[:-1]}, and {_lowercase_lead(nxt)}"
                    out.append(merged)
                    i += 2
                    continue

            out.append(curr)
            i += 1
        return out

    @classmethod
    def _humanize_paragraph_deterministic(
        cls,
        paragraph: str,
        tone: str,
        strength: str,
        protected_terms: Sequence[str] | None,
    ) -> tuple[str, list[dict[str, str]]]:
        masked, locks = SemanticGuard.lock_spans(paragraph, protected_terms)
        sentences = split_sentences(masked)
        if not sentences:
            return paragraph, []

        rewritten_sents: list[str] = []
        changes: list[dict[str, str]] = []

        for idx, sent in enumerate(sentences):
            cand = cls._rewrite_sentence_deterministic(
                sent, idx, tone=tone, strength=strength
            )
            if not cand:
                orig_unlocked = SemanticGuard.unlock_spans(sent, locks)
                if len(tokenize_words(orig_unlocked)) <= 10:
                    changes.append(
                        {"original": orig_unlocked, "rewritten": "(removed AI filler)"}
                    )
                else:
                    rewritten_sents.append(sent)
                continue

            orig_unlocked = SemanticGuard.unlock_spans(sent, locks)
            cand_unlocked = SemanticGuard.unlock_spans(cand, locks)

            check = SemanticGuard.verify_preservation(
                orig_unlocked, cand_unlocked, protected_terms
            )
            if not check.passed:
                rewritten_sents.append(sent)
            else:
                rewritten_sents.append(cand)
                if orig_unlocked.strip() != cand_unlocked.strip():
                    changes.append(
                        {
                            "original": orig_unlocked.strip(),
                            "rewritten": cand_unlocked.strip(),
                        }
                    )

        expanded_sents: list[str] = []
        for rs in rewritten_sents:
            expanded_sents.extend(split_sentences(rs))

        balanced = cls._rebalance_burstiness(expanded_sents, strength=strength)

        if strength in ("balanced", "strong") and len(balanced) >= 3:
            seen_starters: set[str] = set()
            for idx, b_sent in enumerate(balanced):
                b_words = tokenize_words(b_sent)
                if not b_words:
                    continue
                first = b_words[0].lower()
                if first in seen_starters and first in (
                    "this",
                    "these",
                    "additionally",
                    "also",
                    "furthermore",
                ):
                    if first == "also" and b_sent.lower().startswith("also, "):
                        balanced[idx] = _ensure_capital_start(b_sent[6:])
                seen_starters.add(first)

        joined = " ".join(balanced)
        restored = SemanticGuard.unlock_spans(joined, locks)
        return restored, changes

    @classmethod
    def _build_chunk_prompt(
        cls,
        chunk_text: str,
        anchors: list[str],
        tone: str,
        variant_idx: int,
        voice_sample: str = "",
    ) -> tuple[str, str]:
        anchors_str = (
            ", ".join(anchors)
            if anchors
            else "(keep every fact, number, place, and entity)"
        )
        voice_block = (
            f"\nAUTHOR VOICE REFERENCE (mirror this sentence rhythm & register, NEVER copy its facts):\n{voice_sample[:600]}\n"
            if voice_sample.strip()
            else ""
        )
        style_directive = (
            "Strategy A — High-Burstiness Plainspoken Prose: Mix at least ONE very short 4-7 word punchy sentence "
            "directly beside a longer 18-24 word conversational sentence. Use verbs instead of stacked adjective-noun pairs."
            if variant_idx == 0
            else "Strategy B — Natural Inverted Flow: Start with concrete action or cause-before-effect, use unexpected everyday "
            "word choices (not safe textbook idioms), include contractions when appropriate for tone, and keep sentences uneven."
        )
        tone_note = (
            "Keep formal academic register (NO contractions like don't/it's), but write plainly like a sharp human scholar."
            if tone == "academic"
            else (
                "Keep technical precision without padded transitions or clichés."
                if tone == "technical"
                else "Use natural contractions (they're, it's, don't, that's) and everyday spoken rhythm."
            )
        )

        sys_prompt = (
            "You rewrite AI text so it scores below 15% AI on Turnitin, GPTZero, Originality.ai, ZeroGPT, and Copyleaks.\n"
            "EXAMPLE OF THE EXACT STYLE SHIFT NEEDED:\n"
            'AI: "Beyond their towering size and gentle presence, elephants play an irreplaceable role in maintaining the balance of the natural world."\n'
            'HUMAN: "Elephants are huge and calm, sure, yet they also do heavy work that keeps whole ecosystems running smoothly."\n\n'
            f"{style_directive}\n"
            f"REGISTER: {tone_note}\n"
            "NON-NEGOTIABLE RULES:\n"
            f"1. REQUIRED ANCHORS (keep EVERY one intact, never mix facts between subjects): {anchors_str}\n"
            "2. Keep ALL facts, species distinctions, and scope qualifiers ('only in males'). Keep all original polarity (never invert positive claims into negatives).\n"
            "3. Clean, respectful English: NEVER use profanity or vulgar slang (like '-ass', 'damn', 'crap'), and NEVER invent filler.\n"
            "4. FORBIDDEN PHRASES & INTROS: NEVER write 'Here is a rewritten version', 'In fact,', 'Indeed,', 'Moreover,', 'Furthermore,', 'Beyond', "
            "'as well as', 'iconic symbol', 'gentle nature', 'massive size', 'capable of', 'able to', 'immense', 'notable', 'irreplaceable'.\n"
            "5. Destroy adjective-noun pairs: replace them with plain verbs or ordinary nouns ('dense tropical forests' -> 'thick rain woods').\n"
            "6. Avoid '-ing' participial openers ('Roaming...', 'By pushing...', 'Trekking...', 'Crushing...') and trailing participle clauses.\n"
            "7. Vary sentence lengths sharply (4-7 word sentences next to 18-25 word sentences) with unexpected, natural everyday phrasing.\n"
            "8. Output ONLY one continuous rewritten paragraph with zero preamble or commentary."
            f"{voice_block}"
        )
        return sys_prompt, f"REWRITE THIS PARAGRAPH:\n{chunk_text}"

    @classmethod
    def _build_refinement_prompt(
        cls,
        flagged_sentences: list[dict[str, Any]],
        anchors: list[str],
        tone: str,
        high_logprob: bool = False,
    ) -> tuple[str, str]:
        lines = [
            f'{i + 1}. "{s["text"]}"  [Flags: {", ".join(s.get("flags") or ["Uniform cadence / predictable phrasing"])}]'
            for i, s in enumerate(flagged_sentences)
        ]
        anchors_str = (
            ", ".join(anchors) if anchors else "(preserve all facts and entities)"
        )
        lp_note = (
            "IMPORTANT: Word choices are currently too statistically predictable (top-5 LLM token match). "
            "Swap standard idioms for fresh, concrete everyday phrasing!\n"
            if high_logprob
            else ""
        )
        sys_prompt = (
            "Rewrite ONLY these flagged sentences so Turnitin, GPTZero, and stylometry score them as human (<15% AI).\n"
            f"Tone: {tone}. Keep EVERY anchor/entity/number intact: {anchors_str}.\n"
            f"{lp_note}"
            "Fixes required:\n"
            "- Split any long uniform sentence into a short 4-7 word punchy sentence plus a natural follow-up clause.\n"
            "- Strip adjective-noun stacking ('strong family bonds', 'severe threats') into plain active verbs.\n"
            "- Avoid 'In fact,', 'as well as', '-ing' openers/tails, and clichés.\n"
            "Return the rewritten items separated by newlines in exact numbered order (1., 2., ...)."
        )
        return sys_prompt, "FLAGGED SENTENCES:\n" + "\n".join(lines)

    @classmethod
    def _invoke_llm(
        cls,
        llm_callback: Callable[..., tuple[bool, str]],
        sys_p: str,
        usr_p: str,
        temperature: float = 0.78,
    ) -> tuple[bool, str]:
        """Support both 2-arg (sys, usr) and 3-arg (sys, usr, temperature) callbacks."""
        try:
            return llm_callback(sys_p, usr_p, temperature)  # type: ignore[call-arg]
        except TypeError:
            return llm_callback(sys_p, usr_p)

    @classmethod
    def humanize(
        cls,
        text: str,
        mode: str = "deterministic",
        tone: str = "academic",
        strength: str = "balanced",
        protected_terms: Sequence[str] | None = None,
        voice_sample: str = "",
        llm_callback: Callable[..., tuple[bool, str]] | None = None,
        allow_ollama_probe: bool = False,
    ) -> dict[str, Any]:
        """Run detection -> chunked multi-candidate tournament -> Round 2 refinement -> re-detection."""
        raw_text = text or ""
        if not raw_text.strip():
            return {
                "success": False,
                "error": "Input text is empty.",
                "original_text": raw_text,
                "humanized_text": "",
            }

        norm_tone = tone.lower().strip() if tone else "academic"
        if norm_tone not in ("academic", "standard", "casual", "technical"):
            norm_tone = "academic"
        norm_strength = strength.lower().strip() if strength else "balanced"
        if norm_strength not in ("light", "balanced", "strong"):
            norm_strength = "balanced"
        norm_mode = mode.lower().strip() if mode else "deterministic"
        if norm_mode not in ("deterministic", "hybrid"):
            norm_mode = "deterministic"

        clean_terms = [t.strip() for t in (protected_terms or []) if t and t.strip()]
        scrubbed, wm_stats = scrub_watermarks(raw_text)
        before_report = AIDetector.analyze(
            raw_text, allow_ollama_probe=allow_ollama_probe
        )

        pass_history: list[dict[str, Any]] = [
            {"stage": "Original", "ai_score": before_report["ai_probability"]}
        ]

        paragraphs = re.split(r"(\n\s*\n)", scrubbed)
        det_parts: list[str] = []
        all_changes: list[dict[str, str]] = []

        for part in paragraphs:
            if (
                not part
                or re.fullmatch(r"\n\s*\n", part)
                or re.match(r"^\s*(?:#{1,6}\s+|```)", part)
            ):
                det_parts.append(part)
                continue
            rewritten_p, p_changes = cls._humanize_paragraph_deterministic(
                part,
                tone=norm_tone,
                strength=norm_strength,
                protected_terms=clean_terms,
            )
            det_parts.append(rewritten_p)
            all_changes.extend(p_changes)

        candidate_text = "".join(det_parts).strip()
        used_engine = "deterministic"
        llm_fallback_reason: str | None = None

        # Phase 2: Paragraph-Chunked Multi-Candidate Adversarial Tournament
        if norm_mode == "hybrid" and llm_callback is not None:
            hybrid_parts: list[str] = []
            chunk_successes = 0
            chunk_attempts = 0
            temps = (0.86, 0.98) if norm_strength in ("balanced", "strong") else (0.76,)

            for p_idx, part in enumerate(paragraphs):
                if (
                    not part
                    or re.fullmatch(r"\n\s*\n", part)
                    or re.match(r"^\s*(?:#{1,6}\s+|```)", part)
                ):
                    hybrid_parts.append(part)
                    continue

                chunk_attempts += 1
                det_fallback = det_parts[p_idx] if p_idx < len(det_parts) else part
                chunk_anchors = SemanticGuard.extract_anchors(
                    part, clean_terms, include_proper_entities=True
                )

                # Always include deterministic rewrite as safe contender in tournament
                contenders: list[tuple[str, float, str]] = []
                det_sem = SemanticGuard.verify_preservation(
                    part, det_fallback, clean_terms, allow_heavy_paraphrase=True
                )
                if det_sem.passed:
                    det_det = AIDetector.analyze(det_fallback, allow_ollama_probe=False)
                    contenders.append((det_fallback, det_det["ai_probability"], "det"))

                for v_idx, temp in enumerate(temps):
                    sys_p, usr_p = cls._build_chunk_prompt(
                        part,
                        chunk_anchors,
                        tone=norm_tone,
                        variant_idx=v_idx,
                        voice_sample=voice_sample,
                    )
                    try:
                        ok_llm, llm_reply = cls._invoke_llm(
                            llm_callback, sys_p, usr_p, temperature=temp
                        )
                    except Exception:
                        ok_llm, llm_reply = False, ""

                    if not ok_llm or not str(llm_reply).strip():
                        continue

                    cleaned_llm, _ = scrub_watermarks(
                        strip_llm_artifacts(str(llm_reply))
                    )
                    if _VULGAR_SLANG_RE.search(cleaned_llm):
                        continue
                    # Post-clean leftover AI tells & grammar glitches without hurting natural LLM flow
                    polished, _ = cls._humanize_paragraph_deterministic(
                        cleaned_llm,
                        tone=norm_tone,
                        strength="balanced",
                        protected_terms=clean_terms,
                    )
                    polished, _ = GrammarChecker.apply_safe_fixes(
                        polished, tone=norm_tone
                    )
                    sem = SemanticGuard.verify_preservation(
                        part, polished, clean_terms, allow_heavy_paraphrase=True
                    )
                    if sem.passed:
                        rep = AIDetector.analyze(polished, allow_ollama_probe=False)
                        contenders.append(
                            (polished, rep["ai_probability"], f"llm_v{v_idx + 1}")
                        )

                llm_contenders = [c for c in contenders if c[2].startswith("llm")]
                if llm_contenders:
                    # Pick LLM candidate with lowest AI score (preferring LLM over deterministic when both pass)
                    best_chunk, _score, _tag = min(llm_contenders, key=lambda x: x[1])
                    hybrid_parts.append(best_chunk)
                    chunk_successes += 1
                else:
                    hybrid_parts.append(det_fallback)

            if chunk_successes > 0:
                curr_text = "".join(hybrid_parts).strip()
                curr_stylo_rep = AIDetector.analyze(curr_text, allow_ollama_probe=False)
                curr_rep = (
                    AIDetector.analyze(curr_text, allow_ollama_probe=True)
                    if allow_ollama_probe
                    else curr_stylo_rep
                )
                pass_history.append(
                    {
                        "stage": "Round 1 Tournament",
                        "ai_score": curr_rep["ai_probability"],
                    }
                )
                candidate_text = curr_text
                used_engine = "hybrid_adversarial_v2"

                # Closed-loop critic rounds (Round 2 & 3) until target < 19.5% AI (Green)
                if (
                    norm_strength in ("balanced", "strong")
                    and curr_rep["ai_probability"] >= 19.5
                ):
                    doc_anchors = SemanticGuard.extract_anchors(
                        scrubbed, clean_terms, include_proper_entities=True
                    )
                    high_lp = bool(
                        (
                            (curr_rep.get("metrics") or {}).get("logprob_top5_rate")
                            or (before_report.get("metrics") or {}).get(
                                "logprob_top5_rate"
                            )
                            or 0.0
                        )
                        >= 0.45
                    )
                    for round_num, ref_temp in ((2, 0.94), (3, 1.02)):
                        if curr_rep["ai_probability"] < 19.5:
                            break
                        flagged = sorted(
                            [
                                s
                                for s in curr_rep.get("sentence_analysis", [])
                                if s.get("ai_score", 0) >= 20.0
                            ],
                            key=lambda item: item.get("ai_score", 0),
                            reverse=True,
                        )[:7]
                        if not flagged:
                            break
                        ref_sys, ref_usr = cls._build_refinement_prompt(
                            flagged, doc_anchors, tone=norm_tone, high_logprob=high_lp
                        )
                        try:
                            ok_ref, ref_reply = cls._invoke_llm(
                                llm_callback, ref_sys, ref_usr, temperature=ref_temp
                            )
                        except Exception:
                            ok_ref, ref_reply = False, ""
                        if not ok_ref or not str(ref_reply).strip():
                            continue
                        ref_clean = strip_llm_artifacts(str(ref_reply))
                        parsed_lines: dict[int, str] = {}
                        fallback_seq: list[str] = []
                        for ln in ref_clean.splitlines():
                            st_ln = ln.strip()
                            if not st_ln:
                                continue
                            m_num = re.match(r"^\s*(\d+)[.)]\s*(.+)$", st_ln)
                            if m_num:
                                parsed_lines[int(m_num.group(1)) - 1] = (
                                    m_num.group(2).strip().strip('"')
                                )
                            else:
                                fallback_seq.append(st_ln.strip('"'))

                        updated_text = candidate_text
                        applied_any = False
                        for f_idx, orig_s in enumerate(flagged):
                            new_raw = parsed_lines.get(f_idx)
                            if new_raw is None and len(fallback_seq) == len(flagged):
                                new_raw = fallback_seq[f_idx]
                            if not new_raw:
                                continue
                            new_raw = strip_llm_artifacts(new_raw)
                            if not new_raw or _VULGAR_SLANG_RE.search(new_raw):
                                continue
                            new_polished, _ = cls._humanize_paragraph_deterministic(
                                new_raw,
                                tone=norm_tone,
                                strength="balanced",
                                protected_terms=clean_terms,
                            )
                            new_polished, _ = GrammarChecker.apply_safe_fixes(
                                new_polished, tone=norm_tone
                            )
                            s_sem = SemanticGuard.verify_preservation(
                                orig_s["text"],
                                new_polished,
                                clean_terms,
                                allow_heavy_paraphrase=True,
                            )
                            if s_sem.passed and orig_s["text"] in updated_text:
                                updated_text = updated_text.replace(
                                    orig_s["text"], new_polished, 1
                                )
                                applied_any = True

                        if applied_any:
                            full_sem = SemanticGuard.verify_preservation(
                                scrubbed,
                                updated_text,
                                clean_terms,
                                allow_heavy_paraphrase=True,
                            )
                            if full_sem.passed:
                                r_stylo = AIDetector.analyze(
                                    updated_text, allow_ollama_probe=False
                                )
                                if (
                                    r_stylo["ai_probability"]
                                    <= curr_stylo_rep["ai_probability"]
                                ):
                                    candidate_text = updated_text
                                    curr_stylo_rep = r_stylo
                                    curr_rep = (
                                        AIDetector.analyze(
                                            updated_text, allow_ollama_probe=True
                                        )
                                        if allow_ollama_probe and round_num == 2
                                        else r_stylo
                                    )
                                    pass_history.append(
                                        {
                                            "stage": f"Round {round_num} Refinement",
                                            "ai_score": curr_rep["ai_probability"],
                                        }
                                    )

                # Final burstiness polish if still above Green (<20%) or flat rhythm
                if curr_rep["ai_probability"] >= 19.5 and norm_strength in (
                    "balanced",
                    "strong",
                ):
                    sculpt_paras = [
                        (
                            " ".join(
                                cls._rebalance_burstiness(split_sentences(pr), "strong")
                            )
                            if (
                                pr.strip()
                                and not re.fullmatch(r"\n\s*\n", pr)
                                and not re.match(r"^\s*(?:#{1,6}\s+|```)", pr)
                            )
                            else pr
                        )
                        for pr in re.split(r"(\n\s*\n)", candidate_text)
                    ]
                    sculpted = "".join(sculpt_paras).strip()
                    sc_sem = SemanticGuard.verify_preservation(
                        scrubbed, sculpted, clean_terms, allow_heavy_paraphrase=True
                    )
                    if sc_sem.passed:
                        sc_rep = AIDetector.analyze(sculpted, allow_ollama_probe=False)
                        if sc_rep["ai_probability"] < curr_stylo_rep["ai_probability"]:
                            candidate_text = sculpted
                            curr_stylo_rep = sc_rep
                            pass_history.append(
                                {
                                    "stage": "Burstiness Polish",
                                    "ai_score": sc_rep["ai_probability"],
                                }
                            )

                orig_sents = split_sentences(scrubbed)
                new_sents = split_sentences(candidate_text)
                all_changes = [
                    {"original": o, "rewritten": n}
                    for o, n in zip(orig_sents, new_sents, strict=False)
                    if o.strip() != n.strip()
                ] or [{"original": scrubbed[:140], "rewritten": candidate_text[:140]}]

                if chunk_successes < chunk_attempts:
                    llm_fallback_reason = (
                        f"{chunk_attempts - chunk_successes} of {chunk_attempts} paragraph(s) "
                        "used deterministic fallback to protect exact factual anchors."
                    )
            else:
                llm_fallback_reason = (
                    "Active AI model did not pass SemanticGuard or was offline; "
                    "used deterministic zero-hallucination engine."
                )

        semantic_check = SemanticGuard.verify_preservation(
            scrubbed,
            candidate_text,
            clean_terms,
            allow_heavy_paraphrase=(used_engine != "deterministic"),
        )
        if not semantic_check.passed:
            # Fall back cleanly to deterministic output if hybrid drifted globally
            det_text = "".join(det_parts).strip()
            det_sem = SemanticGuard.verify_preservation(scrubbed, det_text, clean_terms)
            if det_sem.passed:
                candidate_text = det_text
                semantic_check = det_sem
                used_engine = "deterministic"
                llm_fallback_reason = (
                    llm_fallback_reason or ""
                ) + " Used deterministic rewrite to preserve anchors."
            else:
                candidate_text = scrubbed
                semantic_check = SemanticGuard.verify_preservation(
                    scrubbed, candidate_text, clean_terms
                )
                llm_fallback_reason = (
                    llm_fallback_reason or ""
                ) + " Reverted to clean source to protect anchors."

        candidate_text, gram_fixes_applied = GrammarChecker.apply_safe_fixes(
            candidate_text, tone=norm_tone
        )
        grammar_report = GrammarChecker.analyze(candidate_text, tone=norm_tone)
        paraphrase_originality = PlagiarismChecker.check_originality(
            candidate_text, reference_text=scrubbed, web_results=None
        )
        after_report = AIDetector.analyze(
            candidate_text, allow_ollama_probe=allow_ollama_probe
        )
        if pass_history[-1]["stage"] == "Original":
            pass_history.append(
                {
                    "stage": "Deterministic Pass",
                    "ai_score": after_report["ai_probability"],
                }
            )
        else:
            pass_history[-1]["ai_score"] = after_report["ai_probability"]

        ai_reduction = round(
            before_report["ai_probability"] - after_report["ai_probability"], 1
        )

        return {
            "success": True,
            "engine_used": used_engine,
            "fallback_note": llm_fallback_reason,
            "tone": norm_tone,
            "strength": norm_strength,
            "original_text": raw_text,
            "humanized_text": candidate_text,
            "watermark_stats": wm_stats,
            "semantic_check": asdict(semantic_check),
            "before": before_report,
            "after": after_report,
            "ai_score_reduction": ai_reduction,
            "grammar_summary": {
                "grammar_score": grammar_report["grammar_score"],
                "issue_count": grammar_report["issue_count"],
                "auto_fixed": gram_fixes_applied,
            },
            "paraphrase_originality": {
                "originality_score": paraphrase_originality["originality_score"],
                "source_overlap_pct": paraphrase_originality["similarity_percent"],
                "longest_shared_words": paraphrase_originality["longest_shared_words"],
            },
            "pass_history": pass_history,
            "changes": all_changes[:30],
        }


# ---------------------------------------------------------------------------
# 9. Grammar Checker & Safe Auto-Fixer
# ---------------------------------------------------------------------------


class GrammarChecker:
    """Rule-based + optional LLM-assisted English grammar, concord & mechanics checker."""

    _PLURAL_QUANTIFIERS = "two|three|four|five|six|seven|eight|nine|ten|several|many|multiple|dozens|hundreds|millions|numerous|few"
    _AN_TO_A_EXC = ("hour", "honest", "honor", "honour", "heir")
    _A_TO_AN_EXC = (
        "use",
        "user",
        "used",
        "useful",
        "useless",
        "usual",
        "usually",
        "uni",
        "euro",
        "one",
        "once",
    )

    @classmethod
    def apply_safe_fixes(cls, text: str, tone: str = "standard") -> tuple[str, int]:
        """Apply conservative, meaning-safe grammar and mechanics fixes."""
        if not text or not text.strip():
            return text, 0
        fixes = 0
        out = text

        # 1. Fix repeated adjacent words ("the the", "and and")
        dup_rx = re.compile(r"\b([A-Za-z]{2,})\s+\1\b", re.IGNORECASE)
        out, n_dup = dup_rx.subn(r"\1", out)
        fixes += n_dup

        # 2. Fix "the both <noun>" artifact
        out, n_tb = re.subn(r"\bthe\s+both\b", "both", out, flags=re.IGNORECASE)
        fixes += n_tb

        # 3. Fix existential plural concord ("there's three species" -> "there are three species")
        concord_rx = re.compile(
            rf"\b(there|here)(?:'s|\s+is)\s+({cls._PLURAL_QUANTIFIERS})\b",
            re.IGNORECASE,
        )
        out, n_conc = concord_rx.subn(
            lambda m: f"{m.group(1)} are {m.group(2)}",
            out,
        )
        fixes += n_conc

        # 4. Fix obvious pronoun + verb concord ("they is", "we was", "he/she/it don't")
        for pat, rep in (
            (r"\b(they|we|you)\s+is\b", r"\1 are"),
            (r"\b(they|we|you)\s+was\b", r"\1 were"),
            (r"\b(they|we|you)\s+has\b", r"\1 have"),
            (r"\b(he|she|it)\s+are\b", r"\1 is"),
            (r"\b(he|she|it)\s+were\b", r"\1 was"),
            (r"\b(he|she|it)\s+have\b", r"\1 has"),
        ):
            out, n_pv = re.subn(pat, rep, out, flags=re.IGNORECASE)
            fixes += n_pv

        # 5. Fix indefinite articles a/an
        def _fix_art(m: re.Match[str]) -> str:
            nonlocal fixes
            art, nxt = m.group(1), m.group(2)
            low = nxt.lower()
            is_vowel = low[0] in "aeiou" and not any(
                low.startswith(p) for p in cls._A_TO_AN_EXC
            )
            if any(low.startswith(p) for p in cls._AN_TO_A_EXC):
                is_vowel = True
            target = "an" if is_vowel else "a"
            if art[0].isupper():
                target = target.capitalize()
            if target != art:
                fixes += 1
            return f"{target} {nxt}"

        out = re.sub(r"\b(an?)\s+([A-Za-z][A-Za-z-]*)\b", _fix_art, out)

        # 6. Punctuation spacing & sentence start capitalization
        out, n_sp = re.subn(r"[ \t]+([,.;:!?])", r"\1", out)
        fixes += n_sp
        out = re.sub(r"([.!?])([A-Za-z])", r"\1 \2", out)

        def _cap_sent(m: re.Match[str]) -> str:
            nonlocal fixes
            fixes += 1
            return f"{m.group(1)}{m.group(2).upper()}"

        out = re.sub(r"(^|[.!?]\s+)([a-z])", _cap_sent, out)

        if tone in ("academic", "technical"):
            for full_form, short_form in CONTRACTIONS_MAP.items():
                rx_short = re.compile(rf"\b{re.escape(short_form)}\b", re.IGNORECASE)
                if rx_short.search(out):
                    out, n_c = rx_short.subn(
                        lambda m, ff=full_form: _match_case(m.group(0), ff), out
                    )
                    fixes += n_c

        out = re.sub(r"[ \t]{2,}", " ", out).strip()
        return out, fixes

    @classmethod
    def analyze(
        cls,
        text: str,
        tone: str = "standard",
        llm_callback: Callable[..., tuple[bool, str]] | None = None,
    ) -> dict[str, Any]:
        """Inspect text for grammar, agreement, mechanics, and register issues."""
        raw = (text or "").strip()
        if not raw:
            return {
                "success": False,
                "error": "Input text is empty.",
                "grammar_score": 0.0,
                "issue_count": 0,
                "verdict": "No Text",
                "risk_level": "mixed",
                "issues": [],
                "corrected_text": "",
                "auto_fix_count": 0,
            }

        issues: list[dict[str, str]] = []

        # Rule 1: Subject-verb concord checks
        for rx, msg in (
            (
                re.compile(
                    rf"\b(?:there|here)(?:'s|\s+is)\s+(?:{cls._PLURAL_QUANTIFIERS})\b",
                    re.IGNORECASE,
                ),
                "Plural noun phrase paired with singular 'there's / there is' — use 'there are'.",
            ),
            (
                re.compile(r"\b(?:they|we|you)\s+(?:is|was|has)\b", re.IGNORECASE),
                "Plural pronoun paired with singular verb ('is/was/has').",
            ),
            (
                re.compile(r"\b(?:he|she|it)\s+(?:are|were|have)\b", re.IGNORECASE),
                "Singular third-person pronoun paired with plural verb.",
            ),
        ):
            for m in rx.finditer(raw):
                issues.append(
                    {
                        "rule": "Subject-Verb Agreement",
                        "severity": "error",
                        "original": m.group(0),
                        "suggestion": re.sub(
                            r"(?:'s|\bis)\b",
                            " are",
                            m.group(0),
                            count=1,
                            flags=re.IGNORECASE,
                        ),
                        "message": msg,
                    }
                )

        # Rule 2: Indefinite article a/an mismatch
        for m in re.finditer(r"\b(an?)\s+([A-Za-z][A-Za-z-]*)\b", raw):
            art, nxt = m.group(1), m.group(2)
            low = nxt.lower()
            is_vowel = low[0] in "aeiou" and not any(
                low.startswith(p) for p in cls._A_TO_AN_EXC
            )
            if any(low.startswith(p) for p in cls._AN_TO_A_EXC):
                is_vowel = True
            expected = (
                ("An" if art[0].isupper() else "an")
                if is_vowel
                else ("A" if art[0].isupper() else "a")
            )
            if art.lower() != expected.lower():
                issues.append(
                    {
                        "rule": "Article Usage (a / an)",
                        "severity": "error",
                        "original": m.group(0),
                        "suggestion": f"{expected} {nxt}",
                        "message": f"Use '{expected}' before '{nxt}'.",
                    }
                )

        # Rule 3: Repeated consecutive words
        for m in re.finditer(r"\b([A-Za-z]{2,})\s+\1\b", raw, re.IGNORECASE):
            issues.append(
                {
                    "rule": "Repeated Word",
                    "severity": "warning",
                    "original": m.group(0),
                    "suggestion": m.group(1),
                    "message": f"Duplicate consecutive word '{m.group(1)}'.",
                }
            )

        # Rule 4: Lowercase sentence start
        for m in re.finditer(r"(?:^|[.!?]\s+)([a-z][A-Za-z]{1,20})", raw):
            issues.append(
                {
                    "rule": "Capitalization",
                    "severity": "warning",
                    "original": m.group(0).strip(),
                    "suggestion": m.group(1).capitalize(),
                    "message": "Sentence should start with a capital letter.",
                }
            )

        # Rule 5: Spacing before punctuation or missing space after punctuation
        for m in re.finditer(r"\S+[ \t]+[,.;:!?]", raw):
            issues.append(
                {
                    "rule": "Punctuation Spacing",
                    "severity": "style",
                    "original": m.group(0),
                    "suggestion": re.sub(r"[ \t]+([,.;:!?])", r"\1", m.group(0)),
                    "message": "Remove extra space before punctuation mark.",
                }
            )

        # Rule 6: Register / slang / contraction warnings
        for m in _VULGAR_SLANG_RE.finditer(raw):
            issues.append(
                {
                    "rule": "Register / Slang",
                    "severity": "error",
                    "original": m.group(0),
                    "suggestion": "(replace with neutral wording)",
                    "message": "Avoid informal slang or profanity in standard/academic prose.",
                }
            )
        if tone in ("academic", "technical"):
            for full_form, short_form in list(CONTRACTIONS_MAP.items())[:14]:
                for m in re.finditer(
                    rf"\b{re.escape(short_form)}\b", raw, re.IGNORECASE
                ):
                    issues.append(
                        {
                            "rule": "Academic Register",
                            "severity": "style",
                            "original": m.group(0),
                            "suggestion": _match_case(m.group(0), full_form),
                            "message": f"Expand contraction '{m.group(0)}' to '{full_form}' in {tone} writing.",
                        }
                    )

        # Deduplicate issues preserving order
        dedup: list[dict[str, str]] = []
        seen_keys = set()
        for it in issues:
            k = (it["rule"], it["original"].lower())
            if k not in seen_keys:
                seen_keys.add(k)
                dedup.append(it)

        corrected, fix_count = cls.apply_safe_fixes(raw, tone=tone)

        # Optional LLM review for subtle comma splices or missing prepositions (only short texts/first 2500 chars)
        if llm_callback is not None and len(raw) <= 6000 and len(dedup) < 8:
            sys_p = (
                "You are an English copy-editor. Check the user text ONLY for genuine grammar, tense, comma-splice, "
                "or subject-verb mistakes. Return a JSON array of up to 4 objects with keys: "
                "rule, original, suggestion, message. If there are no real errors, return []. Output JSON ONLY."
            )
            try:
                ok_g, rep_g = TextHumanizer._invoke_llm(
                    llm_callback, sys_p, raw[:2500], 0.1
                )
                if ok_g and "[" in str(rep_g):
                    m_json = re.search(r"\[[\s\S]*\]", str(rep_g))
                    if m_json:
                        arr = json.loads(m_json.group(0))
                        if isinstance(arr, list):
                            for item in arr[:4]:
                                if (
                                    isinstance(item, dict)
                                    and item.get("original")
                                    and item.get("suggestion")
                                ):
                                    orig_sn = str(item["original"]).strip()
                                    if (
                                        orig_sn in raw
                                        and orig_sn != str(item["suggestion"]).strip()
                                    ):
                                        k = ("LLM Grammar", orig_sn.lower())
                                        if k not in seen_keys:
                                            seen_keys.add(k)
                                            dedup.append(
                                                {
                                                    "rule": str(
                                                        item.get("rule")
                                                        or "Grammar / Syntax"
                                                    ),
                                                    "severity": "warning",
                                                    "original": orig_sn,
                                                    "suggestion": str(
                                                        item["suggestion"]
                                                    ).strip(),
                                                    "message": str(
                                                        item.get("message")
                                                        or "Suggested grammar improvement."
                                                    ),
                                                }
                                            )
            except Exception:
                pass

        err_weight = sum(
            8.0
            if it["severity"] == "error"
            else (4.5 if it["severity"] == "warning" else 2.0)
            for it in dedup
        )
        word_cnt = max(len(tokenize_words(raw)), 1)
        norm_penalty = err_weight * min(1.3, 120.0 / max(word_cnt, 40))
        grammar_score = round(max(12.0, min(100.0, 100.0 - norm_penalty)), 1)

        if grammar_score >= 88.0:
            verdict, risk = "Clean Grammar", "human"
        elif grammar_score >= 68.0:
            verdict, risk = "Minor Issues Found", "mixed"
        else:
            verdict, risk = "Needs Grammar Fixes", "ai"

        return {
            "success": True,
            "grammar_score": grammar_score,
            "issue_count": len(dedup),
            "verdict": verdict,
            "risk_level": risk,
            "issues": dedup[:25],
            "corrected_text": corrected,
            "auto_fix_count": fix_count,
        }


# ---------------------------------------------------------------------------
# 10. Plagiarism & Originality Checker (N-Gram Shingling + Web Match)
# ---------------------------------------------------------------------------


class PlagiarismChecker:
    """Checks verbatim & near-paraphrase overlap against source text and live web snippets."""

    @staticmethod
    def _word_shingles(text: str, n: int = 5) -> set:
        toks = [w.lower() for w in tokenize_words(text)]
        if len(toks) < n:
            return {" ".join(toks)} if toks else set()
        return {" ".join(toks[i : i + n]) for i in range(len(toks) - n + 1)}

    @staticmethod
    def _longest_common_word_run(text_a: str, text_b: str) -> int:
        wa = [w.lower() for w in tokenize_words(text_a)]
        wb = [w.lower() for w in tokenize_words(text_b)]
        if not wa or not wb:
            return 0
        wb_index: dict[str, list[int]] = {}
        for j, w in enumerate(wb):
            wb_index.setdefault(w, []).append(j)
        best = 0
        prev_row: dict[int, int] = {}
        for w in wa:
            curr_row: dict[int, int] = {}
            for j in wb_index.get(w, ()):
                val = prev_row.get(j - 1, 0) + 1
                curr_row[j] = val
                if val > best:
                    best = val
            prev_row = curr_row
        return best

    @classmethod
    def extract_search_queries(cls, text: str, max_queries: int = 3) -> list[str]:
        """Select representative distinctive sentences/phrases for web originality checks."""
        sents = split_sentences(text)
        candidates: list[tuple[int, str]] = []
        for s in sents:
            words = tokenize_words(s)
            if len(words) >= 8:
                # Middle distinctive 9-word window avoids leading transitions
                start = min(2, max(0, len(words) - 9))
                phrase = " ".join(words[start : start + 9])
                candidates.append((len(words), phrase))
        if not candidates:
            words = tokenize_words(text)
            if len(words) >= 5:
                return [" ".join(words[:9])]
            return []
        # Evenly spread across document
        if len(candidates) <= max_queries:
            return [c[1] for c in candidates]
        step = len(candidates) / max_queries
        return [candidates[int(i * step)][1] for i in range(max_queries)]

    @classmethod
    def check_originality(
        cls,
        text: str,
        reference_text: str = "",
        web_results: list[dict[str, Any]] | None = None,
        web_checked: bool = False,
        status_note: str | None = None,
    ) -> dict[str, Any]:
        """Score originality using 4/5-gram shingling, longest matching phrase, and optional web snippets."""
        raw = (text or "").strip()
        if not raw:
            return {
                "success": False,
                "error": "Input text is empty.",
                "originality_score": 0.0,
                "similarity_percent": 0.0,
                "risk_level": "mixed",
                "verdict": "No Text",
                "web_checked": False,
                "matched_sources": [],
                "flagged_passages": [],
                "longest_shared_words": 0,
                "status_note": status_note or "",
            }

        sh5_main = cls._word_shingles(raw, n=5)
        sh4_main = cls._word_shingles(raw, n=4)
        sents = split_sentences(raw)

        sim_scores: list[float] = []
        longest_run = 0
        matched_sources: list[dict[str, Any]] = []
        flagged_passages: list[dict[str, Any]] = []

        # 1. Reference / Source text comparison (Paraphrase uniqueness)
        ref_clean = (reference_text or "").strip()
        if ref_clean and ref_clean != raw:
            sh5_ref = cls._word_shingles(ref_clean, n=5)
            sh4_ref = cls._word_shingles(ref_clean, n=4)
            ov5 = len(sh5_main & sh5_ref) / max(len(sh5_main), 1)
            ov4 = len(sh4_main & sh4_ref) / max(len(sh4_main), 1)
            ref_sim = round(min(100.0, (0.65 * ov5 + 0.35 * ov4) * 100.0), 1)
            longest_run = max(longest_run, cls._longest_common_word_run(raw, ref_clean))
            sim_scores.append(ref_sim)
            if ref_sim >= 5.0:
                shared_phrases = sorted(list(sh5_main & sh5_ref))[:4]
                matched_sources.append(
                    {
                        "title": "Source Input Overlap (Paraphrase Distance)",
                        "url": "",
                        "similarity_pct": ref_sim,
                        "snippet": "Verbatim overlap between original source and rewritten output.",
                        "matched_phrases": shared_phrases,
                    }
                )

        # 2. Live Web snippet matching (if web_results supplied by bridge)
        if web_results:
            by_url: dict[str, dict[str, Any]] = {}
            all_web_sh4 = set()
            all_web_sh5 = set()
            for item in web_results:
                snip = str(item.get("snippet") or item.get("body") or "").strip()
                title = str(item.get("title") or "Web Match").strip()
                url = str(item.get("url") or "").strip()
                if not snip:
                    continue
                sh5_w = cls._word_shingles(snip, n=5)
                sh4_w = cls._word_shingles(snip, n=4)
                all_web_sh5 |= sh5_w
                all_web_sh4 |= sh4_w
                hit5 = sh5_main & sh5_w
                hit4 = sh4_main & sh4_w
                run_w = cls._longest_common_word_run(raw, snip)
                longest_run = max(longest_run, run_w)
                if hit4 or run_w >= 5:
                    pct = round(
                        min(
                            100.0,
                            max((len(hit4) / max(len(sh4_w), 1)) * 100.0, run_w * 4.5),
                        ),
                        1,
                    )
                    key = url or title
                    prev = by_url.get(key)
                    if not prev or pct > prev["similarity_pct"]:
                        by_url[key] = {
                            "title": title,
                            "url": url,
                            "similarity_pct": pct,
                            "snippet": snip[:220],
                            "matched_phrases": sorted(list(hit5 or hit4))[:4],
                        }
            if all_web_sh4:
                cov5 = len(sh5_main & all_web_sh5) / max(len(sh5_main), 1)
                cov4 = len(sh4_main & all_web_sh4) / max(len(sh4_main), 1)
                web_sim = round(min(100.0, (0.60 * cov5 + 0.40 * cov4) * 140.0), 1)
                sim_scores.append(web_sim)
            matched_sources.extend(
                sorted(
                    by_url.values(), key=lambda x: x["similarity_pct"], reverse=True
                )[:6]
            )

            for idx, s in enumerate(sents):
                s_sh4 = cls._word_shingles(s, n=4)
                if s_sh4 and (s_sh4 & all_web_sh4):
                    ov = round(len(s_sh4 & all_web_sh4) / max(len(s_sh4), 1) * 100.0, 1)
                    flagged_passages.append(
                        {
                            "index": idx,
                            "text": s,
                            "overlap_pct": ov,
                            "reason": "Matched phrase against live web results",
                        }
                    )

        # 3. Internal boilerplate / repeated phrase self-check (always runs locally)
        if not ref_clean and not web_results:
            toks = [w.lower() for w in tokenize_words(raw)]
            sh5_list = [" ".join(toks[i : i + 5]) for i in range(max(0, len(toks) - 4))]
            dup_cnt = len(sh5_list) - len(set(sh5_list))
            internal_dup = round(
                min(100.0, (dup_cnt / max(len(sh5_list), 1)) * 100.0), 1
            )
            sim_scores.append(internal_dup)

        similarity_pct = round(max(sim_scores) if sim_scores else 0.0, 1)
        originality_score = round(max(0.0, min(100.0, 100.0 - similarity_pct)), 1)

        if similarity_pct >= 35.0:
            verdict, risk = "High Overlap / Plagiarism Risk", "ai"
        elif similarity_pct >= 15.0:
            verdict, risk = "Moderate Similarity", "mixed"
        else:
            verdict, risk = "High Originality", "human"

        return {
            "success": True,
            "originality_score": originality_score,
            "similarity_percent": similarity_pct,
            "risk_level": risk,
            "verdict": verdict,
            "web_checked": bool(web_checked),
            "matched_sources": matched_sources[:8],
            "flagged_passages": flagged_passages[:12],
            "longest_shared_words": longest_run,
            "status_note": status_note
            or (
                "Checked live web sources + n-gram shingling."
                if web_checked
                else "Checked n-gram shingling locally (enable Internet for live web match)."
            ),
        }

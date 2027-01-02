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

import hashlib
import importlib
import json
import lzma
import re
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from typing import Any

_np: Any
try:
    _np = importlib.import_module("numpy")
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
            from research.service_manager import fetch_ollama_tags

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


def _make_case_replacer(target: str) -> Callable[[re.Match[str]], str]:
    return lambda m: _match_case(m.group(0), target)


def invoke_llm_callback(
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

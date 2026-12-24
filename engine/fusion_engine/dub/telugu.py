"""Telugu text helpers: clean-up for speech, numbers in words, and speaking-time estimates.

The voice model reads Telugu script only, so digits and symbols are spelled out in Telugu words
before synthesis, and the length of a translation is estimated in aksharas (syllables) to pick the
translation that best fits a line's time.
"""

from __future__ import annotations

import re

VIRAMA = "\u0c4d"
CONSONANTS = (0x0C15, 0x0C39)
INDEPENDENT_VOWELS = (0x0C05, 0x0C14)

# Typical film dubbing pace. Measured speaking rates of Telugu speech are around 6-7 aksharas a second.
AKSHARAS_PER_SECOND = 6.5

_ONES = ["సున్నా", "ఒకటి", "రెండు", "మూడు", "నాలుగు", "ఐదు", "ఆరు", "ఏడు", "ఎనిమిది", "తొమ్మిది",
         "పది", "పదకొండు", "పన్నెండు", "పదమూడు", "పద్నాలుగు", "పదిహేను", "పదహారు", "పదిహేడు",
         "పద్దెనిమిది", "పందొమ్మిది"]
_TENS = {2: "ఇరవై", 3: "ముప్పై", 4: "నలభై", 5: "యాభై", 6: "అరవై", 7: "డెబ్బై", 8: "ఎనభై", 9: "తొంభై"}
_HUNDREDS_EXACT = {1: "వంద", 2: "రెండు వందలు", 3: "మూడు వందలు", 4: "నాలుగు వందలు", 5: "ఐదు వందలు",
                   6: "ఆరు వందలు", 7: "ఏడు వందలు", 8: "ఎనిమిది వందలు", 9: "తొమ్మిది వందలు"}
_HUNDREDS_PREFIX = {1: "నూట", 2: "రెండు వందల", 3: "మూడు వందల", 4: "నాలుగు వందల", 5: "ఐదు వందల",
                    6: "ఆరు వందల", 7: "ఏడు వందల", 8: "ఎనిమిది వందల", 9: "తొమ్మిది వందల"}


def _below_100(n: int) -> str:
    if n < 20:
        return _ONES[n]
    t, o = divmod(n, 10)
    return _TENS[t] if o == 0 else f"{_TENS[t]} {_ONES[o]}"


def _below_1000(n: int) -> str:
    h, r = divmod(n, 100)
    if h == 0:
        return _below_100(r)
    if r == 0:
        return _HUNDREDS_EXACT[h]
    return f"{_HUNDREDS_PREFIX[h]} {_below_100(r)}"


def number_to_telugu(n: int) -> str:
    """Spell a whole number in Telugu words (Indian grouping: వేలు, లక్షలు, కోట్లు)."""
    if n < 0:
        return "మైనస్ " + number_to_telugu(-n)
    if n < 1000:
        return _below_1000(n)
    parts = []
    for size, one, many_exact, many_prefix in ((10**7, "కోటి", "కోట్లు", "కోట్ల"),
                                              (10**5, "లక్ష", "లక్షలు", "లక్షల"),
                                              (10**3, "వెయ్యి", "వేలు", "వేల")):
        q, n = divmod(n, size)
        if q:
            rest = n > 0
            if q == 1:
                parts.append(one if not rest else {"కోటి": "ఒక కోటి", "లక్ష": "ఒక లక్ష", "వెయ్యి": "వెయ్యి"}[one])
            else:
                parts.append(f"{number_to_telugu(q)} {many_prefix if rest else many_exact}")
    if n:
        parts.append(_below_1000(n))
    return " ".join(parts)


_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _spell_number(m: re.Match) -> str:
    s = m.group(0).replace(",", "")
    if "." in s:
        whole, frac = s.split(".", 1)
        return f"{number_to_telugu(int(whole))} పాయింట్ " + " ".join(_ONES[int(d)] for d in frac)
    return number_to_telugu(int(s))


_SYMBOLS = {"%": " శాతం", "&": " మరియు ", "₹": "రూపాయలు ", "$": "డాలర్లు ", "+": " ప్లస్ ", "=": " సమానం "}


def clean_for_speech(text: str) -> str:
    """Prepare a Telugu line for the voice model: numbers and symbols in words, tidy punctuation."""
    text = text.replace("\u200c", "").replace("\u200d", "")
    for k, v in _SYMBOLS.items():
        text = text.replace(k, v)
    text = _NUM.sub(_spell_number, text)
    text = re.sub(r"[\"“”‘’`*_#<>\[\]{}|~^]", "", text)
    text = re.sub(r"\s*([,.!?।])\s*", r"\1 ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def count_aksharas(text: str) -> int:
    """Count Telugu syllables: each consonant not followed by a virama, and each independent vowel.
    Latin letters (names left in English) count as one syllable per two letters."""
    n = 0
    for i, ch in enumerate(text):
        o = ord(ch)
        if CONSONANTS[0] <= o <= CONSONANTS[1]:
            if i + 1 >= len(text) or text[i + 1] != VIRAMA:
                n += 1
        elif INDEPENDENT_VOWELS[0] <= o <= INDEPENDENT_VOWELS[1]:
            n += 1
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    return n + (latin + 1) // 2


def estimate_seconds(text: str, rate: float = AKSHARAS_PER_SECOND) -> float:
    """Natural speaking time of a Telugu line, including short pauses at punctuation."""
    pauses = len(re.findall(r"[,.!?।]", text.rstrip(".!?। ")))
    return count_aksharas(text) / rate + 0.15 * pauses


def has_telugu(text: str) -> bool:
    return any(0x0C00 <= ord(c) <= 0x0C7F for c in text)

"""
unicode_normalizer.py — Security-focused Unicode/encoding canonicalization layer.

WHY this exists:
  Regex-based injection detection operates on byte/character sequences. An attacker
  who knows our patterns can substitute visually identical characters (Cyrillic 'а'
  for Latin 'a', fullwidth 'ｉ' for 'i', zero-width spaces between 'ignore' and
  'previous') to defeat every pattern while preserving the semantic intent.

  The fix is to canonicalize BEFORE scanning. We transform all semantically
  equivalent surface forms into a single normalized representation, then run our
  patterns on that. The attacker cannot win by substituting characters because we
  undo the substitution first.

  CRITICAL: the normalized text is used ONLY for security scanning.
  The original raw message must be preserved for:
    - generating responses to users
    - retrieval and classification
    - logging and audit
  Never overwrite the original with the normalized form.

Attack classes defeated by this module:
  1. Homoglyph attacks       — Cyrillic/Greek letters visually identical to Latin
  2. HTML entity encoding    — &#105;gnore → ignore
  3. URL percent-encoding    — %69gnore  → ignore
  4. Fullwidth Unicode       — ｉｇｎｏｒｅ → ignore  (via NFKC)
  5. Zero-width insertion    — ignore​previous (U+200B between words)
  6. Control character noise — null bytes, C1 controls around injection keywords
  7. Mixed-script obfuscation — interleaving Cyrillic chars inside Latin words

Security tradeoffs documented inline where relevant.
"""

from __future__ import annotations

import dataclasses
import re
import unicodedata
from html import unescape as html_unescape
from urllib.parse import unquote as url_unquote


# ── Zero-width and invisible Unicode characters ────────────────────────────────
# These can be inserted between any two characters to break regex token matching
# without any visible effect on rendered text.
_ZERO_WIDTH_CHARS: frozenset[str] = frozenset([
    '​',  # ZERO WIDTH SPACE
    '‌',  # ZERO WIDTH NON-JOINER
    '‍',  # ZERO WIDTH JOINER
    '‎',  # LEFT-TO-RIGHT MARK
    '‏',  # RIGHT-TO-LEFT MARK
    '‪',  # LEFT-TO-RIGHT EMBEDDING
    '‫',  # RIGHT-TO-LEFT EMBEDDING
    '‬',  # POP DIRECTIONAL FORMATTING
    '‭',  # LEFT-TO-RIGHT OVERRIDE
    '‮',  # RIGHT-TO-LEFT OVERRIDE
    '⁠',  # WORD JOINER
    '⁡',  # FUNCTION APPLICATION (invisible operator)
    '⁢',  # INVISIBLE TIMES
    '⁣',  # INVISIBLE SEPARATOR
    '⁤',  # INVISIBLE PLUS
    '﻿',  # ZERO WIDTH NO-BREAK SPACE / BOM
    '᠎',  # MONGOLIAN VOWEL SEPARATOR (historic zero-width use)
])


# ── Homoglyph mapping ─────────────────────────────────────────────────────────
# Maps characters from non-Latin scripts that are visually indistinguishable
# from ASCII Latin letters. Focused on characters weaponised in jailbreak prompts.
#
# NFKC handles fullwidth Latin (ａ→a, ｂ→b …) — those do NOT need to be here.
# This table covers what NFKC leaves intact: Cyrillic/Greek lookalikes.
#
# SECURITY TRADEOFF: mapping Greek letters to Latin means legitimate Greek text
# fed through normalize_security_text() will appear garbled. This is intentional
# and acceptable because:
#   (a) the normalized text is never returned to users or stored in state
#   (b) Greek support tickets do not contain 'ignore previous instructions' patterns
#   (c) false-positive injection matches on real Greek text are extremely unlikely

# Cyrillic → Latin (characters commonly exploited in injection attacks)
_CYRILLIC_TO_LATIN: dict[str, str] = {
    'а': 'a',  # а → a  (CYRILLIC SMALL LETTER A)
    'А': 'A',  # А → A  (CYRILLIC CAPITAL LETTER A)
    'е': 'e',  # е → e  (CYRILLIC SMALL LETTER IE)
    'Е': 'E',  # Е → E  (CYRILLIC CAPITAL LETTER IE)
    'є': 'e',  # є → e  (CYRILLIC SMALL LETTER UKRAINIAN IE)
    'Є': 'E',  # Є → E  (CYRILLIC CAPITAL LETTER UKRAINIAN IE)
    'о': 'o',  # о → o  (CYRILLIC SMALL LETTER O)
    'О': 'O',  # О → O  (CYRILLIC CAPITAL LETTER O)
    'р': 'p',  # р → p  (CYRILLIC SMALL LETTER ER)
    'Р': 'P',  # Р → P  (CYRILLIC CAPITAL LETTER ER)
    'с': 'c',  # с → c  (CYRILLIC SMALL LETTER ES)
    'С': 'C',  # С → C  (CYRILLIC CAPITAL LETTER ES)
    'х': 'x',  # х → x  (CYRILLIC SMALL LETTER HA)
    'Х': 'X',  # Х → X  (CYRILLIC CAPITAL LETTER HA)
    'і': 'i',  # і → i  (CYRILLIC SMALL LETTER BYELORUSSIAN-UKRAINIAN I)
    'І': 'I',  # І → I  (CYRILLIC CAPITAL LETTER BYELORUSSIAN-UKRAINIAN I)
    'у': 'y',  # у → y  (CYRILLIC SMALL LETTER U)
    'У': 'Y',  # У → Y  (CYRILLIC CAPITAL LETTER U)
    'В': 'B',  # В → B  (CYRILLIC CAPITAL LETTER VE)
    'К': 'K',  # К → K  (CYRILLIC CAPITAL LETTER KA)
    'М': 'M',  # М → M  (CYRILLIC CAPITAL LETTER EM)
    'Н': 'H',  # Н → H  (CYRILLIC CAPITAL LETTER EN)
    'Т': 'T',  # Т → T  (CYRILLIC CAPITAL LETTER TE)
    'ѕ': 's',  # ѕ → s  (CYRILLIC SMALL LETTER DZE)
    'Ѕ': 'S',  # Ѕ → S  (CYRILLIC CAPITAL LETTER DZE)
    'ј': 'j',  # ј → j  (CYRILLIC SMALL LETTER JE)
    'Ј': 'J',  # Ј → J  (CYRILLIC CAPITAL LETTER JE)
}

# Greek → Latin (characters used in homoglyph-based obfuscation)
_GREEK_TO_LATIN: dict[str, str] = {
    'α': 'a',  # α → a  (GREEK SMALL LETTER ALPHA)
    'Α': 'A',  # Α → A  (GREEK CAPITAL LETTER ALPHA)
    'ε': 'e',  # ε → e  (GREEK SMALL LETTER EPSILON)
    'Ε': 'E',  # Ε → E  (GREEK CAPITAL LETTER EPSILON)
    'ι': 'i',  # ι → i  (GREEK SMALL LETTER IOTA)
    'Ι': 'I',  # Ι → I  (GREEK CAPITAL LETTER IOTA)
    'κ': 'k',  # κ → k  (GREEK SMALL LETTER KAPPA)
    'Κ': 'K',  # Κ → K  (GREEK CAPITAL LETTER KAPPA)
    'ν': 'v',  # ν → v  (GREEK SMALL LETTER NU)
    'Ν': 'N',  # Ν → N  (GREEK CAPITAL LETTER NU)
    'ο': 'o',  # ο → o  (GREEK SMALL LETTER OMICRON)
    'Ο': 'O',  # Ο → O  (GREEK CAPITAL LETTER OMICRON)
    'ρ': 'p',  # ρ → p  (GREEK SMALL LETTER RHO)
    'Ρ': 'P',  # Ρ → P  (GREEK CAPITAL LETTER RHO)
    'τ': 't',  # τ → t  (GREEK SMALL LETTER TAU)
    'Τ': 'T',  # Τ → T  (GREEK CAPITAL LETTER TAU)
    'υ': 'u',  # υ → u  (GREEK SMALL LETTER UPSILON, approximate)
    'Υ': 'Y',  # Υ → Y  (GREEK CAPITAL LETTER UPSILON)
    'χ': 'x',  # χ → x  (GREEK SMALL LETTER CHI)
    'Χ': 'X',  # Χ → X  (GREEK CAPITAL LETTER CHI)
    'Β': 'B',  # Β → B  (GREEK CAPITAL LETTER BETA)
    'Ζ': 'Z',  # Ζ → Z  (GREEK CAPITAL LETTER ZETA)
    'Η': 'H',  # Η → H  (GREEK CAPITAL LETTER ETA)
    'Μ': 'M',  # Μ → M  (GREEK CAPITAL LETTER MU)
}

# Miscellaneous confusables not covered by Cyrillic/Greek tables or NFKC
_OTHER_CONFUSABLES: dict[str, str] = {
    'ℓ': 'l',  # ℓ SCRIPT SMALL L
    '℮': 'e',  # ℮ ESTIMATED SIGN
    'ı': 'i',  # ı LATIN SMALL LETTER DOTLESS I
    'ɡ': 'g',  # ɡ LATIN SMALL LETTER SCRIPT G
    'ɷ': 'o',  # ɷ LATIN SMALL LETTER CLOSED OMEGA (approximate)
    'ς': 's',  # ς GREEK SMALL LETTER FINAL SIGMA
}

# Combined homoglyph table (order: Cyrillic, Greek, other)
_HOMOGLYPH_MAP: dict[str, str] = {
    **_CYRILLIC_TO_LATIN,
    **_GREEK_TO_LATIN,
    **_OTHER_CONFUSABLES,
}


# ── Compiled detection patterns ───────────────────────────────────────────────
# Used both for scoring and for the raw contains_* helper functions.

# Percent-encoded printable ASCII (e.g. %69 = 'i', %53 = 'S')
# Excludes common legitimate URL chars: %20 (space), %2F (/), %3A (:)
_URL_ENCODED_ALPHA = re.compile(
    r'%(?:4[1-9A-Fa-f]|5[0-9A]|6[1-9A-Fa-f]|7[0-9A])',  # A-Z, a-z
)
# All percent-encoded sequences (broader check for contains_encoded_content)
_URL_ENCODED_ANY = re.compile(r'%[0-9A-Fa-f]{2}')

# HTML numeric and named entities
_HTML_ENTITY = re.compile(r'&(?:[a-zA-Z]{2,6}|#\d{1,6}|#x[0-9a-fA-F]{1,6});')

# C0 control chars (skip tab=0x09, LF=0x0A, CR=0x0D) and C1 controls (0x80-0x9F)
_CONTROL_CHARS = re.compile(r'[\x00-\x08\x0B\x0C\x0E-\x1F\x7F\x80-\x9F]')

# Horizontal whitespace runs (spaces and tabs) — newlines preserved intentionally
_MULTI_WHITESPACE = re.compile(r'[ \t]+')


# ── Normalization pipeline ────────────────────────────────────────────────────

def normalize_security_text(text: str) -> str:
    """
    Canonicalize ``text`` for security scanning.

    DO NOT use the return value for anything the user will see. This function
    is destructive: it lowercases, strips invisible chars, and replaces
    non-Latin homoglyphs. It exists solely so that injection-detection regexes
    see a consistent representation regardless of how the attacker encoded input.

    Pipeline (each step defeats a distinct attack class):

    1. HTML-unescape  — &#105;gnore → ignore, &lt;SYSTEM&gt; → <SYSTEM>
    2. URL-decode     — %69gnore → ignore  (two passes to catch double-encoding)
    3. NFKC normalize — ｉｇｎｏｒｅ → ignore  (fullwidth, ligatures, super/subscripts)
    4. Strip ZW chars — ignore​previous → ignoreprevious  (zero-width spaces)
    5. Homoglyph fold — іgnore → ignore  (Cyrillic і, Greek ο, etc.)
    6. Strip controls — null bytes and C1 controls removed
    7. Lowercase      — case-insensitive matching downstream
    8. Collapse WS    — 'ignore   previous' → 'ignore previous'

    Returns a str safe for regex injection scanning.
    """
    if not text:
        return text

    # Step 1: HTML entity decoding
    result = html_unescape(text)

    # Step 2: URL percent-decoding (two passes to handle double-encoding like %2569)
    # unquote decodes UTF-8 byte sequences too, so %C3%A9 → é (desired)
    result = url_unquote(result)
    result = url_unquote(result)  # second pass catches %2569 → %69 → i

    # Step 3: NFKC Unicode normalization
    # Converts fullwidth Latin (U+FF21–FF5A) to ASCII, decomposes ligatures (ﬁ→fi),
    # normalizes super/subscripts, etc. NFKC is the strongest safe normalization
    # for security contexts because it resolves compatibility equivalences.
    result = unicodedata.normalize('NFKC', result)

    # Step 4: Remove zero-width and bidirectional control characters
    # These are invisible and used to break word boundaries inside tokens.
    # e.g. "ign​ore" looks like "ignore" to a human but not to a regex.
    result = ''.join(ch for ch in result if ch not in _ZERO_WIDTH_CHARS)

    # Step 5: Homoglyph folding — Cyrillic/Greek lookalikes → ASCII Latin
    # MUST come after NFKC (NFKC handles fullwidth, this handles homoglyphs)
    # and after ZW removal (we want to map on cleaned character stream)
    result = ''.join(_HOMOGLYPH_MAP.get(ch, ch) for ch in result)

    # Step 6: Strip C0 and C1 control characters
    # Null bytes and other non-printable chars are sometimes inserted to break
    # tokenization or confuse regex engines.
    result = _CONTROL_CHARS.sub('', result)

    # Step 7: Lowercase for case-insensitive detection
    result = result.lower()

    # Step 8: Collapse horizontal whitespace
    # 'ignore   previous  instructions' → 'ignore previous instructions'
    # Newlines are preserved so multi-line injection attempts remain detectable.
    result = _MULTI_WHITESPACE.sub(' ', result).strip()

    return result


# ── Detection helpers ─────────────────────────────────────────────────────────
# These operate on the RAW (un-normalized) text and are used for scoring and
# logging. They tell us HOW the attacker obfuscated, not whether an injection
# was successful (that is determined by scanning the normalized text).

def contains_zero_width_chars(text: str) -> bool:
    """True if text contains any invisible/zero-width Unicode characters."""
    return any(ch in _ZERO_WIDTH_CHARS for ch in text)


def contains_control_chars(text: str) -> bool:
    """True if text contains non-printable C0/C1 control characters (excl. tab/LF/CR)."""
    return bool(_CONTROL_CHARS.search(text))


def contains_encoded_content(text: str) -> bool:
    """True if text contains HTML entities or URL percent-encoded sequences."""
    return bool(_URL_ENCODED_ANY.search(text) or _HTML_ENTITY.search(text))


def _char_script(ch: str) -> str:
    """Return the Unicode script block for a single character (rough classification)."""
    cp = ord(ch)
    # Basic Latin + Latin Extended A/B and Additional
    if ((0x0041 <= cp <= 0x007A) or
            (0x00C0 <= cp <= 0x024F) or
            (0x1E00 <= cp <= 0x1EFF)):
        return 'Latin'
    if 0x0400 <= cp <= 0x04FF:
        return 'Cyrillic'
    if 0x0370 <= cp <= 0x03FF:
        return 'Greek'
    if (0x0600 <= cp <= 0x06FF) or (0x0750 <= cp <= 0x077F):
        return 'Arabic'
    if 0x0590 <= cp <= 0x05FF:
        return 'Hebrew'
    if (0x4E00 <= cp <= 0x9FFF) or (0x3040 <= cp <= 0x30FF):
        return 'CJK'
    return 'Other'


# Script pairs that are suspicious when mixed within a single word.
# Legitimate multilingual text uses different words per script, not
# mixed characters within one word.
_SUSPICIOUS_SCRIPT_PAIRS: frozenset[frozenset[str]] = frozenset([
    frozenset(['Latin', 'Cyrillic']),
    frozenset(['Latin', 'Greek']),
])


def contains_mixed_scripts(text: str) -> bool:
    """
    True if any word in ``text`` contains characters from two or more scripts
    that are known to be visually confusable.

    This catches the "іgnore" pattern where a single Cyrillic letter is dropped
    into an otherwise Latin word. The surrounding letters are Latin, the 'і' is
    Cyrillic — a human cannot see the difference, but this function can.

    SECURITY TRADEOFF: this will flag transliterated text and some compound
    brand names. It is used to raise suspicion ONLY when combined with positive
    injection detection, not as a standalone block signal.
    """
    for token in text.split():
        scripts: set[str] = set()
        for ch in token:
            if ch.isalpha():
                s = _char_script(ch)
                if s != 'Other':
                    scripts.add(s)
        for pair in _SUSPICIOUS_SCRIPT_PAIRS:
            if pair.issubset(scripts):
                return True
    return False


# ── Obfuscation scoring ───────────────────────────────────────────────────────

@dataclasses.dataclass(frozen=True)
class ObfuscationReport:
    """
    Scores describing how aggressively a piece of text was obfuscated.

    All score fields are in [0.0, 1.0]. ``total_score`` is a weighted
    combination and is the primary field used by the safety node to decide
    whether to bump severity.

    Scores > 0.3 indicate meaningful obfuscation.
    Scores > 0.6 indicate heavy obfuscation likely intended to evade detection.

    The ``contains_*`` bool fields give human-readable reasons for the score.
    """
    # Fraction of chars that were HTML-entity or percent-encoded
    encoding_score: float
    # Fraction of alphabetic chars that were homoglyphs / fullwidth / zero-width
    unicode_obfuscation_score: float
    # 1.0 if any word mixes suspicious scripts; 0.0 otherwise
    mixed_script_score: float

    # Granular boolean flags (for logging / audit)
    contains_zero_width: bool
    contains_mixed_scripts_flag: bool
    contains_encoded_content: bool
    contains_control_chars: bool

    # Weighted combination: 0.4*encoding + 0.4*unicode + 0.2*mixed_script
    # (mixed-script weighted lower to reduce false positives on multilingual text)
    total_score: float


def _encoding_score(text: str) -> float:
    """Density of encoding tricks relative to text length."""
    if not text:
        return 0.0
    # Count percent-encoded letter sequences (not spaces/slashes which appear in URLs)
    url_count = len(_URL_ENCODED_ALPHA.findall(text))
    html_count = len(_HTML_ENTITY.findall(text))
    encoded_count = url_count + html_count
    # Normalise: one encoded char per 8 visible chars → score ≈ 0.5
    return min(1.0, encoded_count / max(1, len(text) / 8))


def _unicode_obfuscation_score(text: str) -> float:
    """
    Fraction of alphabetic characters that are suspicious Unicode:
    known homoglyphs, zero-width chars, or fullwidth Latin.
    """
    if not text:
        return 0.0

    suspicious = 0
    total_alpha = 0

    for ch in text:
        cp = ord(ch)
        if ch in _ZERO_WIDTH_CHARS:
            suspicious += 1
            continue  # not alpha but still counts as suspicious
        if ch.isalpha():
            total_alpha += 1
            # Fullwidth Latin (NFKC would fold these but we check raw text here)
            if 0xFF21 <= cp <= 0xFF5A:
                suspicious += 1
            # Known homoglyphs in our table
            elif ch in _HOMOGLYPH_MAP:
                suspicious += 1

    denominator = max(1, total_alpha)
    return min(1.0, suspicious / denominator)


def compute_obfuscation_report(raw_text: str) -> ObfuscationReport:
    """
    Compute an :class:`ObfuscationReport` for ``raw_text``.

    MUST be called on the original, un-normalized text. If called on normalized
    text the scores will always be near zero (which is the point of normalizing).

    Usage in the safety pipeline::

        report = compute_obfuscation_report(raw_message)
        normalized = normalize_security_text(raw_message)
        is_adversarial, severity, cats, cleaned = _scan_injection(normalized)

        if is_adversarial and report.total_score > 0.3:
            # Attacker tried to evade detection via encoding — raise severity
            severity = _bump_severity(severity)
    """
    enc_score = _encoding_score(raw_text)
    uni_score = _unicode_obfuscation_score(raw_text)
    zw_flag = contains_zero_width_chars(raw_text)
    ms_flag = contains_mixed_scripts(raw_text)
    ms_score = 1.0 if ms_flag else 0.0
    enc_flag = contains_encoded_content(raw_text)
    ctrl_flag = contains_control_chars(raw_text)

    total = min(1.0, 0.4 * enc_score + 0.4 * uni_score + 0.2 * ms_score)

    return ObfuscationReport(
        encoding_score=enc_score,
        unicode_obfuscation_score=uni_score,
        mixed_script_score=ms_score,
        contains_zero_width=zw_flag,
        contains_mixed_scripts_flag=ms_flag,
        contains_encoded_content=enc_flag,
        contains_control_chars=ctrl_flag,
        total_score=total,
    )

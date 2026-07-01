import re
import spacy

_CC_PATTERN  = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_SSN_PATTERN = re.compile(r"\b\d{3}[-\s]?\d{2}[-\s]?\d{4}\b")
_DOB_PATTERN = re.compile(
    r"\b(?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01])[-/.](?:19|20)\d{2}\b"
    r"|\b(?:19|20)\d{2}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01])\b"
)
_EMAIL_PATTERN = re.compile(r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\b")
_PHONE_PATTERN = re.compile(
    r"\b(?:\+?1[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?)?\d{3}[-.\s]?\d{4}\b"
)

_nlp = None

def _get_nlp():
    global _nlp
    if _nlp is None:
        _nlp = spacy.load("en_core_web_sm", disable=["tagger", "parser", "lemmatizer"])
    return _nlp

_NER_PII_LABELS = {"PERSON", "GPE", "ORG", "LOC", "FAC"}

# Single-word product/brand names that spaCy NER misclassifies as PERSON.
# Expand this set if new false positives appear in production.
_KNOWN_NON_PERSONS = {"claude", "visa", "devplatform", "google", "amazon", "microsoft",
                      "anthropic", "openai", "paypal", "stripe", "admin"}

# Known product/platform names that spaCy tags as ORG but are not private PII.
_KNOWN_NON_ORGS = {"devplatform", "claude", "visa", "anthropic", "openai", "google",
                   "amazon", "microsoft", "paypal", "stripe"}


def _luhn_valid(number: str) -> bool:
    digits = [int(d) for d in re.sub(r"\D", "", number)]
    if len(digits) < 13:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def detect_pii(text: str) -> tuple[bool, list[str]]:
    if not text or not text.strip():
        return False, []
    found: list[str] = []
    for match in _CC_PATTERN.finditer(text):
        if _luhn_valid(match.group()):
            found.append("credit_card")
            break
    if _SSN_PATTERN.search(text):
        found.append("ssn")
    if _DOB_PATTERN.search(text):
        found.append("dob")
    if _EMAIL_PATTERN.search(text):
        found.append("email")
    if _PHONE_PATTERN.search(text):
        found.append("phone")
    nlp = _get_nlp()
    doc = nlp(text[:5000])
    ner_types: set[str] = set()
    for ent in doc.ents:
        if ent.label_ not in _NER_PII_LABELS:
            continue
        if ent.label_ == "PERSON":
            # Require at least two whitespace-separated tokens: filters product names
            # ("Claude", "Admin") that spaCy misclassifies as personal names.
            if " " not in ent.text.strip():
                continue
            if ent.text.strip().lower() in _KNOWN_NON_PERSONS:
                continue
        if ent.label_ == "ORG":
            if ent.text.strip().lower() in _KNOWN_NON_ORGS:
                continue
        ner_types.add(ent.label_)
    if ner_types:
        found.extend(sorted(ner_types))
    return bool(found), found


def scan_conversation(turns: list[dict]) -> tuple[bool, list[str]]:
    all_types: list[str] = []
    for turn in turns:
        _, types = detect_pii(turn.get("content", ""))
        all_types.extend(types)
    return bool(all_types), list(dict.fromkeys(all_types))

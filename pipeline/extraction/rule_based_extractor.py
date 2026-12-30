"""Stage 1: find entity mentions in a document. No database code here."""

import re
from bisect import bisect_right

from pipeline.domain.occurrence import Occurrence

MAX_CONTEXT = 500


def _any_of(words: str) -> str:
    return "|".join(re.escape(word) for word in words.split())


# Words that often start a sentence, so they are not part of the name that follows.
LEADING = _any_of("The A An In On At By For From With To Of As And But Or If When While After Before "
                  "Under Since Our His Her Its Their This That These Both Yesterday Today")
NOT_NAMES = _any_of("Annual Report Board Directors Director Chief Executive Financial Operating Officer "
                    "Chair President Vice Manager Head Press Release Company Companies Agreement Contract "
                    "Section Table Page Item Part Schedule Notes Note Risk Factors Summary Overview "
                    "Street Avenue Road Dr Mr Mrs Ms Quarter Year Total Revenue")
MONTH = _any_of("January February March April May June July August September October November December")
STREET = _any_of("Street St Avenue Ave Road Rd Boulevard Blvd Lane Drive Way Plaza")
ORG_SUFFIX = _any_of("Corporation Corp Inc Ltd LLC Group Bank Holdings Partners PLC GmbH")
LONG_PLACES = "|".join(["New York City", "New York", "San Francisco", "United States",
                        "United Kingdom", "Hong Kong"])
PLACES = "|".join([LONG_PLACES, "Jordan", "London", "Paris", "Berlin", "Madrid", "Toronto",
                   "Chicago", "Boston", "Singapore", "Tokyo", "Dubai", "Amman", "Germany",
                   "France", "Spain", "Canada", "Japan"])

# Every repeat has a maximum, so the time grows linearly with the text.
# shortcut: capital letters of Western European names only, use a real NLP library for more.
CAPITAL = r"[A-ZÀ-ÖØ-Þ]"
WORD = rf"{CAPITAL}[^\W\d_]{{0,30}}(?:[-'’]{CAPITAL}[^\W\d_]{{0,30}})?(?!\w)"
NAME = rf"(?!(?:{LEADING}|{NOT_NAMES}|[A-Z]{{2,6}})(?!\w)){WORD}"  # GDPR is not a name

# In priority order: the first rule wins when two matches have the same length.
RULES = [(entity_type, re.compile(rf"(?<!\w)(?:{pattern})(?!\w)")) for entity_type, pattern in [
    ("ADDRESS", rf"\d{{1,6}}(?: {WORD}){{1,3}} (?:{STREET})"),
    ("DATE", rf"(?:{MONTH}) \d{{1,2}}, \d{{4}}|(?:\d{{1,2}} )?(?:{MONTH}) \d{{4}}"
             rf"|\d{{4}}-\d{{2}}-\d{{2}}|Q[1-4] \d{{4}}"),
    ("ORG", rf"(?!(?:{LEADING}) ){WORD}(?:(?: & | ){WORD}){{0,3}} (?:{ORG_SUFFIX})"),
    ("GPE", PLACES),
    # A long place also matches here, so "New York Times" cannot give the person "York Times".
    # GPE wins, because it comes first. "Page" and "Head" are allowed as the last name only.
    # shortcut: "Title Page" is a person too, use a real NLP library to tell them apart.
    ("PERSON", rf"{LONG_PLACES}|{NAME}(?: {CAPITAL}\.)?(?:(?: {NAME}){{1,2}}| (?:Page|Head))"),
    ("OTHER", r"[A-Z]{2,6}"),
]]

SENTENCE_END = re.compile(r"[.!?][\"'”’)\]]{0,3}\s+|\n\s*\n\s*")
TITLES = {"Dr", "Mr", "Mrs", "Ms"}  # a name follows, so the sentence always goes on
# These can end a sentence. A capital letter after them means that a new one starts.
# shortcut: "St. Louis" is split too, use a real NLP library for more.
ABBREVIATIONS = set("St Ave Rd Blvd Inc Ltd Corp Co Jr Sr No".split())


class RuleBasedExtractor:
    """Patterns and short word lists. The same text always gives the same result."""

    def extract(self, text: str) -> list[Occurrence]:
        result = []
        offset = 0  # where this page starts in the whole document
        for page_number, page in enumerate(text.split("\f"), start=1):
            starts = _sentence_starts(page)
            for start, end, entity_type in _find_entities(page):
                sentence = bisect_right(starts, start)
                sentence_end = starts[sentence] if sentence < len(starts) else len(page)
                result.append(Occurrence(
                    text=page[start:end], entity_type=entity_type, page=page_number,
                    sentence=sentence, char_start=offset + start, char_end=offset + end,
                    context=_context(page, starts[sentence - 1], sentence_end, start, end),
                ))
            offset += len(page) + 1  # +1 for the form feed
        return result


def _find_entities(page: str) -> list[tuple[int, int, str]]:
    """The longest match wins, then the order of RULES. Results never overlap."""
    candidates = [(match.start(), match.end(), priority)
                  for priority, (_, pattern) in enumerate(RULES)
                  for match in pattern.finditer(page)]
    candidates.sort(key=lambda c: (c[0] - c[1], c[2], c[0]))
    taken = bytearray(len(page))  # 1 = this character already belongs to an entity
    chosen = []
    for start, end, priority in candidates:
        if 1 not in taken[start:end]:
            taken[start:end] = b"\x01" * (end - start)
            chosen.append((start, end, RULES[priority][0]))
    return sorted(chosen)


def _sentence_starts(page: str) -> list[int]:
    starts = [0]
    for match in SENTENCE_END.finditer(page):
        words_before = page[max(0, match.start() - 10):match.start()].split()
        word = words_before[-1] if words_before else ""
        capital_follows = page[match.end():match.end() + 1].isupper()
        is_abbreviation = (word in TITLES or (len(word) == 1 and word.isupper())
                           or (word in ABBREVIATIONS and not capital_follows))
        new_paragraph = match.group().count("\n") >= 2
        if new_paragraph or not (match.group()[0] == "." and is_abbreviation):
            starts.append(match.end())
    return starts


def _context(page: str, sentence_start: int, sentence_end: int, start: int, end: int) -> str:
    """The sentence. A very long one is cut to a window around the entity."""
    if sentence_end - sentence_start > MAX_CONTEXT:
        before = (MAX_CONTEXT - (end - start)) // 2
        sentence_start = max(sentence_start, min(start - before, sentence_end - MAX_CONTEXT))
        sentence_end = min(sentence_end, sentence_start + MAX_CONTEXT)
    return page[sentence_start:sentence_end].strip()

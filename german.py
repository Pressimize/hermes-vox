"""Text preparation: expression tags and German number rendering.

Hermes rewrites units into English words before synthesis ("64 percent"), and Supertonic misreads
several German number forms. Both are corrected here.
"""

from __future__ import annotations

import re

TAGS = ("laugh", "sigh", "breath")
_TAG = re.compile(r"<\s*/?\s*([A-Za-z_]+)\s*/?\s*>")

# Hermes' English unit words -> German, longer patterns first.
_UNITS = [
    (r"\bdegrees Celsius\b", "Grad Celsius"),
    (r"\bdegrees Fahrenheit\b", "Grad Fahrenheit"),
    (r"(?<=\d) degrees\b", " Grad"),
    (r"\bkilometres per hour\b", "Kilometer pro Stunde"),
    (r"(?<=\d) millimetres\b", " Millimeter"),
    (r"(?<=\d) centimetres\b", " Zentimeter"),
    (r"(?<=\d) metres\b", " Meter"),
    (r"(?<=\d) percent\b", " Prozent"),
    (r"(?<=\d) US dollars\b", " US-Dollar"),
    (r"(?<=\d) dollars\b", " Dollar"),
    (r"(?<=\d) euros\b", " Euro"),
    (r"(?<=\d) pounds\b", " Pfund"),
    (r"(?<=\d) per (?=[A-Za-zÄÖÜäöüß])", " pro "),
    (r"\babout (?=[-+]?\d)", "etwa "),
]
_MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September",
           "Oktober", "November", "Dezember"]
_UNIT_WORDS = {
    "kg": "Kilogramm", "g": "Gramm", "mg": "Milligramm", "km": "Kilometer", "l": "Liter",
    "ml": "Milliliter", "TB": "Terabyte", "GB": "Gigabyte", "MB": "Megabyte", "KB": "Kilobyte",
    "TiB": "Tebibyte", "GiB": "Gibibyte", "MiB": "Mebibyte", "KiB": "Kibibyte",
    "GHz": "Gigahertz", "MHz": "Megahertz", "Mbit/s": "Megabit pro Sekunde",
    "Gbit/s": "Gigabit pro Sekunde", "ms": "Millisekunden", "min": "Minuten", "h": "Stunden",
    "kWh": "Kilowattstunden", "kW": "Kilowatt", "W": "Watt", "V": "Volt",
}


def units_to_german(text: str) -> str:
    for pattern, replacement in _UNITS:
        text = re.sub(pattern, replacement, text)
    return text


def spell_numbers(text: str) -> str:
    """Write out the forms that are misread: amounts, thousands separators, dates with year, years
    from 2000, units, versions, minus and digit runs with a leading zero. Numbers below 100 and
    times stay. Needs ``num2words``."""
    from num2words import num2words

    def cardinal(s):
        return num2words(int(s), lang="de")

    def digits(s):
        return " ".join(num2words(int(c), lang="de") for c in s)

    def number(s):
        return digits(s) if len(s) > 1 and s.startswith("0") else cardinal(s)

    for short in sorted(_UNIT_WORDS, key=len, reverse=True):
        text = re.sub(r"(?<=\d)\s*" + re.escape(short) + r"(?![\w/])", " " + _UNIT_WORDS[short], text)
    # Phone numbers: every group digit by digit.
    text = re.sub(r"(?<![\d.,])0\d{2,5}(?:[ /-]\d{2,})+(?![.,]?\d)",
                  lambda m: " ".join(digits(g) for g in re.split(r"[ /-]", m.group(0))), text)

    def date(m):
        day, month, year = int(m.group(2)), int(m.group(3)), m.group(4)
        if not (1 <= day <= 31 and 1 <= month <= 12):
            return m.group(0)
        article = m.group(1) or ""
        ordinal = num2words(day, lang="de", to="ordinal") + ("" if article.strip().lower() == "der" else "n")
        out = f"{article}{ordinal} {_MONTHS[month - 1]}"
        if year:
            out += " " + num2words(int(year) + (2000 if len(year) == 2 else 0), lang="de", to="year")
        return out

    text = re.sub(r"(\b[Dd]er\s+|)(?<![\d.])(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})?(?![\d.])", date, text)

    def money(m):
        whole, cents = m.group(1).replace(".", ""), m.group(2)
        currency = {"€": "Euro", "EUR": "Euro"}.get(m.group(3), m.group(3))
        out = f"{'ein' if int(whole) == 1 else cardinal(whole)} {currency}"
        if cents and int(cents):
            out += " " + cardinal(cents.ljust(2, "0"))
        return out

    amount = r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?\s*"
    text = re.sub(amount + r"(€|(?:EUR|Euro|US-Dollar|Dollar|Pfund)\b)", money, text)
    # Versions and IP addresses.
    text = re.sub(r"(?<![\d.])\d+(?:\.\d+){2,}(?![\d])",
                  lambda m: " Punkt ".join(number(t) for t in m.group(0).split(".")), text)
    text = re.sub(r"(?<![\d.,])\d{1,3}(?:\.\d{3})+(?![\d.])", lambda m: cardinal(m.group(0).replace(".", "")), text)
    text = re.sub(r"(?<![\d,])(\d+),(\d+)(?![\d,])", lambda m: f"{number(m.group(1))} Komma {digits(m.group(2))}", text)
    text = re.sub(r"(?<![\w\d])[-−](?=\d)", "minus ", text)
    units = set(_UNIT_WORDS.values()) | {"Euro", "Dollar", "Prozent", "Grad"}
    source = text

    def plain(m):
        s = m.group(0)
        if s.startswith("0") and len(s) > 1:
            return digits(s)
        value = int(s)
        if value < 100:
            return s
        following = source[m.end():].lstrip().split(" ", 1)[0].strip(".,;:!?")
        if 1100 <= value <= 1999 and following not in units:
            return num2words(value, lang="de", to="year")
        return cardinal(s)

    return re.sub(r"(?<![\d.,:])\d+(?!\d|[.,:]\d)", plain, source)


def filter_tags(text: str, allowed=TAGS, sentences_per_tag: int = 2) -> str:
    """Keep allowed expression tags only between two sentences, at most one per boundary and one per
    *sentences_per_tag* sentences. Elsewhere the model tends to read the tag aloud."""
    text = re.sub(r"<\s*>", " ", text)
    pieces, tags, last = [], [], 0
    for m in _TAG.finditer(text):
        pieces.append(text[last:m.start()])
        name = m.group(1).lower()
        if name in allowed and name in TAGS and not m.group(0)[1:].lstrip().startswith("/"):
            position = len("".join(pieces).rstrip())
            if not tags or tags[-1][0] != position:
                tags.append((position, name))
        pieces.append(" ")
        last = m.end()
    pieces.append(text[last:])
    clean = "".join(pieces)

    boundaries = [m.end() for m in re.finditer(r"[.!?]+(?=\s+\S)", clean)]
    budget = max(1, (len(boundaries) + 1) // max(1, sentences_per_tag))
    taken: dict[int, str] = {}
    for position, name in tags:
        if len(taken) >= budget:
            break
        free = [b for b in boundaries if b >= position and b not in taken] or \
               [b for b in reversed(boundaries) if b < position and b not in taken]
        if free:
            taken[free[0]] = name
    for boundary in sorted(taken, reverse=True):
        clean = clean[:boundary] + f" <{taken[boundary]}>" + clean[boundary:]
    clean = re.sub(r"[ \t]+([.,!?;:])", r"\1", clean)
    return re.sub(r"[ \t]{2,}", " ", clean).strip()

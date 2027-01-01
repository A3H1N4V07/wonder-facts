"""Small text helpers shared by the checks, the repeat check and topic matching."""
import re
import unicodedata

STOP = set("a an the of in on at to for and or is are was were be been it its that this these those "
           "with by from as has have had can could do does did than then there their they them so "
           "very just about up into over only also more most one".split()) - {"one"}
NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
NUMBER_WORDS |= {"thirty": "30", "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70",
                 "eighty": "80", "ninety": "90", "hundred": "100", "thousand": "1000",
                 "million": "1000000", "billion": "1000000000", "twice": "2", "double": "2",
                 "half": "0.5", "first": "1st", "second": "2nd", "third": "3rd"}
IRREGULAR = {"mice": "mouse", "geese": "goose", "feet": "foot", "teeth": "tooth", "men": "man",
             "women": "woman", "children": "child", "people": "person", "oxen": "ox", "wolves": "wolf",
             "leaves": "leaf", "knives": "knife", "lives": "life", "octopi": "octopus",
             "octopodes": "octopus", "cacti": "cactus", "fungi": "fungus", "calves": "calf",
             "hooves": "hoof", **{w + "s": w for w in "shoe toe canoe foe movie zombie cookie pie tie genie pixie selfie".split()},
              "elves": "elf", "loaves": "loaf", "thieves": "thief", "dice": "die"}
SAME = {"series", "species", "mars", "venus", "paris", "athens", "james", "christmas", "gas", "bus",
        "lens", "news", "physics", "mathematics", "atlas", "texas", "kansas", "cosmos", "chess"}


def singular(w: str) -> str:
    if w in IRREGULAR:
        return IRREGULAR[w]
    if w in SAME or len(w) < 4 or w.endswith(("ss", "us", "is")):
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith(("ches", "shes", "sses", "xes", "zzes", "oes")) or (
            w.endswith("uses") and len(w) > 6 and not w.endswith("ouses")):
        return w[:-2]
    return w[:-1] if w.endswith("s") else w


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def topic_key(s: str) -> str:
    """How a topic name is stored and looked up: 'The  Volcanoes!' -> 'volcano'."""
    s = re.sub(r"['’]s\b", "", fold(s))
    words = re.findall(r"[^\W_]+", s)
    if len(words) > 1 and words[0] in {"the", "a", "an"}:
        words = words[1:]
    if words:
        words[-1] = singular(words[-1])
    return " ".join(words)[:120]


def delete_keys(key: str) -> set[str]:
    """The key plus every version with one letter missing. Two names within one typo
    of each other (wrong, extra, missing or swapped letter) share at least one."""
    if len(key) < 3 or len(key) > 40:
        return {key}
    return {key} | {key[:i] + key[i + 1:] for i in range(len(key))}


def edit_distance(a: str, b: str, limit: int = 3) -> int:
    """Edits between two names; swapping neighbouring letters counts as one."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            d = min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + (ca != cb))
            if prev2 and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                d = min(d, prev2[j - 2] + 1)
            cur.append(d)
        prev2, prev = prev, cur
    return prev[-1]


def words(s: str) -> list[str]:
    return re.findall(r"[a-z]+(?:'[a-z]+)?|\d+(?:\.\d+)?", fold(s).replace(",", "").replace("’", "'"))


def content_words(s: str) -> set[str]:
    return {NUMBER_WORDS.get(w) or singular(w) for w in words(s) if w not in STOP}


def numbers(s: str) -> set[str]:
    out = set()
    for w in words(s):
        if w in {"first", "second", "third", "one"}:   # usually not a quantity
            continue
        n = NUMBER_WORDS.get(w, w)
        if re.fullmatch(r"\d+(\.\d+)?", n):
            out.add(f"{float(n):g}")
    return out


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


ABBR = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|St|Jr|Sr|vs|etc|approx|ca|c|e\.g|i\.e|No|Mt|U\.S|[A-Z])\.$")


def sentences(text: str) -> list[str]:
    out, buf = [], ""
    for part in re.split(r"(?<=[.!?])\s+", text.strip()):
        buf = f"{buf} {part}".strip()
        if ABBR.search(buf):
            continue
        out.append(buf)
        buf = ""
    return out + ([buf] if buf else [])


def reading_grade(s: str) -> float:
    """Flesch-Kincaid grade level: roughly the US school year that can read it."""
    ws = re.findall(r"[a-z]+", fold(s))
    if not ws:
        return 0.0
    syll = sum(max(1, len(re.findall(r"[aeiouy]+", re.sub(r"(?:es|ed|e)$", "", w)))) for w in ws)
    return 0.39 * len(ws) + 11.8 * syll / len(ws) - 15.59

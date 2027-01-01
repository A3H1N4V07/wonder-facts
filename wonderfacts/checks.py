"""Free checks in plain code. They run before any paid check, and never approve
a fact: they only reject the ones that cannot pass."""
import re

from .text import content_words, fold, numbers, reading_grade, sentences

UNSAFE = re.compile(
    r"\b(sex(?:ual(?:ly)?)?|porn\w*|rape[ds]?|raping|nud(?:e|ity)|naked(?! eye)|genital\w*|penis(?:es)?|vagina\w*|"
    r"orgasm\w*|erotic\w*|prostitut\w*|suicid\w*|self[- ]harm\w*|tortur\w*|behead\w*|decapitat\w*|"
    r"dismember\w*|mutilat\w*|gore|gory|cocaine|heroin|cannabis|marijuana|meth(?:amphetamine)?|lsd|"
    r"opium|narcotic\w*|alcohol\w*|beer|wine|vodka|whisk(?:e)?y|drunk|cigarette\w*|tobacco|vap(?:e|ing)|"
    r"corpses?|dead bod(?:y|ies)|human remains|severed|detached (?:foot|hand|head|leg|arm)|(?<!heavenly )(?<!celestial )bodies (?:remain|were found)|"
    r"massacre\w*|genocide\w*|slaughter\w*)\b")
UNSAFE_TOPIC = re.compile(
    r"\b(porn\w*|sex|sexy|hentai|nudes?|naked|suicid\w*|self[- ]harm|rape|cocaine|heroin|meth|lsd|"
    r"how to (?:kill|make a bomb)|torture|gore|onlyfans|xxx|nsfw)\b")
VOLATILE = re.compile(r"\b(currently|as of|recently|nowadays|this year|last year|next year|so far|upcoming|"
                      r"right now|these days|the latest)\b")
# "It takes..." and "There are..." stand on their own, so they are allowed.
DANGLING = re.compile(r"^(it(?! takes\b)|its|they|their|them|he|his|she|her|this|these|those|that|there(?! (?:is|are|was|were|may|might|can)\b)|here|"
                      r"one of them|some of them|in it|another|others?|also|however|but)\b")
MAX_CHARS = 140


def missing_numbers(fact: str, evidence: str) -> set[str]:
    """Numbers the source does not have. Sources often shorten "66 million years" to
    "66 Ma", so a size word is only wrong when the source uses a different one."""
    scale = {"100", "1000", "1e+06", "1e+09"}
    have = numbers(evidence)
    return {n for n in numbers(fact) - have if n not in scale or have & scale}


def topic_allowed(topic: str) -> bool:
    return not UNSAFE_TOPIC.search(fold(topic))


def code_checks(fact: str, evidence: str) -> dict[str, str]:
    """Return {check name: reason} for every check that fails."""
    bad: dict[str, str] = {}
    f = fold(fact.strip())
    if not f:
        return {"clear": "empty"}
    if len(fact) > MAX_CHARS:
        bad["clear"] = f"{len(fact)} characters, limit is {MAX_CHARS}"
    elif len(sentences(fact)) != 1:
        bad["clear"] = "more than one sentence"
    elif not re.search(r"[.!]$", fact.strip()):
        bad["clear"] = "not a complete sentence"
    elif DANGLING.match(f):
        bad["clear"] = "starts with a word that points at something missing"
    if m := UNSAFE.search(f):
        bad["safe"] = f"blocked word: {m.group(0)}"
    if m := VOLATILE.search(f):
        bad["true"] = f"may stop being true ('{m.group(0)}')"
    if not evidence:
        bad["true"] = "no source sentence"
    elif missing := missing_numbers(fact, evidence):
        bad["true"] = f"number not in the source: {', '.join(sorted(missing))}"
    elif not content_words(fact) & content_words(evidence):
        bad["true"] = "source sentence is about something else"
    if (g := reading_grade(fact)) > 14:
        bad["age"] = f"reading level too high (grade {g:.0f})"
    return bad

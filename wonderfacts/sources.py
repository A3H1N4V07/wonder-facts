"""Topic -> one Wikipedia article (a pinned revision) plus Wikidata names.

Evidence comes first: facts are written from these sentences, never from a
model's memory, so each fact can point at the exact sentence behind it.
"""
import asyncio
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field

import httpx

from .config import settings
from .text import edit_distance, sentences, topic_key

WIKI = "https://en.wikipedia.org/w/api.php"
WIKIDATA = "https://www.wikidata.org/w/api.php"
SKIP = re.compile(r"^(references|see also|notes|further reading|external links|bibliography|citations|"
                  r"sources|footnotes|works cited|gallery|etymology|explanatory notes|general references|"
                  r"filmography|discography|controvers\w*|personal life|legal issues|criminal\w*|politic\w*)", re.I)
LIVELY = re.compile(r"\b(only|largest|smallest|longest|shortest|fastest|slowest|tallest|deepest|oldest|first|"
                    r"heaviest|hottest|coldest|brightest|most|more than|up to|unlike|unusual|can|never|"
                    r"record|world|times|weigh\w*|discovered|named after|invented|myth|legend|despite|"
                    r"surpris\w*|without|instead|actually|glow\w*|colou?r\w*|eat\w*|sleep\w*|baby|young)\b", re.I)


class NoSource(Exception):
    """There is no article that is clearly about this topic."""


@dataclass
class Sentence:
    id: int
    text: str
    section: str


@dataclass
class Topic:
    query: str
    title: str
    qid: str
    description: str
    url: str
    revision: int
    retrieved_at: str
    aliases: list[str] = field(default_factory=list)
    popularity: int = 0
    living_person: bool = False
    other_meanings: list[dict] = field(default_factory=list)
    sentences: list[Sentence] = field(default_factory=list)


class Sources:
    def __init__(self, client: httpx.AsyncClient | None = None, use_cache: bool = True):
        self.use_cache = use_cache
        self.http = client or httpx.AsyncClient(timeout=20, follow_redirects=True, headers={
            # Wikimedia asks tools to give a contact (a URL or email). Set WIKI_CONTACT to yours.
            "User-Agent": f"wonder-facts/1.0 ({os.getenv('WIKI_CONTACT') or 'educational fact checker'})"})
        self._turn = asyncio.Lock()

    async def close(self):
        await self.http.aclose()

    async def _get(self, url: str, **params) -> dict:
        params |= {"format": "json", "formatversion": "2"}
        raw = url + json.dumps(params, sort_keys=True)
        path = settings.cache_dir / "wiki" / f"{hashlib.sha256(raw.encode()).hexdigest()}.json"
        if self.use_cache and path.exists():
            return json.loads(path.read_text())
        async with self._turn:      # one request at a time, as Wikimedia asks
            for attempt in range(5):
                r = await self.http.get(url, params=params)
                if r.status_code not in (429, 500, 502, 503) or attempt == 4:
                    break
                wait = r.headers.get("retry-after", "")
                await asyncio.sleep(min(int(wait) if wait.isdigit() else 2 ** attempt, 30) + 0.5)
        r.raise_for_status()
        data = r.json()
        if self.use_cache and "error" not in data:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data))
        return data

    async def resolve(self, query: str, passes: int = 0) -> Topic:
        """Find the article for a name as a person typed it. `passes` > 0 moves on to
        parts of the article that earlier runs did not read."""
        query = re.sub(r"[\[\]{}|<>#\n]", " ", query).strip()[:100]
        if not query:
            raise NoSource("empty topic")
        page = await self._page(query)
        if page is None:
            page = await self._search(query)
        others: list[dict] = []
        if "disambiguation" in page.get("pageprops", {}):
            meanings = await self._meanings(page["title"])
            if not meanings:
                raise NoSource(f"'{query}' has many meanings and none stands out")
            best, others = meanings[0], meanings[1:6]
            page = await self._page(best["title"])
        return await self._build(query, page, others, passes)

    async def _page(self, title: str) -> dict | None:
        d = await self._get(WIKI, action="query", prop="pageprops|info", titles=title, redirects="1",
                            ppprop="disambiguation|wikibase_item")
        pages = d.get("query", {}).get("pages", [])
        return None if not pages or pages[0].get("missing") or pages[0].get("invalid") else pages[0]

    async def _search(self, query: str) -> dict:
        d = await self._get(WIKI, action="query", list="search", srsearch=query, srlimit="5",
                            srinfo="suggestion", srprop="redirecttitle")
        q = topic_key(query)
        hits = d.get("query", {}).get("search", [])
        suggestion = d.get("query", {}).get("searchinfo", {}).get("suggestion", "")
        names = ([(suggestion, suggestion)] if suggestion else []) + [
            (n, h["title"]) for h in hits for n in (h.get("redirecttitle"), h["title"]) if n]
        # Only accept a close spelling. Guessing a loosely related article would give
        # true facts about the wrong thing.
        for name, title in names:
            k = topic_key(re.sub(r"\(.*?\)", "", name))
            if k == q or edit_distance(k, q) <= max(1, min(2, len(q) // 4)):
                if page := await self._page(title):
                    return page
        raise NoSource(f"no article is clearly about '{query}'")

    async def _meanings(self, title: str) -> list[dict]:
        """Meanings of an ambiguous name, best known first. 'Best known' is the number of
        language editions with an article: free, stable, and not a model's guess."""
        base = re.sub(r"\s*\(disambiguation\)$", "", title)
        d = await self._get(WIKI, action="query", generator="links", titles=title, gplnamespace="0",
                            gpllimit="200", prop="pageprops", ppprop="wikibase_item|disambiguation", redirects="1")
        key = topic_key(base)
        pages = [p for p in d.get("query", {}).get("pages", [])
                 if "disambiguation" not in p.get("pageprops", {}) and p.get("pageprops", {}).get("wikibase_item")
                 and topic_key(re.sub(r"\(.*?\)", "", p["title"])) == key]
        out = []
        for i in range(0, min(len(pages), 100), 50):
            chunk = pages[i:i + 50]
            ents = (await self._get(WIKIDATA, action="wbgetentities", props="sitelinks|descriptions",
                                    languages="en", ids="|".join(p["pageprops"]["wikibase_item"] for p in chunk)
                                    )).get("entities", {})
            for p in chunk:
                e = ents.get(p["pageprops"]["wikibase_item"], {})
                out.append({"title": p["title"], "qid": p["pageprops"]["wikibase_item"],
                            "description": e.get("descriptions", {}).get("en", {}).get("value", ""),
                            "popularity": len(e.get("sitelinks", {}))})
        return sorted(out, key=lambda m: (-m["popularity"], m["title"]))

    async def _build(self, query: str, page: dict, others: list[dict], passes: int) -> Topic:
        title = page["title"]
        qid = page.get("pageprops", {}).get("wikibase_item", "")
        text_q = self._get(WIKI, action="query", prop="extracts|revisions", titles=title, explaintext="1",
                           exsectionformat="wiki", rvprop="ids")
        redir_q = self._get(WIKI, action="query", prop="redirects", titles=title, rdlimit="200", rdnamespace="0")
        text_d, redir_d = await asyncio.gather(text_q, redir_q)
        p = text_d["query"]["pages"][0]
        ent = {}
        if qid:
            ent = (await self._get(WIKIDATA, action="wbgetentities", ids=qid, languages="en",
                                   props="aliases|descriptions|sitelinks|claims")).get("entities", {}).get(qid, {})
        claims = ent.get("claims", {})
        is_human = any(c.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("id") == "Q5"
                       for c in claims.get("P31", []))
        rev = p.get("revisions", [{}])[0].get("revid", 0)
        names = [query, title, re.sub(r"\s*\(.*?\)$", "", title)]
        names += [a["value"] for a in ent.get("aliases", {}).get("en", [])]
        names += [r["title"] for r in redir_d.get("query", {}).get("pages", [{}])[0].get("redirects", [])]
        aliases = list({topic_key(n): n for n in reversed(names) if topic_key(n)}.values())[::-1]
        return Topic(
            query=query, title=title, qid=qid or f"wiki:{title}",
            description=ent.get("descriptions", {}).get("en", {}).get("value", ""),
            url=f"https://en.wikipedia.org/w/index.php?oldid={rev}", revision=rev,
            retrieved_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            aliases=aliases, popularity=len(ent.get("sitelinks", {})),
            living_person=is_human and "P570" not in claims, other_meanings=others,
            sentences=select_passages(p.get("extract", ""), settings.source_chars, passes))


def select_passages(extract: str, budget: int, passes: int = 0) -> list[Sentence]:
    """Pick the liveliest paragraphs that fit the budget. Plain scoring, no model: it
    cuts input cost several-fold and gives the same answer every time."""
    paras, section, skip = [], "Introduction", False
    for line in extract.split("\n"):
        line = line.strip()
        if m := re.fullmatch(r"(=+)\s*(.*?)\s*=+", line):
            if len(m.group(1)) == 2:
                skip = bool(SKIP.match(m.group(2)))
            section = m.group(2)
            skip = skip or bool(SKIP.match(section))
        elif len(line) > 60 and not skip:
            paras.append((len(paras), section, line))
    lead = [p for p in paras if p[1] == "Introduction"][:3]
    rest = [p for p in paras if p not in lead]

    def score(p):
        hits = len(LIVELY.findall(p[2])) + 0.5 * len(re.findall(r"\b\d[\d,.]*\b", p[2]))
        return -hits / (1 + len(p[2]) / 400), p[0]

    pages: list[list] = [[]]
    used = 0
    for p in lead + sorted(rest, key=score):
        if used + len(p[2]) > budget and pages[-1]:
            pages.append([])
            used = 0
        pages[-1].append(p)
        used += len(p[2])
    if passes >= len(pages):
        return []
    out: list[Sentence] = []
    for _, sec, para in sorted(pages[passes]):
        for s in sentences(para):
            if 25 <= len(s) <= 600:
                out.append(Sentence(len(out) + 1, s, sec))
    return out

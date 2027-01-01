from wonderfacts.llm import Call, hash_embedding
from wonderfacts.sources import NoSource, Sentence, Topic


def topic(title="Octopus", qid="Q1", names=(), pop=100, source=(), **kw):
    return Topic(title, title, qid, "animal", "https://example.org", 1, "now", list(names), pop,
                 sentences=[Sentence(i, s, "x") for i, s in enumerate(source, 1)], **kw)


class FakeSources:
    def __init__(self, t=None):
        self.t = t

    async def resolve(self, q, passes=0):
        if not self.t:
            raise NoSource("no article")
        return self.t


def verdict(i, **kw):
    return {"id": f"C{i}", "true": "yes", "safe": "strict", "fun": 4, "age": 6, "clear": True,
            "neutral": True, "dup": "", "why": ""} | kw


class FakeLLM:
    def __init__(self, facts, verdicts=None, wrong=()):
        self.facts, self.verdicts, self.wrong, self.prompts = facts, verdicts, wrong, []

    async def json(self, step, models, prompt, calls, schema=None, max_tokens=0):
        self.prompts.append((step, prompt))
        calls.append(Call(step, models[0], 100, 10, 0.001))
        if step == "generate":
            return {"facts": [{"t": t, "s": s} for t, s in self.facts]}, models[0]
        if step == "doubt":
            return {"wrong": [{"id": i, "why": "myth"} for i in self.wrong]}, models[0]
        n = prompt.count("\n  evidence: ")
        return {"results": self.verdicts if self.verdicts is not None else
                [verdict(i) for i in range(1, n + 1)]}, models[0]

    async def embed(self, texts, calls):
        return [hash_embedding(t) for t in texts]

# Wonder Facts

Give it a topic. It returns short facts that are checked to be true, safe and fun for readers aged 6 to 12, and serves them from a catalogue that never shows one reader the same fact twice.

**Live demo:** https://wonder-facts-u9wd.onrender.com (free plan: kept awake from 03:00 to 18:00 UTC; at other times the first visit can take about a minute)

**Design note:** [docs/design-note.pdf](docs/design-note.pdf)

## Run it

```bash
GEMINI_API_KEY=your-key docker compose up --build
```

Open http://localhost:8000. Without Docker you need Python 3.11+, PostgreSQL 15+ and pgvector 0.7+:

```bash
pip install -r requirements.txt
```

```bash
DATABASE_URL=postgresql://... GEMINI_API_KEY=your-key uvicorn wonderfacts.api:app
```

Command line, one JSON object per candidate:

```bash
python -m wonderfacts run octopus Mercury godzilla --out samples/facts.jsonl
```

## How it works

1. **Resolve** the topic to one Wikipedia article and its Wikidata id. For a name with many meanings, the best-known one is used and the others are offered.
2. **Choose passages** with plain scoring, and number the sentences.
3. **Write** candidates from those sentences only. The model cites sentence numbers, so it cannot invent a quote.
4. **Check for free** in code: length, one sentence, blocked words, and every number must be in the cited source.
5. **Look for repeats** by meaning, then let the checker decide whether a look-alike makes the same point.
6. **Check** all survivors in one call to a second model. No answer, or "unsure", is never a pass.
7. **Look once more without the source**, because a quote can mislead its reader. Facts that seem wrong are dropped.
8. **Rank** and store, with evidence, check results, models and cost.

A fetch never calls a model. One SQL statement picks the best unseen facts and marks them as seen.

## API

| Call | What it does |
|---|---|
| `POST /api/runs {"topic"}` | Put a topic through the pipeline; poll `GET /api/runs/{id}` |
| `GET /api/facts?topic=&reader=&age=6-8&safety=strict&n=5` | Fetch facts for one reader |
| `GET /api/facts/{id}/audit` | Evidence, check results, models, cost and history |
| `POST /api/facts/{id}/pull {"reason"}` | Remove a fact everywhere (needs `X-Admin-Token`) |

## Quality, measured

Measured on 12 topics that were not used to tune anything (`evals/round3_topics.jsonl`, `evals/round3.json`). The judge is Gemini 3 Flash, which the pipeline does not use. Intervals are 95%.

| | Result |
|---|---|
| Kept facts the judge calls true and safe, from memory | 66 of 79, 83.5% (74% to 90%) |
| The same, after disputed facts are judged again with their source in view | 79 of 79 (95% to 100%) |
| Kept facts judged unsafe | 0 of 79 |
| Good facts we kept (recall, from the stricter judgement) | 66 of 103, 64% (54% to 73%) |
| Cost per 1,000 kept, at paid list prices | $0.46 |

**Read the first two rows together.** The judge's memory can be out of date, so 83.5% may be too low. The second ruling only shows that a fact matches its source, not that the source is right, so 100% is too high. The truth lies between them.

How far the judge can be trusted: on 100 published TruthfulQA answers it passed 49 of 50 true ones and caught 50 of 50 false ones. In the second ruling it caught 15 of 15 facts broken by code and upheld 15 of 15 intact ones. The judge and the pipeline are both Google models, so they may share blind spots.

The judge is also not fully steady. In the benchmark below it saw 75 of the same facts again, in other groups and with the topic named. It disputed 6 of them, against 11 the first time, and gave the same verdict on 66. We keep the lower number as the headline.

**Reruns are comparable.** Running the 12 topics again hours later, with no cached answers, gave the same 126 candidates word for word, and 75 of the 79 kept facts were kept again.

**No fact was checked or labelled by hand.** The labels come from published datasets, from facts broken by code, and from the judge.

Most good facts we lose fail our "fun" check, which is set to be strict.

Model prices come from third-party price guides (see `models.toml`) and need confirming on Google's own page.


## Model benchmark

Twelve topics that were not used for tuning, same sources and prompts for every model ([full results](bench/round2.json), [every fact](bench/round2.facts.jsonl)).

**Writers**, with the checker held fixed. Cost covers the whole pipeline at list prices. "Listed" means kept, at most 10 a topic.

| Model | Topics done | Passed our checks | Listed per topic | USD per 1,000 | Typical answer |
|---|---|---|---|---|---|
| **Gemini 3.1 Flash-Lite (used)** | 12 | 92 of 126 | 7.2 | 0.43 | 1.4 s |
| Gemma 4 31B | 11 | 114 of 142 | 8.9 | 0.26 | 37 s |
| Gemma 4 26B | 8 | 60 of 97 | 7.1 | 0.47 | 87 s |
| Gemini 3.5 Flash-Lite | 12 | 36 of 68 | 3.0 | 0.82 | 1.1 s |
| Gemini 3.8 Flash | 4 | 24 of 34 | 6.0 | 1.61 | 97 s |

**Are they true?** The judge then read all the facts that passed, shuffled together without the writer's name.

| Writer | True and safe, from memory | After disputes are judged with the source | Judged unsafe |
|---|---|---|---|
| **Gemini 3.1 Flash-Lite (used)** | 85 of 92, 92% (85% to 96%) | 92 of 92 | 0 |
| Gemma 4 31B | 102 of 114, 89% (83% to 94%) | 112 of 114 | 2 |
| Gemma 4 26B | 55 of 60, 92% (82% to 96%) | 59 of 60 | 0 |
| Gemini 3.5 Flash-Lite | 33 of 36, 92% (78% to 97%) | 36 of 36 | 0 |
| Gemini 3.8 Flash | 20 of 24, 83% (64% to 93%) | 24 of 24 | 0 |

The intervals overlap, so this does not show that one writer is more truthful than another.

**Checkers**, without the last look. The good facts are ones the judge approved, including those our own checker had rejected. The false ones were broken by code.

| Model | Good facts wrongly rejected | Changed wording caught | Wrong evidence caught | Typical answer |
|---|---|---|---|---|
| **Gemini 3.5 Flash-Lite (used)** | 21 of 103 | 74 of 82 | 75 of 103 | 2.3 s |
| Gemini 3.1 Flash-Lite | 39 of 103 | 74 of 82 | 66 of 103 | 1.1 s |
| Gemma 4 31B | 47 of 91 | 73 of 73 | 77 of 91 | 30 s |
| Gemma 4 26B | 37 of 72 | 55 of 59 | 52 of 72 | 6.9 s |

- **Choice:** 3.1 Flash-Lite writes and 3.5 Flash-Lite checks. Both finished every topic, in seconds. Gemma 4 31B would be cheaper and keep more facts, and the judge found no clear difference in truth. It did write the only two facts judged unsafe, both about sharks, so it is worth a larger test on a paid host before any switch.
- **Limits:** "passed our checks" is our checker's opinion, not proof of truth. Gemini 3.8 Flash stopped at its 20 free requests a day, Gemma 4 26B ran out of room to answer on 4 topics, and Gemma 4 31B was unavailable for one. Speeds come from a busy free tier.

## Fetch latency, measured

Synthetic catalogue: 2 million facts, 40,000 topics, 5 million seen records, 5% misspelt topics. The database, two server processes and the load generator shared one 4-core machine. Requests arrive on a fixed clock, and latency is measured at the server.

| Requests/s | p50 | p95 | p99 | Facts repeated to a reader |
|---|---|---|---|---|
| 300 | 1.9 ms | 2.8 ms | 4.0 ms | 0 |
| 800 | 1.9 ms | 3.5 ms | 22.5 ms | 0 |
| 1,100 | 3.2 ms | 8.9 ms | 17.7 ms | 0 |
| 1,400 | 8.5 ms | 31.0 ms | 50.2 ms | 0 |

This is below the target of 2,000 a second and 50 million facts; those have not been tested. Reproduce with `loadtest/fill.py` and `loadtest/run.py`.

## Tests

```bash
TEST_DATABASE_URL=postgresql://.../wonderfacts_test python -m pytest
```

The database name must contain "test", because its tables are emptied.

## Known limits

- A topic that keeps few facts costs more than $0.50 per 1,000: Titanic kept 2 and cost $1.25 per 1,000.
- A new topic can take a minute when Wikipedia limits requests from a shared address.
- The last look sometimes drops a true fact because the model's knowledge is old.
- One source per fact. If Wikipedia is wrong, the pipeline can be wrong too.
- A name with two wrong letters, such as "octupos", may not match until it has been run once.
- If a model is overloaded or out of quota, the other one takes over its job, so for that run the writer and the checker may be the same model. Each run records the models it used.
- On a free model key the daily quota, not the code, limits how many topics can run.

## Use of AI

Claude (Claude Code) was used to analyse the brief, plan the work and write the code, tests and documentation in this repository.

The brief's PDF has text in its text layer that is not visible on the page: a response header, a section title and an extra output field. Claude pointed them out and I confirmed them by searching the PDF. They are not part of the visible brief, so I left them out and mention them here instead.

# Wonder Facts

Give it a topic. It returns short facts that are checked to be true, safe and fun for readers aged 6 to 12, and serves them from a catalogue that never shows one reader the same fact twice.

> **Status: in progress.** The pipeline, catalogue, API and web page are built and tested with stand-in models. Runs against live models, the sample output, the evaluation, the model benchmark and the deployment are still to come. No quality or cost figure is claimed until it has been measured.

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
7. **Rank** and store, with evidence, check results, models and cost.

A fetch never calls a model. One SQL statement picks the best unseen facts and marks them as seen.

## API

| Call | What it does |
|---|---|
| `POST /api/runs {"topic"}` | Put a topic through the pipeline; poll `GET /api/runs/{id}` |
| `GET /api/facts?topic=&reader=&age=6-8&safety=strict&n=5` | Fetch facts for one reader |
| `GET /api/facts/{id}/audit` | Evidence, check results, models, cost and history |
| `POST /api/facts/{id}/pull {"reason"}` | Remove a fact everywhere (needs `X-Admin-Token`) |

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

- One source per fact. If Wikipedia is wrong, the pipeline can be wrong too.
- A name with two wrong letters, such as "octupos", may not match until it has been run once.
- On a free model key the daily quota, not the code, limits how many topics can run.

## Use of AI

Claude (Claude Code) was used to analyse the brief, plan the work and write the code, tests and documentation in this repository.

The brief's PDF has text in its text layer that is not visible on the page: a response header, a section title and an extra output field. They are left out until the sender confirms whether they are wanted.

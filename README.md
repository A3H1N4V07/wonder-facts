# Wonder Facts

My submission for the ADIIVA AI/ML internship takes a topic like `octopus` and returns up to ten short facts for children aged 6–12. Each fact comes with the source sentences used to check it. The catalogue remembers which facts each reader has seen.

[Live demo](https://wonder-facts-u9wd.onrender.com) · [Design note](docs/design-note.pdf) · [10 sample topics](samples/facts.jsonl) · [AI assistance](#my-submission-and-ai-assistance)

Try fetching `cow` twice with the same reader ID. The catalogue should match cattle and return different facts on the second request, or report that the reader has seen them all. A new topic can take longer because the worker has to generate and verify facts first. The free Render instance may take a minute to wake up.

## Run it

With Docker Desktop running, set `GEMINI_API_KEY` in the shell. In PowerShell, use the following commands.

```powershell
$env:GEMINI_API_KEY = Read-Host "Gemini API key"
docker compose up --build
```

Open http://localhost:8000. To test withdrawals, set `ADMIN_TOKEN` before starting Compose. Keep credentials out of Git.

For a local install, use Python 3.11+, PostgreSQL 15+ and pgvector 0.7+. Set `DATABASE_URL` and `GEMINI_API_KEY` in the environment, then run these commands.

```sh
python -m pip install -r requirements.txt
python -m uvicorn wonderfacts.api:app
```

To write one JSON object per candidate, including rejections, run the CLI.

```sh
python -m wonderfacts run octopus Mercury godzilla --out demo-output.jsonl
```

Add `--store` to compare candidates with the existing catalogue and save the results. The example above leaves the submitted sample file untouched.

## How it works

**Generation.** The pipeline resolves the topic through Wikipedia and Wikidata, ranks passages and numbers the sentences. Google's Gemini 3.1 Flash-Lite cites sentence IDs. Python copies the original text from a fixed revision so a reviewer can check the quote.

**Verification.** Cheap checks catch problems such as unsupported numbers before the paid verification call. Gemini 3.5 Flash-Lite checks the remaining candidates in a batch. A second pass without the passage caught four of six errors in the initial evaluation. It costs about $0.03 per 1,000 kept facts. The trade-off is that the model can reject a recent fact if its knowledge is stale.

**Retrieval.** FastAPI and Uvicorn serve the catalogue from PostgreSQL using asyncpg. During ingestion, pgvector and Google's gemini-embedding-001 help find possible repeats. Fetching uses no model calls. A single SQL statement selects unseen facts and records them for that reader. If the network drops the response, those facts still count as seen.

## API

| Call | What it does |
|---|---|
| `POST /api/runs {"topic":"octopus"}` | Put a topic through the pipeline; poll `GET /api/runs/{id}` |
| `GET /api/facts?topic=&reader=&age=6-8&safety=strict&n=5` | Fetch facts for one reader |
| `GET /api/facts/{id}/audit` | Evidence, check results, models, cost and history |
| `POST /api/facts/{id}/pull {"reason":"source corrected"}` | Remove a fact everywhere (needs `X-Admin-Token`) |

## Quality, measured

Measured on 12 topics that were not used to tune anything (`evals/round3_topics.jsonl`, `evals/round3.json`). The judge is Google Gemini 3 Flash Preview (`gemini-3-flash-preview`), separate from the generation pipeline. Intervals are 95%.

| | Result |
|---|---|
| Kept facts the judge calls true and safe, from memory | 66 of 79, 83.5% (74% to 90%) |
| The same, after disputed facts are judged again with their source in view | 79 of 79 (95% to 100%) |
| Kept facts judged unsafe | 0 of 79 |
| Good facts we kept (recall, from the stricter judgement) | 66 of 103, 64% (54% to 73%) |
| Cost per 1,000 kept, at paid list prices | $0.46 |

The judge disputed 13 facts from memory and accepted all 13 when shown the passages. Agreement with Wikipedia does not establish independent accuracy. The 64% recall estimate covers good candidates in this run, not every fact available about each topic.

How far the judge can be trusted: on 100 published TruthfulQA answers it passed 49 of 50 true ones and caught 50 of 50 false ones. In the second ruling it caught 15 of 15 facts broken by code and upheld 15 of 15 intact ones. The judge and the pipeline are both Google models, so they may share blind spots.

The judge is also not fully steady. In the benchmark below it saw 75 of the same facts again, in other groups and with the topic named. It disputed 6 of them, against 11 the first time, and gave the same verdict on 66. We keep the lower number as the headline.

**Reruns are comparable.** Running the 12 topics again hours later, with no cached answers, gave the same 126 candidates word for word, and 75 of the 79 kept facts were kept again.

**No fact was checked or labelled by hand.** The labels come from published datasets, from facts broken by code, and from the judge.

Most good facts we lose fail our "fun" check, which is set to be strict.

Model prices come from third-party price guides (see `models.toml`) and need confirming on Google's own page.


### Check coverage

Run `python -m bench.coverage_report evals/round3_topics.jsonl` offline.
Of 126 candidates, 93 have a recorded clarity pass, zero have a recorded
clarity failure and 33 have no clarity verdict. Rejected candidates can
lack results for other checks. The recorded subset is selective.

### Would a stricter reading limit help?

Run `python -m evals.readability_analysis` to replay the grade filter on the 79 kept facts.

| Maximum grade | Removed | Left |
|---|---:|---:|
| 6 | 45 | 34 |
| 8 | 21 | 58 |
| 10 | 6 | 73 |
| 12 | 1 | 78 |
| 14 | 0 | 79 |

A grade-8 limit would remove more than a quarter of this set. The experiment measures retention alone. It gives no evidence that the remaining facts are easier for children to understand. The prototype keeps 14 as a coarse filter and uses the model's age check separately. The next experiment would compare the removed and retained groups with an independent automated age assessment.

## Model benchmark

The historical `pass_rate` in `bench/round2.json` measures the share
without a recorded failure. Missing outcomes count toward that share.
The saved writer rows lack individual check results, so those rates
cannot be corrected retrospectively from those rows. New runs save
pass, fail and missing counts in `check_outcomes` and calculate rates
only among recorded verdicts. A null rate means no verdicts.


Twelve topics that were not used for tuning, same sources and prompts for every model ([full results](bench/round2.json), [every fact](bench/round2.facts.jsonl)).

**Writers**, with the checker held fixed. Cost covers the whole pipeline at list prices. "Listed" means kept, at most 10 a topic.

| Model | Topics done | Passed our checks | Listed per topic | USD per 1,000 | Typical answer |
|---|---|---|---|---|---|
| **Gemini 3.1 Flash-Lite (used)** | 12 | 92 of 126 | 7.2 | 0.43 | 1.4 s |
| Gemma 4 31B | 11 | 114 of 142 | 8.9 | 0.26 | 37 s |
| Gemma 4 26B | 8 | 60 of 97 | 7.1 | 0.47 | 87 s |
| Gemini 3.5 Flash-Lite | 12 | 36 of 68 | 3.0 | 0.82 | 1.1 s |
| Gemini 3.8 Flash | 4 | 24 of 34 | 6.0 | 1.61 | 97 s |

### Recorded failures by writer

Each percentage is the fraction of generated candidates with a recorded failure for that check, calculated as one minus the historical rate. A zero can include missing verdicts. The offline benchmark had no live catalogue, so novelty here covers the batch only.

| Writer | True | Safe | Fun | Age | Clear | Neutral | New |
|---|---:|---:|---:|---:|---:|---:|---:|
| gemini-3.1-flash-lite | 14.3% | 1.6% | 11.9% | 0.8% | 0.0% | 0.0% | 0.0% |
| gemini-3.5-flash-lite | 16.2% | 2.9% | 8.8% | 1.5% | 17.6% | 0.0% | 1.5% |
| gemma-4-31b-it | 10.6% | 0.0% | 7.7% | 0.7% | 0.7% | 0.0% | 0.7% |
| gemini-3.8-flash | 14.7% | 0.0% | 11.8% | 2.9% | 0.0% | 0.0% | 0.0% |
| gemma-4-26b-a4b-it | 13.4% | 0.0% | 14.4% | 0.0% | 12.4% | 0.0% | 3.1% |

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

At 1,400 requests/s the p99 exceeded the 50 ms limit by 0.2 ms. Neither 2,000 requests/s nor 50 million facts has been tested. The next profiling run should separate connection-pool waits from history writes. Reproduce with `loadtest/fill.py` and `loadtest/run.py`.

## Tests

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m bench.coverage_report samples/facts.jsonl
```

For integration tests, set `TEST_DATABASE_URL` to a disposable PostgreSQL database with pgvector available before running pytest. The database name must contain `test`. The suite empties its tables. Without this setting the database tests are skipped.

## Known limits

- A topic that keeps few facts costs more than $0.50 per 1,000: Titanic kept 2 and cost $1.25 per 1,000.
- A new topic can take a minute when Wikipedia limits requests from a shared address.
- The last look sometimes drops a true fact because the model's knowledge is old.
- One source per fact. If Wikipedia is wrong, the pipeline can be wrong too.
- A name with two wrong letters, such as "octupos", may not match until it has been run once.
- If a model is overloaded or out of quota, the other one takes over its job, so for that run the writer and the checker may be the same model. Each run records the models it used.
- On a free model key the daily quota, not the code, limits how many topics can run.

## My submission and AI assistance

I used Claude Code to interpret the brief, plan the system and write code, tests and documentation. I asked ChatGPT (Codex) to review the repository against the assignment. It identified the missing-verdict issue, updated the benchmark, added regression tests, ran the coverage and readability analyses, and revised the README and design note.

The evaluation uses automated labels and model judgments. The scripts and saved data are included so reviewers can reproduce the offline analyses without an API key.

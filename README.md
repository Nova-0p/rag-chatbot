# ResearchPilot

**Research you can check, sentence by sentence.**

[![Live demo](https://img.shields.io/badge/Live%20demo-researchpilot--l60m.onrender.com-7aa2f7?style=for-the-badge&labelColor=0d1117)](https://researchpilot-l60m.onrender.com)

ResearchPilot is a multi-agent research assistant. Give it a topic and it plans an outline, waits for you to
approve it, searches and reads the web, writes a cited report, and removes any sentence its sources do not back.
Then you can ask for changes (only the affected sections are redone), find conflicting claims between sources,
run a sentiment and recommendations analysis, and chat with the report through a RAG chatbot.

### Live demo: **<https://researchpilot-l60m.onrender.com>**

No sign-up needed:

- **Read a finished report:** open the [example report](https://researchpilot-l60m.onrender.com/examples/0121f27588ad)
  and click any citation to see the passage behind it.
- **Run your own:** type a topic on the home page and press *Plan the report*. You continue as a guest with
  3 free reports.

> Hosted on a free plan: guest work is temporary and is cleared when the server restarts. If the site has been
> idle, the first page can take up to a minute to load.

Built with **LangGraph, LangChain, FastAPI, Chroma, fastembed and LangSmith**.

---

## What it does

| | |
|---|---|
| **You stay in charge** | The agent stops after planning. You rename, reorder, add or remove sections, then approve. Nothing is researched before that. |
| **Every sentence is checked** | Each section is searched, read, written and verified in its own worker. Sentences that their sources do not support are removed, and the report shows how many. |
| **Citations you can open** | Click a citation to see the exact passage it rests on. The Sources tab lists every page with its publish date and the sentences that cite it. |
| **Edits redo only what changed** | Ask for a change in plain words, or use a section's buttons (more detail, better sources, rewrite, remove). Only the sections the request touches are redone. |
| **Conflict detection** | Finds claims that disagree across sources, scores each source (authority, recency, closeness to the data, corroboration), recommends one, and rewrites only the affected sentences when you apply it. |
| **Analysis** | Sentiment per source, opportunities, risks and recommendations, each traced back to sections and sources. |
| **Chat with the report** | Add the report to the knowledge base and ask questions. Answers cite the report; questions it cannot answer get "I don't know". |
| **Cost and activity** | Every run records time, tokens, LLM calls and cost; every revision records what it changed. |

## How a report is built

```
topic ─► guardrails ─► plan outline ─► YOU APPROVE ─► one worker per section ─► assemble ─► report
                                                        search → read → write → verify
                                                                                    │
                       YOU ASK FOR A CHANGE ─► only the affected sections ◄─────────┘
```

A finished report reads: **Executive Summary**, the researched sections, **Conflicting Information**,
**Opportunities and Risks**, **Recommendations**, **Conclusion**, **References**.
The summary and conclusion are written from the report's own verified sentences and keep their citations.

## Results

Measured on 12 fixed topics, with a judge model from a different family than the writer
(full method in [docs/EVALUATION.md](docs/EVALUATION.md)):

| Metric | Without verification (v1) | ResearchPilot (v2) |
|---|---:|---:|
| Citation URLs that resolve | 1.00 | 1.00 |
| Groundedness (supported sentences) | 0.83 | 0.88 |
| Hallucination rate (lower is better) | 0.17 | 0.12 |
| Uncited sentences per report (lower is better) | 1.42 | 0.00 |

## Run it locally

```bash
./start.sh
```

That one command installs `uv` if it is missing, installs the dependencies, creates `.env` from `.env.example`
(and stops so you can fill in your keys), checks that the keys work, starts the server on the first free port
from 8000 and opens the browser.

By hand:

```bash
brew install uv
uv sync
cp .env.example .env      # then fill in the keys you have
uv run python scripts/check_setup.py
uv run uvicorn app.main:app --reload
```

Open <http://127.0.0.1:8000>. No Docker or database server is needed: accounts and checkpoints live in SQLite
and vectors in Chroma, all under `data/`.

**Minimum keys:** one LLM provider (`LLM_PROVIDER`, `LLM_MODEL` and its API key; Google, Groq, Anthropic and
OpenAI are supported) and one search provider (`TAVILY_API_KEY`, or `SEARCH_PROVIDER=ddgs`, which needs no key).

## Deploy

The repo includes a `Dockerfile` and a Render blueprint (`render.yaml`). On Render: **New → Blueprint**, pick
this repo, fill in the keys from your `.env`, and apply. Step-by-step guide, costs and fixes:
[docs/DEPLOY.md](docs/DEPLOY.md).

The app needs a server that stays on (reports run in the background for a few minutes), so serverless hosts
such as Vercel are not a fit. The same Dockerfile runs on Railway or Fly.io.

## Accounts, guests and examples

- **Accounts** (`AUTH_ENABLED=true`): sign up, enter the 6-digit code sent by e-mail (Brevo), and you are in.
  "Forgot it?" sends a one-time reset link. Reports and chats belong to the user who created them. Without
  `BREVO_API_KEY` the code is printed in the server log, which is enough for local testing.
- **Guests** (`GUEST_MODE=true`): "Continue as guest" opens a private workspace in one click, with a small
  budget (`GUEST_REPORT_LIMIT` reports, `GUEST_ACTION_LIMIT` other model calls) and no document uploads.
  Signing up keeps everything made as a guest. Guests are removed after `GUEST_TTL_DAYS`.
- **Example reports** live in `examples/reports/` and open read-only at `/examples/<id>` without signing in.
  To add one, finish a report in the app, then run `uv run python -m app.examples add <report id>`.

## Memory

- **Within a chat:** the last `MEMORY_MAX_MESSAGES` messages go to the model word for word and older ones as a
  short summary. If summarising fails a plain excerpt is used, so memory never breaks the chat.
- **Across chats:** what you say about yourself ("my name is Aditya", "remember that I prefer short answers")
  is saved per user and given to every chat and the research box. "Forget everything about me" erases it.
- **Research box:** keeps its own conversation, so follow-ups work there too.

## Configuration

All settings are in `.env` (see `.env.example` for every option with comments).

| Variable | What it does |
|---|---|
| `LLM_PROVIDER`, `LLM_MODEL` | Main model: `groq`, `google`, `anthropic` or `openai`. |
| `LLM_FALLBACK_PROVIDER`, `LLM_FALLBACK_MODEL` | Takes over for a call when the main provider errors. |
| `LLM_FAST_MODEL` | Smaller model for the claim judge and the edit planner. Empty means the main model. |
| `GROQ_API_KEY`, `GOOGLE_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` | Only the keys for the providers you use. |
| `SEARCH_PROVIDER` | `tavily` (needs `TAVILY_API_KEY`), `firecrawl` (needs `FIRECRAWL_API_KEY`), `ddgs` (no key) or `wikipedia`. The others act as backups. |
| `EMBEDDING_MODEL` | `fastembed:BAAI/bge-small-en-v1.5` (local, no key), `hash`, or `openai:<model>`. |
| `RETRIEVAL_MODE`, `TOP_K`, `MIN_SCORE` | `dense`, `bm25` or `hybrid` retrieval for the chat. |
| `RESEARCH_MAX_SECTIONS`, `RESEARCH_SOURCES_PER_SECTION`, `RESEARCH_PARALLEL_SECTIONS` | Size and speed of a report. |
| `RESEARCH_VERIFY` | `false` skips claim verification (the v1 baseline in the evals). |
| `RESEARCH_SYNTHESIS`, `RESEARCH_AUTO_ANALYSIS` | Write the summary and conclusion; run the analysis once a report is ready. |
| `RESEARCH_ROUTING` | Greetings and quick questions in the research box are answered directly; only real topics start a report. |
| `RESEARCH_MAX_LLM_CALLS` | Hard cap on LLM calls per run. |
| `SMART_ROUTING`, `GUARDRAILS` | Skip retrieval for small talk; block prompt injection and harmful requests before any model is called. |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` | Tracing. Every run is tagged with the report id. |
| `AUTH_ENABLED`, `SESSION_TTL_DAYS` | Accounts on or off; how long a login lasts. |
| `GUEST_MODE`, `GUEST_REPORT_LIMIT`, `GUEST_ACTION_LIMIT`, `GUEST_TTL_DAYS` | Guest access and its budget. |
| `ADMIN_LOGIN`, `ADMIN_PASSWORD` | A built-in account that signs in with a name instead of an e-mail. |
| `BREVO_API_KEY`, `BREVO_SENDER_EMAIL`, `BREVO_SENDER_NAME` | Sends the sign-up code and the reset link. |
| `APP_BASE_URL` | The public address, used in e-mailed links. |
| `DATA_DIR` | Where everything the app writes is kept (default `data/`). |

## Tests and evals

```bash
uv run pytest                      # no network or API key needed
uv run ruff check                  # lint
uv run ruff format --check         # formatting

uv run python -m evals.run --label v1 --no-verify --retrieval dense   # baseline
uv run python -m evals.run --label v2                                 # full system
uv run python -m evals.compare v1 v2
uv run python -m evals.conflicts          # conflict check precision/recall on seeded cases
```

## Project layout

```
app/
  research/        the research agent
    graph.py         main LangGraph graph: guard, plan, outline review, sections, assemble, feedback loop
    section.py       per-section worker graph: search, read, write, verify
    verify.py        claim parsing and the two-stage support check
    analysis.py      sentiment, opportunities, risks, recommendations (grounded in code)
    synthesis.py     Executive Summary and Conclusion from the finished sections
    conflicts.py     conflict graph; conflict_trust.py / conflict_values.py score sources (no LLM)
    service.py       background runs and report snapshots; store.py keeps one JSON file per report
  chat/            RAG chat engine: routing, guardrails, memory, tool approval
  vectordb/        chunking, embeddings, Chroma store, dense / BM25 / hybrid retriever
  auth/            accounts: sign-up code, sign-in, reset link, SQLite store, Brevo e-mail
  guests.py        guest mode: one-click access, budget, clean-up, keeping work on sign-up
  examples.py      read-only example reports
  api/             JSON endpoints
templates/, static/  the UI: welcome page (three.js + Motion), auth page, app pages
examples/          example reports shipped with the code
evals/             test topics, judges, metrics, runner, comparison
tests/             unit tests, plus tests/contract/ for the training milestones
docs/              architecture, evaluation, deployment, project brief, system design, presentations
```

## Documentation

- Architecture and design decisions: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Evaluation method and results: [docs/EVALUATION.md](docs/EVALUATION.md)
- Deployment: [docs/DEPLOY.md](docs/DEPLOY.md)
- Original project brief: [docs/PROJECT_BRIEF.md](docs/PROJECT_BRIEF.md)
- System design and next steps (open in a browser): [docs/system-design.html](docs/system-design.html), [docs/next-steps.html](docs/next-steps.html)
- Presentations: [docs/presentations/](docs/presentations/)

# Audience IQ

**Brand intelligence that remembers.** Audience IQ helps small restaurants and food businesses turn social post performance and customer comments into persistent brand knowledge, evidence-backed marketing decisions, and a campaign learning loop.

**Live demo:** https://audience-iq-web-production-609b0b47.up.railway.app/
*(Demo data is synthetic. The free-tier backend may take a few seconds to wake up.)*

---

## What it does

Most analytics dashboards report numbers and forget them. Most chatbots answer the current prompt and forget the brand. Audience IQ keeps a loop going:

1. **Collect evidence:** post metrics, customer comments, campaign dates, owner feedback.
2. **Understand customers:** recurring themes, sentiment, demand and friction.
3. **Compute performance:** engagement by format, topic and posting hour, calculated in Python from your records.
4. **Remember:** store short, evidence-backed facts as brand-scoped memory (one memory bank per brand).
5. **Recall:** retrieve only the memories relevant to the current question.
6. **Recommend:** the strategist combines metrics, customer voice and memory, and cites what it used.
7. **Human review:** the owner decides. Nothing is published or changed automatically.
8. **Measure and learn:** campaign autopsies compare results against a baseline and retain the outcome.

**Design rule:** the language model never calculates numbers. Python computes every metric, and the model only explains them.

---

## How to use the website

The sidebar has seven pages. Start at the top and work down.

| Page | What it is for |
|---|---|
| **Command center** | Headline numbers: average engagement, impressions, interactions, sentiment, engagement trend, format leaderboard and signals to watch. |
| **Customer voice** | Comments grouped by theme with sentiment counts and example quotes. Highlights demand (positive interest) and friction (recurring complaints). |
| **Campaign intelligence** | Create a campaign (name, goal, dates), then run an **autopsy**: it compares the campaign window with the previous window of equal length and keeps the lesson in memory. |
| **Analytics** | Format, topic and posting-hour comparisons, top posts, content-mix drift, historical engagement ranges, and competitor benchmarks. |
| **AI strategist** | Ask questions such as "What should we publish next week and why?". Answers use computed metrics, customer voice and retrieved memory. |
| **Campaign studio** | A seven-day content plan with one controlled experiment, shaped by demand, friction and memory. |
| **Brand memory** | Everything the agent has retained, with kind, evidence, confidence and source. Add human feedback here. |

### Quick start (about five minutes)

1. Open the site and pick **Hyderabad Bites** in the brand switcher (the seeded demo brand).
2. Click **Run learning pass**. This stores measured patterns, such as the best format and topic, as memories with evidence.
3. Open **Brand memory** and check what was retained. Run the learning pass again: the count should not grow, because identical facts are updated, not duplicated.
4. Open **AI strategist** and ask: `What should we publish next week, and what evidence supports that?`
5. Add a fact the agent could not know (for example *"We close at 11pm on weekdays"*) with **Add human feedback**, then ask again and see it used.
6. Open **Campaign intelligence**, create a campaign whose dates fall inside your data, and run its autopsy.
7. Switch brands and confirm that memory is not shared between them.

### Adding your own data

Click **Import data** (top right) and choose one of four file types. All files must be **CSV, UTF-8, under 5 MB**.

| Import type | Required columns | Optional columns |
|---|---|---|
| **Post performance** | `posted_at, format, topic, impressions, likes, comments, shares, saves` | `id, platform, caption` |
| **Audience comments (labelled)** | `comment, sentiment, topic` | |
| **Raw customer comments** | `comment` | `created_at, post_id` |
| **Competitor benchmark** | `competitor, posted_at, format, topic, impressions, engagements` | |

Rules:
- `posted_at` must be ISO-8601, for example `2026-12-01T19:00:00`.
- Metrics must be non-negative whole numbers.
- `sentiment` must be `positive`, `neutral` or `negative`.
- Templates are in `backend/data/`.
- **Duplicate protection:** uploading the exact same file twice returns an error (HTTP 409) so your counts don't inflate. To import it anyway, add `&force=true` to the upload request.
- **Raw comments** are labelled automatically (by the language model if a key is set, otherwise by a keyword method). Treat these labels as provisional.
- **Only upload data you have permission to analyse.** Remove personal details from comments first.

Data tagged `synthetic` is demo data. Imported rows are tagged `imported`.

---

## Reading the results honestly

- Seeded metrics and comments are **synthetic**, not from a real restaurant.
- Comments are directional signals, **not a representative survey**.
- Engagement patterns are **correlations**. For example, a posting hour that looks strong across 5 posts is early evidence, not a rule.
- Campaign comparisons are **observational**, not proof the campaign caused a change.
- Engagement ranges are historical averages with approximate uncertainty (mean ± about 1.96 standard errors). They are **not predictions**.
- Content-mix drift describes the content mix, not individual customers' changing preferences.
- Competitor numbers are only comparable when the platform and metric definitions match.
- The app **never publishes posts, replies to customers or changes operations**. A human approves every step.

---

## How memory works

- Each brand has its own memory bank (`audience_iq_<brand_id>`), so brands cannot leak into each other.
- Memories are short facts with a kind (performance observation, campaign outcome, human feedback, temporary constraint), evidence, confidence and source.
- Retaining the same fact twice updates the existing local record instead of adding a copy.
- **Chat transcripts are not stored as memory.** They live in a `conversations` table only. (Version 3.0 stored whole answers as memories, which caused answers to quote themselves; fixed in 3.1.)
- Temporary constraints carry an expiry date and are ignored after it.
- Strategist answers cite the memory IDs they used.
- With a Hindsight server configured, memories are retained to and recalled from Hindsight. Without one, a local SQLite store is used and clearly labelled **LOCAL**. The sidebar badge shows which one is active.

---

## Tech stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 15, React 19, TypeScript, Recharts, Lucide icons |
| Backend | FastAPI (Python) |
| Records | SQLite |
| Persistent memory | [Hindsight](https://github.com/vectorize-io/hindsight) (optional external service) with a local SQLite fallback |
| Language model | Any OpenAI-compatible chat-completions API (Groq, Gemini and others), optional |
| Agent collaboration | BAND Python SDK, optional |

---

## Run it locally (macOS)

Requirements: Python 3.11+, Node.js 20.9+ (22 recommended), npm.

**Terminal 1: backend** (first time only: create the environment and `.env`)
```bash
cd ~/Downloads/audience-iq/backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp -n .env.example .env        # -n keeps your existing .env
uvicorn app.main:app --reload --port 8000
```
Next time, only run:
```bash
cd ~/Downloads/audience-iq/backend && source .venv/bin/activate && uvicorn app.main:app --reload --port 8000
```

**Terminal 2: frontend**
```bash
cd ~/Downloads/audience-iq/frontend
npm install
npm run dev
```

Open http://localhost:3000. Backend health: http://localhost:8000/api/health. API docs: http://localhost:8000/docs.

If something is stuck, free the ports:
```bash
lsof -ti:8000 | xargs kill -9; lsof -ti:3000 | xargs kill -9
```

### Configuration (`backend/.env`)

```dotenv
# Language model (optional). Leave blank for the built-in offline strategist.
GROQ_API_KEY=
GROQ_MODEL=openai/gpt-oss-120b
GROQ_BASE_URL=https://api.groq.com/openai/v1

# Hindsight memory (optional). If unreachable, the app falls back to local memory.
HINDSIGHT_BASE_URL=
HINDSIGHT_API_KEY=

# Extra allowed browser origins for a deployed frontend, comma-separated
CORS_ORIGINS=

DATABASE_PATH=./data/audience_iq.db
```

**Using Google Gemini instead of Groq** (the variable names stay the same, since both are OpenAI-compatible):
```dotenv
GROQ_API_KEY=<your Gemini key>
GROQ_MODEL=gemini-3.5-flash-lite
GROQ_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
```

Restart the backend after editing `.env`. **Never commit `.env`, never put keys in the frontend, and revoke any key you have pasted publicly.**

### Connecting Hindsight

Run a Hindsight server (see the [Hindsight repository](https://github.com/vectorize-io/hindsight) and [documentation](https://hindsight.vectorize.io/)), then set `HINDSIGHT_BASE_URL` (and `HINDSIGHT_API_KEY` if required) in `backend/.env` and restart. Check `/api/health`: `memory_mode` reads `hindsight` only after a successful connection check. Learn more about the idea in [what agent memory is](https://vectorize.io/what-is-agent-memory).

---

## Deploying

The live demo runs on Railway as two services.

**Backend** (from `backend/`; needs a `Procfile` containing `web: uvicorn app.main:app --host 0.0.0.0 --port $PORT`):
```bash
railway init -n audience-iq-api
railway up --detach
railway variables --set "GROQ_API_KEY=..." --set "GROQ_MODEL=gemini-3.5-flash-lite" --set "GROQ_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai"
railway domain
```

**Frontend** (from `frontend/`). The backend address is baked in at build time, so set it before deploying:
```bash
railway init -n audience-iq-web
railway service                      # select audience-iq-web
railway variables --set "NEXT_PUBLIC_API_URL=https://<your-backend-domain>"
railway up --detach
railway domain
```

**Then allow the frontend in the backend:**
```bash
cd backend && railway variables --set "CORS_ORIGINS=https://<your-frontend-domain>"
```

Notes: on free hosting the SQLite file is not persistent, so redeploys reset data (the demo brands re-seed automatically). Attach a volume or move to a hosted database for real data.

---

## API overview

`GET /api/health` · `GET/POST /api/brands` · `GET /api/dashboard/{brand}` · `GET /api/memories/{brand}` · `POST /api/learn/{brand}` · `POST /api/chat` · `POST /api/feedback` · `GET /api/customer-voice/{brand}` · `POST /api/campaigns` · `GET /api/campaigns/{brand}` · `POST /api/campaigns/{id}/autopsy` · `GET /api/plan/{brand}` · `GET /api/forecast/{brand}` · `POST /api/upload/{posts|comments|raw-comments|competitors}?brand_id=...`

Full interactive documentation is at `/docs` on the running backend.

---

## Tests

```bash
cd backend && source .venv/bin/activate && python -m pytest -q tests
```
Covers the dashboard, learning pass (and its idempotency), strategist answers (no nested repeats), customer voice examples, CSV validation, duplicate-import blocking, campaign autopsy and planner.

---

## Optional: BAND agents

Four role runners (Strategist, Audience Analyst, Memory Researcher, Evidence Critic) are included in `backend/band_agents.py`. They need four registered BAND agent identities and a shared room. Copy `band/agent_config.yaml.example` to `band/agent_config.yaml` (git-ignored) and add each agent's ID and key, then start each role in its own terminal:

```bash
python band_agents.py strategist
python band_agents.py audience_analyst
python band_agents.py memory_researcher
python band_agents.py evidence_critic
```

The "specialist roles" panel inside the app is a **local preview only**. It is not live BAND collaboration. See `band/README.md`.

---

## Project layout

```
backend/    FastAPI app, analytics, memory adapter, seed data, tests, CSV templates
frontend/   Next.js interface
band/       Optional BAND agent configuration
docs/       Architecture, demo script, pilot playbook, changelogs
```

---

## Changelog

- **3.1:** Fixed the memory feedback loop (transcripts are no longer stored as memories), made memory retention idempotent, shortened and de-duplicated the strategist's memory section with cited memory IDs, de-duplicated customer voice examples, added duplicate-import protection (HTTP 409), and added env-configurable CORS for deployment. See `docs/V3_1_CHANGELOG.md`.
- **3.0:** Customer voice, raw comment import, campaign autopsy, typed human feedback.
- **2.0:** Editorial redesign, evidence-aware analytics, drift detection, competitor benchmarks.

## Known limitations

- Live Hindsight, BAND and Instagram/Meta connections are not verified or implemented in the demo deployment. Data enters through CSV import.
- Local de-duplication covers the SQLite mirror only. Behaviour of repeated retains inside Hindsight is untested.
- A full import manager (column mapping, preview, dataset catalogue, demo/imported toggle) is planned.
- Sentiment and topic labels are provisional and not yet editable in the interface.

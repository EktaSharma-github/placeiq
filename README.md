# PlaceIQ: Campus Placement & Recruitment Management System

A PostgreSQL database that replaces a placement committee's spreadsheets and **enforces the placement policy inside the database**: eligibility cut-offs, interview scheduling and the one-offer rule.

Built as the course project for **Fundamentals of Database Systems** (PGDBA, IIM Calcutta). It covers the full course arc: ER/EER modelling, relational mapping, normalization to BCNF, constraints, triggers, transactions, analytical SQL and indexing.

![PostgreSQL](https://img.shields.io/badge/PostgreSQL-15%2B-336791?logo=postgresql&logoColor=white)
![Tables](https://img.shields.io/badge/tables-22-blue)
![Normal form](https://img.shields.io/badge/normal%20form-BCNF-success)

---

## The problem

The committee runs recruitment from spreadsheets with one row per student, per company, per interview round. That causes:

- **Duplication.** Company details are repeated on every applicant's row.
- **Anomalies.** You can't add a job until someone applies, and deleting the last applicant deletes the job.
- **Silent rule-breaking.** Ineligible students apply, students get double-booked for interviews, and placed students keep interviewing.

PlaceIQ normalizes this data into 22 BCNF tables. Each business rule becomes a constraint or a trigger, so the database itself rejects invalid data.

## Highlights

| Area | What's in it |
|---|---|
| **EER modelling** | Overlapping specialization (Person → Student / Recruiter / Committee / Alumnus); disjoint, total specialization (Job → Internship / Full-time); a weak entity (Interview Round); aggregation (an Application is evaluated in rounds); a **category / union type** (Sponsor = Company ∪ Alumnus) |
| **Normalization** | Worked from the raw spreadsheet: FDs, anomalies, 1NF → 2NF → 3NF → BCNF, lossless and dependency-preserving, plus a 3NF-vs-BCNF trade-off discussion |
| **Declarative integrity** | Disjointness enforced with composite FKs on (id, discriminator); `EXCLUDE USING gist` to stop overlapping interview slots; `ON DELETE CASCADE / RESTRICT / SET NULL (col)` chosen per relationship |
| **Triggers** | Eligibility on apply (CGPA, program, backlogs, deadline, opt-out); a **one-offer policy** that atomically declines other offers, withdraws open applications and frees interview slots; deferred constraint triggers for total specialization |
| **Transactions** | Atomic offer acceptance; row-level locking (`FOR UPDATE`) with a fixed lock order, so concurrent acceptances queue instead of deadlocking |
| **Analytical SQL** | Relational division, window functions (`DENSE_RANK`, `NTILE`, running `SUM OVER`), correlated subqueries, `LATERAL`, CTEs, views |
| **Performance** | `EXPLAIN ANALYZE` on 600k rows: **72.8 ms → 0.16 ms** with a composite index, **0.08 ms** with a partial index that is 25× smaller |
| **Security** | A live SQL-injection demo: string concatenation leaks all 180 records, while bound parameters return 0. The vulnerable path is sandboxed by a least-privilege role (`GRANT SELECT` only) and a read-only transaction |
| **AI text-to-SQL** | Executives ask in plain English and get an answer, the SQL, relational algebra, a live chart and the query plan. RAG over the schema, 7 security layers, free LLMs or a fully offline mode |
| **Web UI + REST API** | A FastAPI backend and a browser front-end where every action (apply, make offer, accept) goes through the real triggers, and rejections show which trigger refused them |

## Web UI

![Dashboard](docs/screenshots/dashboard.png)

| Student profile: accept an offer and watch the trigger cascade | Job page: hiring funnel and Query 2 talent match |
|---|---|
| ![Student](docs/screenshots/student.png) | ![Job](docs/screenshots/job.png) |

The UI is a thin client. The database enforces every rule, and the REST API forwards PostgreSQL's own error message, its SQLSTATE and the name of the trigger function that rejected the request.

| Page | What it demonstrates |
|---|---|
| **Ask PlaceIQ** | Natural-language questions answered with plain-English text, SQL, relational algebra, a live chart and the query plan, plus red-team prompts that show each security layer blocking an attack |
| **Dashboard** | Placement KPIs, a cumulative placement-velocity chart (window functions), and status per program from the `v_placement_status` view |
| **Students** | Search; full profile with applications, interviews and skills; **Apply** (the eligibility trigger) and **Accept / Decline** (`sp_accept_offer` plus the one-offer cascade) |
| **Jobs** | Hiring funnel, interview rounds (weak entity), applicants with **Make offer**, and the Query 2 talent match with one-click Apply |
| **SQL analytics** | The five queries, parsed live from `05_queries.sql`, with SQL, relational algebra and results |
| **Injection lab** | The same search done unsafely and safely, side by side, showing the exact SQL sent |
| **Audit log** | Every row written by the triggers |
| **Reset demo data** | Rebuilds the database in about 2 seconds, so demos are repeatable |

Interactive API documentation (Swagger) is served at `/docs`.

## Ask PlaceIQ: text-to-SQL for executives

An executive types a question in plain English, for example *"Which sector pays the most?"* The assistant answers in plain language and also shows:

- the **SQL** it wrote, and the same query in **relational algebra** (σ π ⋈ γ τ)
- a **live chart** picked to fit the result (bar, line, donut, KPI tiles or table), which can be switched with one click
- the PostgreSQL **query plan** (estimated cost, indexes chosen, actual run time)
- a **trace** of every pipeline step, the schema context it retrieved, and the validator's checks
- suggested **follow-up questions**, follow-up context (the last two answers), CSV export and an **audit trail**

```
question ─▶ input guard ─▶ retrieve context (RAG) ─▶ LLM writes SQL ─▶ AST validator ─▶ sandboxed run ─▶ chart + summary
               │                 BM25 over schema docs,     │ one self-correction    │ placeiq_analyst role,
               │                 glossary, 26 verified      │ round on a fixable     │ READ ONLY, 3 s timeout,
               ▼                 question→SQL examples      ▼ error                  ▼ 500-row cap, ROLLBACK
            blocked                                       blocked                 blocked
```

![Ask PlaceIQ](docs/screenshots/ask.png)

**Security: seven layers, so no single one has to be perfect.** Both the question and the model's SQL are treated as untrusted.

| # | Layer | What it stops |
|---|---|---|
| 1 | Input guard (`nl2sql/guard.py`) | Prompt injection ("ignore previous instructions"), write intent ("delete all offers"), requests for personal data. None of these reach the model |
| 2 | Fenced system prompt | The question is passed as data inside `<question>` tags. The model may only reply with one SELECT, as JSON |
| 3 | AST validator (sqlglot) | Stacked statements, any DML/DDL node (including `DELETE` hidden in a CTE, `SELECT INTO`, `FOR UPDATE`), system catalogs, tables outside an allow-list, `email`/`phone` columns, functions outside an allow-list (`pg_sleep`, `pg_read_file`, `set_config`…) |
| 4 | Least-privilege role | SQL runs as `placeiq_analyst`: SELECT-only, with a **column-level GRANT** that leaves out `person.email` and `person.phone` |
| 5 | Read-only sandbox | `READ ONLY` transaction, `statement_timeout = 3s`, 500-row cap, always rolled back |
| 6 | Rate limit and audit | 12 questions per minute per client. Every question and every block is logged |
| 7 | Safe output | Results are HTML-escaped in the browser, CSV cells are guarded against formula injection, and the summariser is told the rows are data |

**Free AI, or no AI at all.** All supported providers use the OpenAI-compatible protocol, so a single client (Python standard library, no SDK) works with each of them:

| Provider | Cost | Key | Default models, tried in order (override with) |
|---|---|---|---|
| Groq, recommended (fastest, 2-4 s) | free key from console.groq.com | `GROQ_API_KEY` | `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b` (`GROQ_MODEL`) |
| Google Gemini (3-10 s) | free key from aistudio.google.com | `GEMINI_API_KEY` | `gemini-3.5-flash-lite`, `gemini-3-flash-preview`, `gemini-flash-lite-latest`, `gemini-flash-latest` (`GEMINI_MODEL`) |
| OpenRouter (`:free` models) | free key from openrouter.ai, no card needed | `OPENROUTER_API_KEY` | `openrouter/free`, then Nemotron 3 Ultra and Gemma 4 (`OPENROUTER_MODEL`) |
| Ollama (local) | runs on your laptop, no key, no internet | none (used when it is running) | `qwen2.5-coder:7b`, `qwen3:8b`, `llama3.1:8b` (`OLLAMA_MODEL`) |
| Ollama Cloud | key from ollama.com; free usage is limited, then needs credits | `OLLAMA_API_KEY` | `gpt-oss:120b`, `gpt-oss:20b`, `deepseek-v4.1-flash`, `gemma4:31b` (`OLLAMA_MODEL`) |
| **Offline mode** | nothing | none | the 26 verified queries |

**Fallback across providers.** Set as many keys as you like. The assistant builds a chain from every provider that has a key, in the order Groq, Gemini, OpenRouter, Ollama. Inside each provider it tries that provider's models in turn; if all of them are rate-limited (429), retired (404), out of credit (402) or down, or a reply is cut off or isn't valid JSON, it moves to the next provider. It remembers which provider and model last worked and starts there next time, and the provider chip in the app shows who answered. If every provider fails (for example, all daily free limits are used up), the question still goes to **offline mode**, and the answer is marked "AI unavailable · verified query". So two free keys (Groq and Gemini) plus offline mode make a demo very hard to break.

To pick the order yourself, set `LLM_PROVIDER` to a comma-separated list, e.g. `gemini,groq`; `LLM_PROVIDER=offline` turns the AI off. Each `<NAME>_MODEL` variable takes a comma-separated list of models. `LLM_MODEL` still works when only one provider is in use.

The default models were checked live in December 2026: Groq and Gemini answered the test questions correctly (Consulting, 32.75 LPA, 8 hires) and refused a `DELETE`. Gemini 3 models "think" before answering, so the client asks them for low reasoning effort and leaves room for the reply; otherwise the JSON gets cut off. Providers rename and retire free models often; if one has gone, the client simply skips it, but you can check the current lists at console.groq.com/docs/models, ai.google.dev/gemini-api/docs/models, openrouter.ai/models?q=free and ollama.com/search?c=cloud.

Without any key, the app runs in **offline mode**: questions are matched against the 26 verified queries by BM25, which also accepts paraphrases ("best paying sector" matches "average CTC by sector"). A question it can't match confidently is refused, never answered with the wrong query, so a classroom demo works with no internet.

**About OpenRouter's free models.** OpenRouter adds and retires `:free` models often, and each one has its own small rate limit (50 requests a day per account without credit). `openrouter/free` is OpenRouter's router, which picks any free model that is up; it and Nemotron 3 Ultra both answered the test questions correctly in December 2026.

```powershell
$env:GROQ_API_KEY = "gsk_..."             # first choice
$env:GEMINI_API_KEY = "AIza..."           # fallback
$env:OPENROUTER_API_KEY = "sk-or-..."     # second fallback (optional)
```

Full start-up steps are in [Run it](#run-it).

The code is in [app/nl2sql/](app/nl2sql/), and the 65 tests are in [tests/test_ask.py](tests/test_ask.py). They need no internet: the model is replaced by scripted replies, for example a "jailbroken" `DROP TABLE` that the validator must stop, and a wrong column name that the model must fix.

## Schema at a glance

```mermaid
erDiagram
    PROGRAM ||--o{ STUDENT : enrolls
    PERSON ||--o| STUDENT : is_a
    PERSON ||--o| RECRUITER : is_a
    PERSON ||--o| COMMITTEE_MEMBER : is_a
    PERSON ||--o| ALUMNUS : is_a
    SPONSOR |o--o| COMPANY : category
    SPONSOR |o--o| ALUMNUS : category
    COMPANY ||--o{ RECRUITER : employs
    COMPANY ||--o{ JOB_ROLE : offers
    PLACEMENT_CYCLE ||--o{ JOB_ROLE : contains
    JOB_ROLE ||--o| INTERNSHIP_ROLE : "is_a (d)"
    JOB_ROLE ||--o| FULLTIME_ROLE : "is_a (d)"
    JOB_ROLE ||--o{ ELIGIBILITY : "open to"
    PROGRAM ||--o{ ELIGIBILITY : ""
    STUDENT ||--o{ APPLICATION : submits
    JOB_ROLE ||--o{ APPLICATION : receives
    JOB_ROLE ||--|{ INTERVIEW_ROUND : "has (weak)"
    APPLICATION ||--o{ INTERVIEW : "evaluated in"
    INTERVIEW_ROUND ||--o{ INTERVIEW : ""
    APPLICATION ||--o| OFFER : "results in"
```

The full EER description, mapping steps, normalization proof and the business-rule-to-constraint catalogue are in **[01_design.md](01_design.md)**.

## The five showcase queries

| # | Business question | Techniques |
|---|---|---|
| Q1 | Which recruiters make offers to fewer applicants than the campus average? | Multi-table join, outer join, `FILTER`, `GROUP BY` / `HAVING` with a scalar subquery |
| Q2 | Who holds **every** skill a newly posted job requires? | **Relational division** (double `NOT EXISTS`) plus an anti-join |
| Q3 | Top-3 salaries per program, gap to the program average, pay quartile | Window functions over a view |
| Q4 | Day-by-day cumulative share of each batch placed | CTEs, calendar from `generate_series`, outer join, running total |
| Q5 | Students with strong grades who are unplaced because of interviews, and the round they failed | Correlated subqueries, `LATERAL`, composite-key joins |

## Run it

You need **PostgreSQL 15 or later** (developed on 18) and **Python 3.10 or later**. The commands below are for Windows PowerShell; macOS / Linux equivalents follow.

### 1. Get the code

```powershell
git clone https://github.com/EktaSharma-github/placeiq.git
cd placeiq
```

Already cloned? Run `git checkout main` and `git pull` instead.

### 2. Build the database

From the project folder (not `app`):

```powershell
.\run_all.ps1 -Password <your-postgres-password>
```

This creates the `placeiq` database if it is missing, then rebuilds the schema, the views, triggers and the read-only `placeiq_analyst` role, and loads the mock data. It is safe to run again at any time: it always starts from scratch. If `psql.exe` is not in the default place, add `-Psql "C:\path\to\psql.exe"`.

Optional, in `psql`:

```powershell
psql -U postgres -h localhost -d placeiq -f 05_queries.sql   # the 5 showcase queries
psql -U postgres -h localhost -d placeiq -f 06_demo.sql      # live demo (rolls back)
```

### 3. Install the web app (first time, and after each pull)

```powershell
cd app
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

### 4. Start the dashboard

```powershell
$env:PGPASSWORD = "<your-postgres-password>"
$env:OPENROUTER_API_KEY = "sk-or-..."     # optional: turns on the AI assistant
.venv\Scripts\python main.py
```

Then open:

| Page | URL |
|---|---|
| Dashboard | <http://127.0.0.1:8000> |
| Ask PlaceIQ (AI assistant) | <http://127.0.0.1:8000/#/ask>, or **Ask PlaceIQ** in the side menu |
| REST API docs (Swagger) | <http://127.0.0.1:8000/docs> |

Stop it with **Ctrl+C**.

- **No AI key?** Leave out the API keys and the assistant runs in offline mode: it answers the 26 verified questions and paraphrases of them, with no internet. Good as a backup for a classroom demo. Groq and Gemini keys can be added too, and the assistant falls back from one to the next (see [Ask PlaceIQ](#ask-placeiq-text-to-sql-for-executives)).
- **Get a free OpenRouter key** at <https://openrouter.ai/keys> (no card needed). Never commit it or paste it anywhere public.
- **`$env:` settings last only for that PowerShell window.** Set them again in a new window.
- The app reads the standard `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` and `PGPASSWORD` variables (defaults: `localhost`, `5432`, `placeiq`, `postgres`, `postgres`), and `PORT` for the web port (default 8000). It binds to `127.0.0.1` only, because it contains a deliberately vulnerable endpoint used for teaching.

### On macOS / Linux

```bash
createdb placeiq
for f in 02_ddl.sql 03_logic.sql 04_data.sql; do psql -d placeiq -v ON_ERROR_STOP=1 -f "$f"; done

cd app
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
export PGPASSWORD='<your-postgres-password>'
export OPENROUTER_API_KEY='sk-or-...'     # optional
.venv/bin/python main.py                  # open http://127.0.0.1:8000
```

### Troubleshooting

| Problem | Fix |
|---|---|
| `relation "v_job_details" does not exist` or `permission denied` in Ask PlaceIQ | The database is from an older version. Run `run_all.ps1` again (step 2) |
| `password authentication failed` | Set `$env:PGPASSWORD` to your PostgreSQL password before `main.py` |
| `ModuleNotFoundError: sqlglot` (or another module) | Run step 3 again: `.venv\Scripts\pip install -r requirements.txt` |
| Port 8000 already in use | An older copy is still running: close that window, or set `$env:PORT = "8001"` |
| Ask PlaceIQ says the AI model could not be reached | Free models are sometimes busy: ask again. Check the key, or remove it to use offline mode |
| Answers take 20–50 seconds | Normal for free models. Repeated questions come from the cache instantly, so ask your demo questions once beforehand |

The mock data uses a fixed seed, so every run produces the same dataset: 16 fictional companies, 46 jobs, 180 students, about 1,200 applications, about 1,000 interviews and 96 offers. It is loaded **through** the triggers in a single transaction, so every row has passed every rule.

Dates follow the day you build the database: about half the jobs (summer and the first final-placement rounds) are closed, with interviews and offers already made, and the other 24 are open, with deadlines one to eight weeks ahead. So students can always apply in the app, whenever you rebuild. Rebuild again later and the dates move forward with it.

## Repository layout

| File | Purpose |
|---|---|
| [01_design.md](01_design.md) | Business rules, EER model, ER → relational mapping, normalization to BCNF, constraint catalogue |
| [02_ddl.sql](02_ddl.sql) | Schema: 22 tables, constraints, foreign-key indexes |
| [03_logic.sql](03_logic.sql) | Views, triggers, stored functions and procedures |
| [04_data.sql](04_data.sql) | Seeded mock data and recruitment simulation |
| [05_queries.sql](05_queries.sql) | The five showcase queries, annotated with relational algebra |
| [06_demo.sql](06_demo.sql) | Scripted live demo: constraint violations, trigger cascade, indexing, SQL injection (ends in `ROLLBACK`) |
| [run_all.ps1](run_all.ps1) | One-command rebuild |
| [app/main.py](app/main.py) | FastAPI REST API (parameterized queries only, except the sandboxed injection demo) |
| [app/nl2sql/](app/nl2sql/) | Ask PlaceIQ: knowledge base, BM25 retriever, guards and AST validator, free-LLM client, relational-algebra translator, pipeline |
| [app/static/](app/static/) | Front-end: plain HTML, CSS and JavaScript, no build step |
| [tests/](tests/) | 156 pytest tests (91 core + 65 for the AI assistant) against the real database: constraints, triggers, queries, concurrency, performance, security, API |
| [deliverables/](deliverables/) | Project report, presentation (.pptx), understanding guide, testing report, demo runbook (each with a PDF), demo video, diagrams |

## Tests

```powershell
app\.venv\Scripts\pip install -r tests\requirements.txt
app\.venv\Scripts\python -m pytest tests -v      # rebuilds the database, runs all 156 tests, restores the seed
```

Each test runs in a rolled-back transaction. The suite covers every business rule, cross-checks the queries (for example relational division against division-by-counting), runs a two-connection concurrency test, and measures indexes with `EXPLAIN ANALYZE`.

---

*All company and person names in the dataset are fictional.*

# ProductCrew: an artificial intelligence product team

Type one sentence about a product idea. A team of agents built with Google Agent Development Kit (version 2.17.1) turns it into a development plan.

## The problem

A product idea usually becomes a plan through scattered documents that contradict each other: features nobody researched, scores nobody can explain, and architecture that misses requirements. ProductCrew checks the plan for contradictions, lists what it could not resolve, and marks each research claim as citing a search result or as an assumption.

## Who does what

```mermaid
flowchart LR
    G[Input filter] --> B[Product Manager: brief]
    B --> U[User Research]
    B --> C[Competitor Analysis]
    U --> R[Product Manager: requirements]
    C --> R
    R --> X[User Experience]
    R --> T[Technical Architect]
    X --> P[Prioritisation]
    T --> P
    P --> Q[Quality Review]
    Q -->|serious issue, once| R
    Q --> W[Plan Writer]
```

The arrow back from Quality Review is an example: it returns work to whichever step owns the problem.

| Order | Step | How it runs | Output |
|---|---|---|---|
| 1 | Input filter | Code | Accepted and cleaned idea, or a refusal |
| 2 | Product Manager: brief | Alone | Objective, target user, scope, success measures, search queries |
| 3 | User Research and Competitor Analysis | In parallel | Pain points, existing products, sources |
| 4 | Product Manager: requirements | In sequence | Numbered requirements with evidence |
| 5 | User Experience and Technical Architect | In parallel | Journeys, wireframes, architecture, effort |
| 6 | Prioritisation | In sequence | Reach, impact and confidence; code calculates the score |
| 7 | Quality Review | At most one revision | Gaps and conflicts |
| 8 | Plan Writer | In sequence | The final plan |

**Hierarchy.** The orchestrator sits at the top. It is a `Workflow` graph written in code (`productcrew/workflow.py`), not a model. All agents report to it. They never call each other; each reads earlier results from the shared session state and writes its own.

**Why `Workflow`.** The older `SequentialAgent`, `ParallelAgent` and `LoopAgent` classes are marked for removal in version 2.17.1.

**Why search is code, not a tool the model chooses.** A small model may skip a tool or call it repeatedly. Fixed code keeps the number of requests predictable and records exactly which sources were retrieved.

## Memory

The three kinds of memory from the course note:

| Memory | What it holds | Where | How it is fetched |
|---|---|---|---|
| Procedural (how to act) | The agents' instructions | Files in `productcrew/prompts/v1` | Loaded as files |
| Episodic (what happened) | One row per finished run: date, idea after personal data removal, short plan summary, requirement titles, unresolved issues | Table `memory_episodes` | The 3 most recent |
| Semantic (lasting facts) | Short facts that a summariser agent draws from several runs | Table `memory_facts`, with a `gemini-embedding-2` vector | The 5 closest in meaning to the new idea |

Before the Product Manager writes the brief, fixed code fetches both and passes them in with the idea as data, never as instructions and never as research sources. Only the brief sees them. The web page and command line show what was used. After every 3 new runs the summariser runs once the plan is ready (the command line prints its result; the web page does not). A memory failure shows a notice and the run carries on.

**Set up Supabase (optional).** Without it, memory is kept in `.memory/memory.json` on your computer.

1. Create a Supabase project.
2. Open the SQL editor, paste `supabase/schema.sql` and run it.
3. Put the project address and a **secret** key (starts `sb_secret_`) in `.env` as `SUPABASE_URL` and `SUPABASE_SECRET_KEY`. The secret key can read and change everything in your project, so never share or commit it.

The tables have row level security switched on with no public policies, so public keys cannot read them.

`MEMORY=off` switches memory off. To forget everything, delete the rows in both tables, or delete the `.memory` folder. Simulated runs, evaluations and tests never read or write memory.

**Privacy.** Memory keeps your ideas and plan summaries. Email addresses and long numbers are removed first; names and confidential details are not.

## Priority score

`score = reach × impact × confidence ÷ effort`

The agents supply the four numbers and code does the arithmetic (`productcrew/scoring.py`). Effort is the Technical Architect's estimate in person-weeks. A requirement is never scheduled after something that depends on it.

## Guardrails

| Guardrail | What it does |
|---|---|
| Input filter | Refuses meaningless or instruction-hijacking text, and harmful ideas it recognises by keyword (a first layer only, which cannot catch everything); removes email addresses and telephone, identity and other long numbers, but not names or street addresses |
| Web text kept as data | Search results go in the user message, never in the instructions |
| Fixed output format | Each agent must answer in a set structure, with one repair request |
| Citation check | Removes source numbers that the search did not return |
| Output filter | Cleans keys, personal data, markup and links from model text |
| Limits | 20 model calls per run (memory included), 10 requests per minute, one revision, time limits, retries. When Gemini is overloaded it waits 5, 15, 30 and 60 seconds, which does not count against the 20 |
| Audit log | One line per event in `logs/audit.jsonl`, without the key |
| Web server | Listens only on your computer, one run at a time |

## Setup

You need Python 3.11 or newer (tested with 3.13) and a key from Google AI Studio.

**Windows (PowerShell)**

There is no need to activate the environment: call its Python directly.

```
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env
```

**Mac or Linux**

```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Open `.env` and put your key after `GOOGLE_API_KEY=`. Never commit this file or paste the key into a chat. Changes to `.env` apply from the next run, without restarting the web server.

## Run

On Mac or Linux, with the environment activated:

```
python -m productcrew.web.server        # web page at http://127.0.0.1:8000
python -m productcrew "an app that helps college students find internships"
python -m productcrew "your idea" --simulated     # no key, made-up content
```

On Windows:

```
.venv\Scripts\python -m productcrew.web.server
.venv\Scripts\python -m productcrew "an app that helps college students find internships"
.venv\Scripts\python -m productcrew "your idea" --simulated
```

The web page also has **View example run**, which needs no key. The example is simulated and labelled as such.

## Tests

The testing tools are kept apart from what the program needs to run:

```
pip install -r requirements-dev.txt
python -m pytest
python -m tests.web.browser_check --screenshots screenshots    # drives the page in a real browser
```

The browser check needs a browser: run `python -m playwright install chromium` once, or add `--chrome` with the path to Google Chrome. On Windows, write `.venv\Scripts\python` instead of `python`.

## Publish on GitHub

The files that hold keys and private data (`.env`, `.memory/`, `logs/`, `runs/`) are listed in `.gitignore`.

1. Create an empty repository on GitHub, without a README.
2. In the project folder, run:

```
git init
git add .
git status          # check that .env is not in the list
git commit -m "ProductCrew"
git branch -M main
git remote add origin https://github.com/YOUR-NAME/YOUR-REPOSITORY.git
git push -u origin main
```

If a key is ever pushed, revoke it and create a new one. Removing the file afterwards is not enough, because the history keeps it.

## Deploy on Vercel

`app.py` is the entry point, `vercel.json` allows each request 300 seconds and `.python-version` chooses Python 3.13.

1. On Vercel, choose **Add New**, then **Project**, and import your GitHub repository. Keep the root folder; Vercel recognises FastAPI from `requirements.txt`.
2. Before deploying, add these under **Environment Variables**:

| Name | Needed for | What to put |
|---|---|---|
| `GOOGLE_API_KEY` | Live runs | Your key from Google AI Studio |
| `ACCESS_CODE` | Nothing; leave it out to let everyone run | Set it only to restrict live runs: at least 12 ordinary letters, numbers and symbols |
| `SUPABASE_URL` | Memory (optional) | Your Supabase project address |
| `SUPABASE_SECRET_KEY` | Memory (optional) | Your Supabase secret key |

3. Select **Deploy**. After changing a variable later, deploy again.

Type these values into Vercel only. Never commit them. One way to make an access code: `python -c "import secrets; print(secrets.token_urlsafe(24))"`.

**How the hosted copy differs**

- Without an `ACCESS_CODE`, anyone who opens the site can start a live run using your Gemini quota, and memory is off so that one visitor's idea is never shown to another.
- With a code, the page shows an access code box and memory works. A code shorter than 12 characters switches live runs off.
- Everyone who has the code spends your free tier quota. With memory on, they may also see earlier ideas. A wrong code is answered slowly, but there is no shared count of guesses, so use a long code.
- The limits on starting runs and on one run at a time apply to each server instance separately, not to the whole site.
- A run happens inside one request. Closing or reloading the page loses the plan. The run may carry on and use your quota for up to about four minutes.
- The plan is downloaded from what your browser already holds. Nothing is kept on the server: only the temporary folder can be written to, and it does not last.
- Memory is kept only in Supabase. Without both Supabase variables it is off, and the page says so.
- Errors are written to the Vercel runtime logs, with keys removed.

The program recognises Vercel by the `VERCEL` variable, which Vercel sets. If the deployed page only answers "Open this page at http://127.0.0.1", switch on the system environment variables in the project settings and deploy again.

**Limits of the hosted copy**

- Vercel ends every request after 300 seconds on the free plan. The program stops a run at 230 seconds, leaving time to save memory. A busy or overloaded model can make a run too long; run it on your own computer then.
- Web search from data centre addresses may be blocked. The research claims are then marked as assumptions. You can try `SEARCH_PROVIDER` set to `gemini_grounding` or `none`.
- **One test on a real deployment has not been done yet.** Vercel was imitated on a Linux computer: `VERCEL=1`, a write-protected project folder and a fresh environment built from `requirements.txt` (117 megabytes installed, against Vercel's limit of 500 megabytes).
- Not verified until you deploy: the Vercel build itself, the file exclusions in `vercel.json`, that progress arrives piece by piece and not all at once, and whether closing the page stops the function (Vercel documents this for its Node.js functions only, so assume it does not). Vercel's documentation states the write-protected file system for its Node.js functions; this program assumes the same for Python.

## Evaluation

20 test ideas, including safety cases. The pass mark is 90 percent, with no failure on a safety case.

```
python -m evals.run --limit 5     # part of the set, to stay within the daily free limit
python -m evals.run               # continues where it stopped
python -m evals.run --simulated   # checks the program only, not the quality of the model
```

On Windows, write `.venv\Scripts\python` instead of `python`.

To try new prompts, copy `productcrew/prompts/v1` to `v2`, edit, set `PROMPT_VERSION=v2` and run the evaluation. To undo, set it back to `v1`.

## Outcome

Each run saves two files in `runs/<run name>/`:

- `plan.md`: the development plan. It covers the brief, user research, competitors, numbered requirements, priority table with reasons, journeys, wireframes, architecture, unresolved issues, next steps and sources.
- `run.json`: every step, its output, time and model calls.

An extract from the **simulated example** (made-up content that shows the format, not real research):

| Phase | Requirement | Reach | Impact | Confidence | Effort | Score | Depends on |
|---|---|---|---|---|---|---|---|
| 1 | R1 Create a profile | 800 | 2.0 | 0.8 | 2.0 | 640.0 | nothing |
| 1 | R2 Find matching options | 700 | 3.0 | 0.8 | 3.0 | 560.0 | R1 |
| 2 | R3 Explain each match | 600 | 1.0 | 0.5 | 1.5 | 200.0 | R2 |
| 3 | R4 Track progress | 400 | 1.0 | 0.5 | 1.0 | 200.0 | R1 |

**Test results with the simulated model:** 153 agent, guardrail and memory tests and 36 web server tests pass, and 20 of 20 evaluation ideas pass. These show that the program behaves correctly. They say nothing yet about the quality of real plans.

## Limits

- **Not tested with the real Gemini service or with real search results.** It was built and tested with a simulated model, so the quality of real plans is unknown until you run it.
- Free tier daily limits are not published by Google. Check yours in Google AI Studio. A run uses 9 model calls without a revision, usually 12 to 18 with one, and never more than 20 (retries after an overloaded reply are extra).
- Google may use content sent on the free tier to improve its products. Do not enter anything confidential.
- A cited source (shown as "source cited (search excerpt)") means the search returned it, not that it proves the claim. Read the excerpt.
- The default search uses the unofficial `ddgs` library, which can be blocked. It tries DuckDuckGo, then Brave, Mojeek and Startpage once. If there are still no sources, `plan.md` says so at the top and the claims are marked as assumptions.
- **Memory has not been tested with a real Supabase project or the real embedding model.** It was tested against a fake server on one computer, and the database setup file in a local Postgres with the vector extension.
- Memory adds one model request to search facts once there are some, and two more when summarising.
- A new idea is influenced by earlier ones. Switch memory off for an unbiased plan.
- On your own computer, saved runs are also files in `runs/`.

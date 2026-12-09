# Shared GPU Job Broker

Take-home exercise for the R&D Engineer 4 (Full-stack) position: a service that accepts GPU jobs
from teams, places them on rented nodes, starts and stops nodes to control cost, and reports cost
per team. Python (FastAPI, SQLite) for the service and Angular for the page.

Contents: [Run it](#run-it) · [How I read the brief](#how-i-read-the-brief) ·
[Design](#design) · [Decisions](#decisions) · [The trace](#the-trace) ·
[Replay results](#replay-results) · [API](#api) · [Front end](#front-end) ·
[Assumptions](#assumptions) · [What I cut](#what-i-cut-and-what-i-would-do-next) ·
[Time and AI use](#time-and-ai-use)

## Run it

Needs Python 3.10 or newer (checked on 3.10 and 3.13) and, for the page, Node 22.

```sh
make install   # virtualenv + pip install, npm ci: one to two minutes
make test      # 101 backend tests (3 s) and 39 front-end tests (2 s)
make replay    # the week of trace data under both policies, about a second

make demo      # terminal 1: API on :8000, loaded with the trace up to the middle of the burst
make ui        # terminal 2: the page on http://localhost:4200
```

`make api` starts an empty broker instead of the demo one. The page has buttons that move simulated
time forward; nothing happens in the service until time is moved.

<details>
<summary>The same without make</summary>

```sh
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q
.venv/bin/python -m broker.replay ../data/01a_trace.csv --compare
.venv/bin/uvicorn --factory broker.api:create_app --port 8000     # API docs at /docs

cd ../frontend
npm ci
npx ng test --watch=false
npx ng serve                                                      # http://localhost:4200
```

</details>

## How I read the brief

The four voices pull against each other, so I decided up front which is a rule, which is a target
and which is a number to report.

| Voice | What I did with it |
| --- | --- |
| **Security**: teams must not share a machine | A hard rule. A node belongs to one team from launch to termination, and is never handed to another team even when empty. This is the one opinion where being wrong is not recoverable, and "wipe the disk between teams" is a promise I could not verify. It costs money: one team's empty GPUs cannot be used by another. |
| **ML engineers**: start within 10 minutes | A target that I measure, not a promise. A node takes 4 to 8 minutes to boot, so a job that needs a new node has little slack, and in the trace's burst demand is 2.5 times what ten nodes can hold. Result: the four teams that did not cause the burst start 95-97% of their jobs within 10 minutes. |
| **Finance**: a third of the bill is idle, who is accountable? | Every billed node-second belongs to exactly one team, split into "used" and "idle". The report shows the idle share per team. I also found where idle money really goes, and it is not where the question assumes (see [results](#replay-results)). |
| **Platform team**: do not page us | No manual steps and no state that can drift. The broker re-plans from the database after every change, backs off when the provider refuses, replaces nodes that never boot, and a restart is just reopening the file. `/stats` has the three numbers worth an alert. |

## Design

```
   HTTP API (api.py)            trace replay (replay.py)
            \                      /
         Simulation (simulation.py)        one lock + one DB transaction per command,
          /         |          \           and the loop that moves simulated time
   Broker        FakeProvider   SimClock
 (broker.py)    (provider.py)  (clock.py)
     |   ^
     v   |  plan(jobs, fleet) -> starts, launches
 scheduler.py   pure functions, no I/O            costs.py   cost report in SQL
     ......................................................................
 SQLite (db.py)   broker's tables: jobs, nodes, launch_backoff, meta
                  the simulated world's tables: provider_nodes, sim_outcomes
```

Five ideas hold it together.

1. **All state is in SQLite; nothing important is in memory.** Jobs, nodes, the clock, the backoff
   timers and the fake provider's own nodes are rows. Each command (an API call, a clock step) is
   one transaction. Restart safety is therefore not a feature that had to be built: opening the same
   file is the recovery procedure. `tests/test_restart.py` stops a run in the middle and checks that
   the rest of it is identical to an uninterrupted run.
2. **The broker is a control loop, not a chain of handlers.** After every change it calls
   `reconcile()`: absorb provider events, give up on stuck launches, schedule, reap. The scheduling
   step calls `plan()`, a pure function of the unfinished jobs and the live nodes that returns
   "start these jobs there, launch these node types". It remembers nothing between calls. If a
   launch is refused or a node dies, the next pass simply sees the world as it is and plans again.
3. **Time is simulated and jumps from event to event.** There is no queue of future events to keep
   safe. The next event time is a `MIN()` over rows: the next job end, the next boot or boot failure,
   the next idle or launch deadline, the next backoff retry. A week replays in about half a second.
4. **The simulated world is kept apart from the broker.** How long a job really runs and when a node
   will really be ready live in tables only the simulation reads. The scheduler is given the
   estimate and nothing else, as the brief requires.
5. **Runs are repeatable.** The provider's randomness is a pure function of (seed, launch number)
   and (seed, node type, hour), not a random stream held in memory. The same seed gives the same
   boot times, failed launches and capacity outages on every run, including across a restart.

## Decisions

**Isolation.** `scheduler._best_fit` only considers nodes whose team equals the job's team, and
`Broker._start` repeats the comparison in the `UPDATE` that binds a job to a node, so a planner bug
cannot break the rule silently. A test checks it over the whole replayed week.

**Queue order and fairness.** Each team has its own queue (priority, then age). Between teams, the
team holding the fewest GPUs goes first, and no team may hold more than 8 of the 10 node slots.
In this trace the cap does nearly all the work: it keeps two slots out of reach of a bursting team.
The ordering only matters when a slot frees up while several teams wait. I chose 8 from the replay
(table below): lower caps slow the bursting team and also hurt `speech`, the heaviest legitimate
user; no cap lets `vision`'s burst lock `platform` out for over an hour.

**What priority means.** It orders a team's own jobs and nothing else. It does not preempt running
jobs: nothing is checkpointed, so preemption throws away paid GPU time, and estimates are too weak
to pick a cheap victim. It does not let a team jump ahead of another team: `nlp` marks 71% of its
jobs `high`, so a global priority queue would mostly reward that habit.

**Which node type to launch.** The largest type that the team's other unfinished jobs could fill
beside the new job, and otherwise the smallest type that fits. A lone 1-GPU job gets a `gpu-s`. A
team with eight small jobs in flight gets a `gpu-l`. The scarce resource is node slots (10), not
GPUs, and the naive rule (smallest node that fits) let the first jobs of the burst use up all of a
team's slots on 1-GPU nodes; the median `vision` job then waited five hours. The price of the rule
is half-empty nodes when the bet on continued demand is wrong; see the results.

**Idle reaper.** A node with no running job for 5 minutes is terminated (`BROKER_IDLE_MINUTES`).
Five is about one boot time: holding an idle node for longer than it takes to boot a new one costs
more than relaunching. In the replay longer timeouts cost more and did not shorten waits. One
refinement: a node is never reaped inside its 10-minute minimum charge, because that time is
already paid for and keeping the node is a free chance to reuse it.

**When the provider fails.**
- *Capacity refused.* That node type is put on exponential backoff (1, 2, 4, 8, then 15 minutes)
  and the plan is redone without it. Jobs that fit on existing nodes keep starting. The scheduler
  may fall back to a smaller type that still fits, never to a larger one.
- *Launch never becomes ready.* The broker gives up after 9 minutes instead of waiting for the
  provider's 15-minute failure report. A healthy node is ready within 8, the 10-minute minimum is
  owed either way, and the replacement starts 6 minutes sooner.

**Cost attribution.** Because a node only ever serves one team, its whole bill goes to that team.
"Used" is the GPU time the team's jobs ran, at the node's price per GPU. "Idle" is everything else
on its nodes: boot, empty GPUs, the wait before reaping, the minimum charge, launches that failed.
The team whose demand caused a node pays for all of it, so idle spend lands with whoever can change
it by batching work or sizing jobs differently. `GPU-hours` is requested GPUs times hours run, as
the brief defines it. A test checks that the report's total always equals the provider's invoice.

**Idempotent submit.** The client sends an `Idempotency-Key` header. The same key from the same
team returns the original job with 200 instead of 201. The same key with different values is a 409,
because silently returning a job that is not the one described would hide a client bug. A unique
index on (team, key) backs this up.

**Lifecycle.** `queued → running → succeeded | failed | cancelled`. Cancel works on queued and
running jobs, is safe to repeat, and is a 409 on a finished job. A running job ends when
`POST /jobs/{id}/complete` is called or, failing that, when the simulated clock reaches its
estimate (API jobs) or its `actual_minutes` (trace jobs).

**One deliberate weakness.** Reservations on booting nodes are recomputed on every pass rather than
stored. That is what makes the loop self-healing, but a job that is earlier in queue order can take
the room on a node that was launched for another job, which then needs its own. In the replay 13 of
179 nodes booted and never ran anything, under 0.5% of the bill.

## The trace

`data/01a_trace.csv` has 494 rows. What I found and what I did about it:

| Problem | Handling |
| --- | --- |
| 15 timestamps carry `+01:00` or `-07:00` instead of `Z` | Converted to UTC. 14 of the 15 then land among their neighbours in the file (the other is one of the out-of-order rows), which tells me the offsets are real and should not be ignored. |
| Rows are not in time order | Sorted by UTC time before replay. |
| 13 rows are exact copies of another row; a 14th is the same once its `+01:00` time is converted | Treated as client retries. The replay sends every row with a key derived from its contents, so duplicates are merged by the same idempotency code path the API uses. Some of the eight in the burst could be genuine twins; I preferred under-counting eight small jobs to double-running the six outside the burst, which are clearly retries. |
| One row asks for 3 GPUs, one for 16 | Rejected, exactly as the API would reject them, and listed in the replay output. 16 cannot fit on any node. I did not round 3 up to 4: that would bill a team for a GPU it did not ask for. |
| Estimates are unreliable: only 49% of jobs finish within ±20% of the estimate, `speech` always says 60 minutes, one job runs 48 times its estimate | The scheduler does not use the estimate for any decision. It is stored and shown, nothing more. |
| 30 of 31 failed jobs fail within five minutes | No action, but it is why the reaper never kills a node inside its paid minimum: the next attempt often arrives within it. |
| One burst: 158 one-GPU `vision` jobs in eight minutes, peaking at 198 GPUs of demand against a ceiling of 80 | This is what the sizing rule and the per-team cap are for. |

That leaves 478 jobs and 2,092 GPU-hours.

## Replay results

`make replay`, provider seed 7. Waits are minutes from submission to start; percentiles are
nearest-rank. "≤10 min" is the share of jobs that started within ten minutes.

**My policy: fair order, at most 8 nodes per team**

| team | jobs | p50 | p90 | p95 | max | ≤10 min | GPU-hours | used $ | idle $ | total $ |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| forecast | 63 | 0.0 | 7.7 | 8.0 | 14.6 | 97% | 166.8 | 181.60 | 123.76 | 305.37 |
| nlp | 80 | 4.1 | 7.5 | 8.0 | 14.6 | 96% | 365.6 | 391.49 | 286.35 | 677.83 |
| platform | 24 | 0.0 | 7.3 | 7.4 | 14.2 | 96% | 192.8 | 216.74 | 179.82 | 396.55 |
| speech | 56 | 5.8 | 7.9 | 13.8 | 15.5 | 95% | 985.6 | 1050.05 | 96.50 | 1146.54 |
| vision | 255 | 8.0 | 69.8 | 79.5 | 89.6 | 50% | 381.4 | 410.78 | 262.47 | 673.25 |
| **all** | 478 | 5.8 | 63.8 | 70.0 | 89.6 | 72% | 2092.4 | 2250.65 | 948.90 | **3199.55** |

**The alternative: one global queue (priority, then age), no per-team cap**

| team | jobs | p50 | p90 | p95 | max | ≤10 min | GPU-hours | used $ | idle $ | total $ |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| forecast | 63 | 0.0 | 7.7 | 9.4 | 23.5 | 95% | 166.8 | 181.60 | 116.38 | 297.98 |
| nlp | 80 | 4.2 | 7.1 | 7.9 | 14.6 | 98% | 365.6 | 390.19 | 249.45 | 639.64 |
| platform | 24 | 0.3 | 39.0 | 65.0 | 66.0 | 83% | 192.8 | 216.74 | 179.91 | 396.65 |
| speech | 56 | 5.7 | 8.0 | 14.8 | 36.7 | 91% | 985.6 | 1050.05 | 96.80 | 1146.85 |
| vision | 255 | 8.4 | 64.0 | 66.0 | 68.8 | 50% | 381.4 | 410.78 | 258.75 | 669.53 |
| **all** | 478 | 5.7 | 59.9 | 65.0 | 68.8 | 71% | 2092.4 | 2249.36 | 901.29 | **3150.65** |

What I take from this:

- **The two policies cost the same** (within 2%) and start the same share of jobs on time. They
  differ in who waits. Under the global queue `vision`'s burst takes every slot it can get, and
  `platform`, which did nothing unusual, has a p95 wait of 65 minutes. Under my policy `platform`'s
  p95 is 7.4 minutes and `vision`'s own p95 goes from 66 to 80. The team that caused the burst pays
  for it with 14 minutes; the bystander gets an hour back. Four other seeds give the same picture.
- **The 10-minute target is met for everyone except during the burst.** Half of `vision`'s jobs are
  the burst itself. 158 GPUs of 30-minute work cannot start within 10 minutes on a ceiling of 80 GPUs
  whatever the policy. Outside it the median wait is one boot time or zero.
- **Idle is 30% of the bill, and it is not idle nodes.** Boot time is 3.3% and the wait before
  reaping is 2.5%. The rest is empty GPUs on nodes that are running something: `nlp`'s and
  `vision`'s `gpu-l` nodes average under 60% full, and a 2-GPU job has to sit on a 4-GPU node
  because the provider sells nothing smaller that fits. So the answer to Finance is that tuning the
  reaper is nearly exhausted, and the money is in sizing and in the isolation rule. (These three
  percentages come from a one-off query during development, not from the CLI.)
- **`speech` is the efficient team** (8% idle) because its jobs fill whole nodes. `platform` is the
  least (45%) because most of its jobs are 2-GPU jobs on 4-GPU nodes, one of them for 46 hours.

Why the cap is 8 and the idle timeout 5 (`--team-cap`, `--idle-minutes`):

| nodes per team | all p95 | ≤10 min | vision p95 | speech p95 | platform p95 | total $ |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 5 | 142.3 | 64% | 153.0 | 35.8 | 14.5 | 3152.77 |
| 6 | 108.7 | 67% | 121.1 | 15.5 | 8.0 | 3160.67 |
| **8** | 70.0 | 72% | 79.5 | 13.8 | 7.4 | 3199.55 |
| 10 (no cap) | 66.0 | 71% | 68.7 | 14.8 | 39.6 | 3148.34 |

| idle timeout | all p95 | ≤10 min | idle $ | total $ |
| ---: | ---: | ---: | ---: | ---: |
| 2 min | 70.0 | 71% | 918.55 | 3168.77 |
| **5 min** | 70.0 | 72% | 948.90 | 3199.55 |
| 10 min | 70.3 | 72% | 1030.78 | 3282.88 |
| 20 min | 103.8 | 67% | 1062.85 | 3317.13 |

A long timeout is worse on both counts: idle nodes of one team hold slots another team is waiting
for. Two minutes is slightly cheaper again; I kept five as the less twitchy value.

On node sizing, the rule I started with (smallest node that fits) cost about 8% less than the final
one but left `vision` with a p95 wait near ten hours. Those experiments are described in the commit
that changed the rule.

## API

Interactive docs are at `http://localhost:8000/docs`. Times are ISO 8601 in UTC.

| Call | Purpose | Notes |
| --- | --- | --- |
| `POST /jobs` | Submit a job | Body `{team, gpus, estimated_minutes, priority}`. Optional `Idempotency-Key` header. 201 created, 200 same key again, 409 key reused for a different job, 422 invalid. |
| `GET /jobs/{id}` | One job | 404 if unknown. |
| `GET /jobs` | List jobs | `status` (repeatable; `status=queued` is the queue), `team`, `order=oldest\|newest`, `limit` (default 50, max 500), `offset`. Returns `{items, total}`. |
| `POST /jobs/{id}/cancel` | Cancel | Queued or running. Repeatable. 409 if the job already finished. |
| `POST /jobs/{id}/complete` | Report completion | Body `{outcome: "succeeded" \| "failed"}`. 409 unless the job is running. |
| `GET /nodes` | Live nodes | `include_terminated=true` adds the ones already given back. |
| `GET /costs` | Cost per team | `from`, `to` bound the window `[from, to)`; both optional. |
| `GET /stats` | Operational summary | Jobs by status, longest current wait, node types in backoff. |
| `GET /clock`, `POST /clock/advance` | Simulated time | Body `{seconds}`. Time moves only through this call. |
| `GET /healthz` | Liveness | |

```sh
curl -X POST localhost:8000/jobs -H 'Content-Type: application/json' \
     -H 'Idempotency-Key: 6f1c' -d '{"team":"vision","gpus":4,"estimated_minutes":90,"priority":"high"}'
curl -X POST localhost:8000/clock/advance -H 'Content-Type: application/json' -d '{"seconds":600}'
curl 'localhost:8000/jobs?status=queued&limit=20'
curl 'localhost:8000/costs?from=2025-03-03T00:00:00Z&to=2025-03-04T00:00:00Z'
```

## Front end

One Angular 22 page (standalone components, signals, zoneless): summary tiles, the job list with
queued / running / finished tabs, live nodes with a square per GPU, cost per team with a selectable
window, a submit form, and buttons that move simulated time.

- **Data flow.** `DashboardStore` merges three triggers (a 2-second poll, a refresh after any
  action, a change of tab, page or cost window) into one RxJS stream and exposes the result as
  signals. `switchMap` drops a reload that is still in flight when a newer one starts, so a slow
  response cannot overwrite a newer one. Errors are caught inside the stream: the page keeps the
  last good data, says the API is unreachable, and carries on polling.
- **Large lists.** Paging is done by the server (`limit`, `offset`, `total`), 15 rows at a time. The
  page never holds the whole queue.
- **Idempotency in the form.** The form holds one key per intended job. A double click, or a retry
  after a failed request, sends the same key; the key changes once the job exists or the values are
  edited.
- **Components.** Only `App` knows the store. The panels take inputs and emit outputs, which is what
  keeps their tests short.
- **Polling, not WebSockets.** State only changes when someone moves the clock or submits, and a
  2-second poll of four small queries is cheap. I would switch to server-sent events if there were
  many viewers.

`make ui` proxies `/api` to the broker on port 8000, so there is no CORS configuration.

## Assumptions

- A job runs on one node and cannot be moved once started. Nothing is checkpointed.
- A team is whatever name the request carries. There is no authentication; in a real service the
  team would come from the caller's token, not from the body.
- The limit of 10 nodes counts nodes that are booting, including ones that will never be ready.
- A failed launch is billed until the provider reports it (15 minutes) or until we terminate it.
- Capacity outages are per node type. I chose a 5% chance per type per hour of a 10 to 30 minute
  outage; the brief gives no numbers.
- Cost in a window is accrued over the time a node is billed. A node given back before its
  10-minute minimum is charged up to the 10-minute mark.
- The service starts its simulated clock at 2025-03-03T00:00:00Z, the Monday of the trace.
- One process owns the database. SQLite and a process-wide lock are enough for that.

## What I cut, and what I would do next

In the order I would do them:

1. **Interruptible nodes.** Not built. At 35% of the price they are the largest saving available:
   low-priority jobs are 22% of all GPU-hours. What I would build: low-priority jobs go to
   interruptible nodes; on the two-minute notice the node takes no new jobs; when it is taken back,
   its jobs return to the queue at their original position and the retry is pinned to an on-demand
   node, so no job is hit twice. That last rule matters: the longest low-priority job in the trace
   runs 46 hours and would almost never finish on a node with a 5% hourly chance of being reclaimed.
   It needs a per-attempt run record so GPU-hours stay correct, which is why I did not squeeze it in.
2. **A slot for a locked-out team.** The cap guarantees that one team cannot take more than eight
   slots. It does not help a third team when the other two slots are also taken: I saw this by
   submitting a `platform` job into the demo snapshot, where it waits until a node is given back.
   Fix: when a team that holds nothing is blocked on the fleet limit, stop refilling the emptiest
   node of the team that holds the most, and hand its slot over when it drains.
3. **Smarter sizing.** Half-empty nodes are 24% of the bill. Options: prefer two small nodes to one
   medium while slots are plentiful, and store reservations on booting nodes so a node is not
   launched and then left unused.
4. **Aging inside a team's queue**, so a team's own low-priority jobs cannot wait forever behind
   its high ones.
5. **Production concerns.** Reconcile against the real provider at start-up (terminate nodes we do
   not know, mark missing ones lost); Postgres and a single scheduler leader for more than one
   instance; authentication; metrics and alerts on the `/stats` numbers; CI; a container image.

## Time and AI use

- One sitting on 2026-12-09, from about 17:25 to 19:35 IST: roughly 2 hours 10 minutes, almost all
  of it with an AI tool doing the typing.
- **AI use.** I built this with Claude Code (Anthropic's Claude). It profiled the trace, wrote the
  code and the tests, ran the sizing and fairness experiments, proposed the design decisions above,
  and drafted this README. The commit messages carry its co-author line.
- **My part.** _To be completed before submitting: what I reviewed, changed and can vouch for, and
  any further hours spent reading the code._

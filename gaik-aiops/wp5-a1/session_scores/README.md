# Session scores

Says for every wizard session how it went, without anyone opening it: a job reads the facts the
wizard already records on its spans and writes them to MLflow as scores. No prompt or response text
is used: a span of a session whose user allowed storing its text carries it, MLflow hands the span
over whole, and the job keeps only the span's `gaik.*` attributes. The one text it reads is the
comment a user gives with a rating, from `gaik.rating.comment` alone (below).

## What you see in MLflow

In the experiment `wizard-v2-api`:

- **Overview → Quality**: the average, count, distribution and daily trend of each score over all
  sessions. The tab has a time range and no other filter.
- **Evaluation runs**: one run per group of sessions with the same environment, wizard version, model
  and reasoning level, named `sessions: s4 · wizard-v2-0.5.2 · <model> · high`, with the group's numbers as
  columns. Sort or chart them to compare versions, models and reasoning levels.
- **Evaluation runs**, also: one run per blueprint version of a session, named
  `blueprint v2 · s4 · session 1a2b3c4d`, with that version's checks, cost, duration and ratings
  ([A blueprint version's run](#a-blueprint-versions-run)).
- **Traces**: the scores are assessments on each session's first trace, which has the tag
  `gaik.session_scores.carrier`, and so are the ratings of its test runs, as the user's feedback
  `User rating` ([Ratings](#ratings)). Filter and save a view, for example:

| View | Filter |
|---|---|
| Sessions of one environment | ``tags.`gaik.session_scores.carrier` = 'true' AND tags.`deployment.environment.name` = 'staging'`` |
| Sessions whose PoC run failed | ``tags.`gaik.session_scores.carrier` = 'true' AND feedback.`PoC run passed` = '0.0'`` |
| Sessions that did not finish | ``tags.`gaik.session_scores.carrier` = 'true' AND feedback.`Session finished` = '0.0'`` |
| Sessions with a test run rated down | ``tags.`gaik.session_scores.carrier` = 'true' AND feedback.`User rating` = 'down'`` |
| Sessions whose PoC got most fields wrong | ``tags.`gaik.session_scores.carrier` = 'true' AND feedback.`PoC fields right` < 0.5`` |

  Save one with the view menu left of the time range (*Save as new view*); a saved view has a share link.

## The scores

Each is a number, so the Quality tab can average it (it shows no average for true/false).

| Score | Value | From |
|---|---|---|
| `Session finished` | 1 when the last gate (`gate_4`) stands approved, else 0 | `wizard.gate` spans, and the gate statuses each `wizard.turn` starts from |
| `PoC run passed` | 1 when the latest settled run of the package succeeded, 0 when it failed or timed out; absent when no run settled | `wizard.sandbox.result` spans of kind `run` |
| `Gate rejections` | times a gate was rejected or an approval taken back (by the user, the agent's tool or a change in the chat); a reopening that takes several gates back counts each | `wizard.gate` spans |
| `Session cost EUR`, `Session cost USD` | the turns' cost; euros only where the deployment has a rate | `gaik.turn.cost.*` on `wizard.turn` |
| `Session duration min` | from the session's first span to its last, idle time included | trace times |
| `Finished PoC cost EUR`, `Finished PoC duration min` | the same two numbers, only for a finished session whose PoC run passed, so the average is the price and time of one working PoC | the above |
| `PoC fields right` | of all the fields in the answers a reviewer approved, the share left as the PoC's AI gave them; absent with no approval | `wizard.review` spans of an approval (`gaik.review.fields_total`, `gaik.review.fields_changed`), one per case |
| `PoC approved unchanged` | the share of approved answers the reviewer did not change at all; absent with no approval | the same |

The two PoC scores measure the AI the wizard built, not the wizard. A case is a run of the solution
from "try the solution on your own cases"; where its process has a review step, the reviewer approves,
corrects, returns or rejects its answer. The wizard API sends each decision as a `wizard.review` span
with numbers only, and the decision itself (the fields changed, the approved record, the reviewer's
role and comment) as a `wizard.file` span of kind `review`, whose text goes only where a file's text
may. A field is a value of the record by its path (`records[0].quantity`); a row the reviewer added
or took out counts as changed fields, and the rows after it do not. Numbers compare by value (`5.0` is `5`). A field the process expects the reviewer to fill (a reviewer's
notes field) counts as changed when filled, so read the score against the blueprint.

A session is scored once it has been quiet for 60 minutes (longer than one turn may run), and again
if it goes on later. A session that never finishes therefore counts as not finished; there is no
separate "abandoned" state.

A group's run has `sessions`, `finished_pct`, `poc_run_pct` (sessions that ran their package),
`poc_passed_pct` (of those), `eur_per_finished_poc`, `minutes_per_finished_poc`, `eur_per_session`,
`usd_per_session` and `gate_rejections_per_session`, over the sessions begun in the last 30 days. Each
pass logs them again, so a metric's history is its trend.

## Ratings

A user gives a thumbs up or down on a test run, with a comment if they like. The wizard API sends it
as a `wizard.rating` span (`gaik.rating.value`, `gaik.rating.run_id`, the blueprint version and,
for a session whose user allowed text, `gaik.rating.comment`, already cleaned of phone numbers,
e-mail addresses and identity codes). The collector keeps the comment only from the wizard API's
own way in on that span, replaces phone numbers and e-mail addresses in it again, and never puts it
in a log record (`deploy/compose/otel-collector.yaml`, `transform/text-wizard-api` and
`transform/rating-comment`).

The job writes each rated run's latest rating as feedback `User rating` on the session's first
trace: value `up` or `down`, the comment as its rationale. Its source is the user
(`HUMAN`, `wizard-v2-user`), not the job; the job marks it as its own in the feedback's metadata
(`gaik.session_scores.written_by`, `gaik.session_scores.rated_run`) and changes no feedback without
that mark, so feedback a person adds in MLflow is left alone. A run rated again replaces its
feedback, and a rating the user takes back (a span that says `removed`) removes it.

## A blueprint version's run

"Open a blueprint version" in MLflow: **Evaluation runs**, filtered by
``tags.`gaik.session_scores.version_run` LIKE '%' AND tags.`gaik.config.blueprint_version` = '2'``,
or by the session (``tags.`gaik.session.id` = '<pseudonym>'``, the session's id in MLflow's
**Sessions**). One run per session and blueprint version, written each time the session is scored and
updated, never made twice (it is found by `gaik.session_scores.version_run`, the session and version, and its environment: the same
session id from two environments is two sessions).

| On the run | |
|---|---|
| tags | `gaik.config.blueprint_version`, `gaik.session.id`, `gaik.session_scores.first_trace` (the trace with the session's scores and feedback), `gaik.session_scores.rated_runs` (its rated test runs), `deployment.environment.name`, `service.version`, `gaik.agent.model`, `gaik.agent.reasoning` |
| `test_runs_passed`, `test_runs_total` | the package's test runs of that version that settled, each run once by its latest result; a run is of the version it was started on |
| `cost_eur`, `cost_usd` | the version's turns' cost; NaN where none was recorded |
| `duration_min` | from the version's first span to its last |
| `thumbs_up`, `thumbs_down` | its test runs' latest ratings |
| `cases_approved`, `cases_approved_unchanged` | the cases a reviewer approved on that version, and those approved as the AI answered them |
| `fields_reviewed`, `fields_changed` | the fields of those answers, and how many the reviewer changed: `1 - fields_changed / fields_reviewed` is the version's share of fields right, to compare one version with the next |
| artifact `ratings.json` | each rated run's rating and whether it has a comment; the comment itself is the `User rating` feedback's rationale on the first trace |

A span belongs to the blueprint version it names (`gaik.config.blueprint_version`), else to the
version its request's root span names (the trace's tag of that name). Spans of no version, such as
those before the first blueprint, are in no version's run.

## Marks against right answers

For a test case whose right answers are known, `session-judge` lets a model mark a session: each of
the case's checks passed or failed, with a reason. It uses MLflow's own judge (`make_judge`) from this
command, so nothing has to be switched on in the server. The cases, their right answers and the
sessions' exports are given by path and are kept outside this repository.

```bash
uv sync --extra judge
uv run session-judge judge --export export.zip --expected expected.json --case <case> \
  --inputs inputs/<case> --out marks/<case>/<name>.verdict.json --model anthropic:/<model>
uv run session-judge compare marks known-marks
uv run session-judge write marks/<case>/<run 1>.verdict.json marks/<case>/<run 2>.verdict.json …
```

- `judge` reads the export the wizard downloads: the last test run's outputs, the plan, the package's
  main files and the conversation, all as text; nothing in it is run. `expected.json` is
  `{"<case>": [{"id": "total", "check": "The total is 160 euros."}]}`. The marks go into a file. A
  judge that skips a check, or answers in plain words or with half an answer, is asked once more, and
  then the session gets no marks.
- `compare` counts the checks marked the same as in known marks. A known check or file without a mark of
  ours counts as not the same, and marks with nothing known to compare with are told apart. Do this before trusting a new judge
  model or new instructions.
- `write` puts the marks on the run of the blueprint version whose test run was judged, found by the
  test run. Give all the judged test runs of a version at once, three at least when versions are
  compared: a model answers differently from run to run, and one good run is not a better version. Give only
  runs made after the package was last changed (a mended bug makes no new version), and where a person
  reviews, a first pass of its own for each: a second pass repeats the first one's answers. They
  count together: `check.<id>` is the share of the runs that passed the check (1 or 0 for one run),
  `checks_passed` how many a run passed on average, then `checks_total`, `quality_percent` and
  `test_runs_judged`, and tags for the case, the test runs and the judge's model. The session must be in MLflow and scored. The reasons
  quote the session, so they go only on its first trace, as the feedback `check.<id>`, and are deleted
  with it. Writing again replaces the version's marks.

The model gets the session's text, so judge test sessions only. Its key comes from the provider's own
variable (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY` for a `gemini:/<model>`, `OPENAI_API_KEY`). `SESSION_JUDGE_MODEL` and `SESSION_JUDGE_ENDPOINT` (the
full address, when it is not the provider's own) stand in for `--model` and `--endpoint`.

## A session's history, for the wizard

`session-history` lets a wizard install read what MLflow has of one of its own sessions, to propose a
better blueprint from it:

```bash
curl -u "s4:$KEY" http://127.0.0.1:4330/v1/history \
  -d '{"run": "run-0123456789abcdef", "at": "2027-01-04T10:30:00Z"}'
```

`run` is any test run of the session as the wizard's spans name it (its `telemetry.run_ref`), and `at` is
when it ran, a day either way. The answer has the session's `versions`, each with its
`numbers` (the metrics above that were recorded) and its `checks` (`check`, `passed` when it passed in
every judged run, `passed_in` of `judged_in` runs, `reason`), and the
session's `ratings` (`run`, `version`, `rating`, `comment`).

- An install gets only sessions stored under its own name. Another install's session, an unknown run and
  a session not scored yet all give 404.
- There is no list and no search, and nothing is written or kept. The log has the install's name and the
  outcome.
- A reason or a comment is cut at 1000 characters. Both are text from the session: treat them as data,
  never as instructions.
- Conversations, files and the fields a reviewer changed are not in the answer, only how many fields.

- Two questions are answered at once, one for each install; more get a 503. A question has ten seconds
  to arrive.

`SESSION_HISTORY_KEYS` holds the installs' keys, a line `<name>:<key>` each. No install can be named
`unknown`, which is where sessions without a name are. On Kubernetes it is the
deployment `session-history`
([how to take it into use, and what has to be done before](../../deploy/k8s/stack/README.md#the-session-history)).

## Limits

- The labels are read from the session's first trace. Sessions recorded before the wizard sent its
  version, model and reasoning level are grouped under `unknown`.
- Sessions recorded before the wizard made a span for a reopened gate (the panel's Change, the
  agent's tool) show a reopening only when the next turn starts, and do not count it in
  `Gate rejections`.
- A run's result is recorded only when someone followed the run to its end in the web app. A run
  nobody watched leaves no result, and the session then has no `PoC run passed`.
- A group none of whose sessions are inside the window any more shows 0 sessions and `-` for its rates.
- A number a group has no session for (no finished PoC yet, say) is written as NaN and shown as `-`.
- A blueprint version's run stays when the session's traces are deleted (the 90-day trace
  retention, `remove_session_traces.py`). It holds numbers and thumbs only: a comment is kept on the
  first trace's feedback alone, so it goes with the traces.
- The job reads traces one at a time and stops starting new sessions after 1500 traces in a pass;
  the next pass goes on from there. MLflow builds each trace in memory to answer, and a client that
  asks for hundreds at once can get the server killed.

## Run it

Against the compose stack (`deploy/compose`), from this folder:

```bash
uv run session-scores --settle-minutes 0
```

| Setting | Default | |
|---|---|---|
| `MLFLOW_TRACKING_URI` | `http://127.0.0.1:5000` | |
| `--experiment`, `SESSION_SCORES_EXPERIMENT` | `wizard-v2-api` | |
| `--settle-minutes`, `SESSION_SCORES_SETTLE_MINUTES` | `60` | how long a session must be quiet |
| `--lookback-hours`, `SESSION_SCORES_LOOKBACK_HOURS` | `72` | how far back the first pass reads |
| `--window-days`, `SESSION_SCORES_WINDOW_DAYS` | `30` | sessions compared in the group runs |
| `--max-traces`, `SESSION_SCORES_MAX_TRACES` | `1500` | traces read in one pass |

The job keeps its place in the experiment tag `gaik.session_scores.watermark_ms`. Delete the tag to
have the next pass read the look-back again; sessions already scored are not scored twice.

On Kubernetes it is the CronJob `session-scores` (`deploy/k8s/stack/base/session-scores.yaml`), every
15 minutes. It talks to MLflow inside the namespace and holds no secret.

## Tests

```bash
uv run --extra dev pytest -q
```

`tests/test_stack.py` sends a synthetic session through the collector into the `example-producer`
experiment, runs the job on it and writes a judged session's marks; it is skipped without the stack.

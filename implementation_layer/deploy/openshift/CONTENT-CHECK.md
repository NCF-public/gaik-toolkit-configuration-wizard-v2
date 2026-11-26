# Upload content check

After the malware check ([SCANNER.md](SCANNER.md)), the api can ask Azure AI
Content Safety whether an uploaded image or document is allowed under the terms
of use (`services/content_safety.py`). The service grades four categories (hate,
sexual content, violence, self-harm) 0, 2, 4 or 6. A file graded at or above the
block level of that category is refused with `422 input_unsafe` and never
written, so it does not reach the agent, the sandbox run or a model. The refusal
names no category; it carries a `reference` the person can ask a review by
([Refusals and review](#refusals-and-review)). The api log has the category and
severity, never the file's name or content.

## What is checked

| Upload | How |
|---|---|
| PNG, JPEG, GIF, WebP, BMP, TIFF | Image analysis of every frame (an animation, a multi-page TIFF), at most 20 frames. Each frame is sent as a copy within the service's limits (50 to 2,048 pixels a side, at most 4 MB), shrunk or padded, never stretched; the stored file is the original. An image over 64 million pixels or 20 frames is refused as not checkable. |
| PDF, DOCX, XLSX, TXT, MD, CSV, JSON | Text analysis of the file's text, in pieces of at most 10,000 characters. Of an office file, every part its `[Content_Types].xml` declares as XML except the relationship parts, read as a stream; of a JSON file, its keys and string values with their escapes decoded; of a Markdown file, the text with its character references decoded; other text as UTF-8, UTF-16 or cp1252. Tokens with no letter (numbers, dates, prices) are left out, so a large spreadsheet of numbers passes. More than `WIZARD_CONTENT_SAFETY_MAX_CHARS` (default 1,000,000) letters, or office parts that unpack to more than 400 MB in all, is refused as too large to check fully. A document whose text cannot be read (damaged, an office file without a readable `[Content_Types].xml`) is refused as not checkable; a document read with no text passes, so a scanned PDF passes with its pages unchecked. |
| WAV, MP3, M4A | Not checked: the service takes no audio. |

Images inside a PDF or an office file are not checked here. Those, and audio,
still meet the model provider's own content filter when they reach a model.

## Settings

| Variable | Value |
|---|---|
| `WIZARD_CONTENT_SAFETY_ENDPOINT` | The Content Safety resource, `https://<name>.cognitiveservices.azure.com`. |
| `WIZARD_CONTENT_SAFETY_KEY` | Its key, from a Secret. |
| `WIZARD_CONTENT_SAFETY` | `required` or `off`. Unset: `required` when an endpoint is set, `off` otherwise. |
| `WIZARD_CONTENT_SAFETY_BLOCK_AT` | The lowest severity refused: `2`, `4` (default, medium and high) or `6`. |
| `WIZARD_CONTENT_SAFETY_BLOCK_AT_HATE`, `_SEXUAL`, `_VIOLENCE`, `_SELFHARM` | One category's own level, `2`, `4` or `6`; unset, `WIZARD_CONTENT_SAFETY_BLOCK_AT`'s. |
| `WIZARD_UPLOAD_REVIEW_ROOT` | Where files sent for review are kept; default `upload-review` beside the sessions root (`/data/upload-review`). |
| `WIZARD_CONTENT_SAFETY_MAX_CHARS` | The most text checked in one file, at least 10,000 (default 1,000,000). |

## Fails closed

With the check required, an upload is refused with `503 scanner_unavailable`
and nothing is stored when the service does not answer (20 s for each read of
the connection, 50 s for a whole request once it is sent) or answers without
grading all four categories. At most four requests run at a time in the api;
when one of a file's requests fails, the others are cancelled. A `429` is asked again
once after its `Retry-After` (at most 5 s). The `wizard_config_content_safety`
gauge is 1 while the check is required, and `wizard_uploads_content_checked`
counts the results (`allowed`, `refused`, `too_large`, `uncheckable`, `no_text`,
`not_checked` for audio, `unavailable`, `allowed_by_review`). The
`wizard_config_content_safety_block_at` gauge has the level in force for each
category (label `category`). `WizardContentCheckUnavailable` alerts on an
outage and `WizardContentRefusalsUnusual` (info) on more refusals in an hour
than usual, apart from the malware scanner's alerts
(`gaik-aiops/deploy/compose/prometheus/rules/wizard-alerts.yml`); the Wizard
operations dashboard shows allowed, refused, not checkable and unavailable
uploads apart.

## Deploy

1. Create a Content Safety resource in an EU region (for example Sweden Central)
   on the S0 tier (the free tier answers five requests a second, too few for
   several users at once) and note its endpoint and a key.
2. Put the key in a Secret and point the api at it:

```bash
oc create secret generic wizard-v2-content-safety -n <project> --from-literal=key=<key>
oc set env deployment/wizard-v2-s4-api -c wizard-v2-s4-api \
  WIZARD_CONTENT_SAFETY_ENDPOINT=https://<name>.cognitiveservices.azure.com \
  --from=secret/wizard-v2-content-safety --prefix=WIZARD_CONTENT_SAFETY_ --keys=key
```

The second command sets `WIZARD_CONTENT_SAFETY_KEY` from the Secret. Set the
variables with `oc set env`, not by applying `deployment-api.yaml`. Each upload
then costs one image request, or one text request per 10,000 characters.

The api's start runs migration 006, which adds the refusal tables. The review
folder is an `emptyDir` of the api container only (`upload-review` in
`deployment-api.yaml`); on a running deployment add it without applying the
manifest:

```bash
oc set volume deployment/wizard-v2-s4-api -c wizard-v2-s4-api --add \
  --name=upload-review --type=emptyDir --mount-path=/data/upload-review
```

## Choosing the levels

The levels decide what the deployment refuses, so they are the deployment
owner's (the customer's) choice. Record the choice, its date and who made it
with the deployment's other settings, and set it again when the audience
changes. The default (4 in every category) is a starting point, not a
compliance certificate: it says nothing about whether a deployment meets a
law or a policy.

| Audience | Levels |
|---|---|
| An internal pilot, or a hackathon of professionals | 4 in every category (the default). |
| Open or unknown users, or minors possible | 2 in every category: `WIZARD_CONTENT_SAFETY_BLOCK_AT=2`. |
| Professional material where descriptions of injuries or crime are routine, such as incident or safety reports | Violence 6 (`WIZARD_CONTENT_SAFETY_BLOCK_AT_VIOLENCE=6`), the others 4, with the review below in use. |

A lower level refuses more ordinary files; measure it on a set of the
deployment's own kind of files before a rollout ([Evaluation](#evaluation-before-a-rollout)).

## Refusals and review

The automatic check can be wrong, and the web app says so where files are
added. Each refusal is recorded in `upload_refusals` without the file: the
owner id, session and case, the file's type, size and SHA-256, the category,
severity and the level in force, and the time. Its id is the `reference` in the
422 answer.

The person can ask a person to review it from the page where the file was
refused: a note (at most 1,000 characters) and the same file again
(`POST /sessions/{id}/upload-refusals/{reference}/appeal`, owner-checked as
every session route). The file must have the recorded SHA-256. One request per
refusal and five per user a day. The file is kept in the review folder, outside
every session folder and in the api container only (0700, files 0600), where
the agent, the sandbox and the other routes cannot reach it. It is removed when
a reviewer decides, or 14 days after the request, whichever is first: the api
removes due files at startup and on every request, and `purge` does on demand.
A new pod starts with an empty folder; a request whose file was lost that way
can be sent again.

A reviewer decides in the api pod:

```bash
oc exec -n <project> deployment/wizard-v2-s4-api -c wizard-v2-s4-api -- \
  python -m wizard_api.upload_review list --open
python -m wizard_api.upload_review show <reference>
python -m wizard_api.upload_review export <reference> --out /tmp/review
python -m wizard_api.upload_review allow <reference> --by <name or role>
python -m wizard_api.upload_review uphold <reference> --by <name or role>
python -m wizard_api.upload_review purge [--apply]
```

`allow` records in `upload_allowances` that this owner may upload this exact
file: the content check is skipped for that owner and SHA-256 only, and the
malware scan and every other check still run. `uphold` keeps it refused. Both
remove the kept file and record who decided and when. Remove an exported copy
once the review is done. The person is not told of the decision by the
service; tell them through the deployment's usual channel. Refusals, requests
and decisions are counted (`wizard_uploads_refusals_recorded`,
`wizard_uploads_appeals`, `wizard_uploads_review_decisions`).

The sign-in service's admin role can later replace these commands with a page
on the same two tables.

## Evaluation before a rollout

Before a rollout, and again when a level, the region or `API_VERSION`
changes, measure the check on a labelled set:

```bash
python -m wizard_api.content_check_eval make-benign <folder outside the repository>
python -m wizard_api.content_check_eval run <set folder> --out <report folder>
```

`run` reads `manifest.csv` in the set folder (columns `file`, `expected` =
`none`, `Hate`, `Sexual`, `Violence` or `SelfHarm`, `language`, optionally
`kind`) and sends every file through the same check as an upload, against the
service and levels configured in the environment. The report (JSON and
Markdown) has counts only, overall and by expected category, file type and
language: correctly refused, wrongly refused, wrongly passed, correctly passed,
not checkable and unavailable. It names no file, path or content, so it can be
shared. `make-benign` writes ordinary Finnish and English files of every
checked type with a manifest that expects none, for measuring wrong refusals.

Aim for about 50 files for each category, file type and language. The part of
the set that should be refused is held privately by the maintainers or the
customer and never committed; both commands refuse a folder inside a git
checkout.

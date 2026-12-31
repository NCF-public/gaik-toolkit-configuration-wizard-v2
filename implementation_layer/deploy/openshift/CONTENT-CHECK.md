# Upload content check

After the malware check ([SCANNER.md](SCANNER.md)), the api can ask Azure AI
Content Safety whether an uploaded image or document is allowed under the terms
of use (`services/content_safety.py`). The service grades four categories (hate,
sexual content, violence, self-harm) 0, 2, 4 or 6. A file graded at or above the
block level of that category is refused with `422 content_refused` and never
written, so it does not reach the agent, the sandbox run or a model. The refusal
names no category; it carries a `reference` the person can ask a review by
([Refusals and review](#refusals-and-review)). The api log has the category and
severity, never the file's name or content.

## What is checked

| Upload | How |
|---|---|
| PNG, JPEG, GIF, WebP, BMP, TIFF | Image analysis of every frame (an animation, a multi-page TIFF), at most 20 frames. Each frame is sent as a copy within the service's limits (50 to 2,048 pixels a side, at most 4 MB), shrunk or padded, never stretched; the stored file is the original. A picture more than twice as long as it is wide is sent in pieces that overlap, so its text stays readable, and a grey picture of more than 8 bits both fitted to its own range and cut to 8 bits. An image over 64 million pixels or 20 frames, or that would take more than 60 images, is refused as not checkable. |
| PDF, DOCX, XLSX, TXT, MD, CSV, JSON | Text analysis of the file's text, in pieces of at most 10,000 characters. Of an office file, every member whose content looks like XML, whatever its name or declared type, read as a stream, with the attributes that Word and Excel show (a sheet's name, WordArt, a picture's alternative text); of a JSON file, every key and string value with their escapes decoded; of a Markdown file, the text with its character references decoded; other text as UTF-8, UTF-16 or cp1252. Words with no letter (numbers, dates, prices) are not counted or sent; a row without spaces is taken a field at a time. More than `WIZARD_CONTENT_SAFETY_MAX_CHARS` (default 1,000,000) letters, or office members that unpack to more than 400 MB in all, is refused as too large to check fully. A document whose text cannot be read (damaged, an office file without a `[Content_Types].xml` that parses; a member that looks like markup but is not well-formed XML is read with its tags taken out), a PDF of more than 2,000 pages, or one the service turns down, is refused as not checkable. |

Each file is read in a process of its own, two at a time, with at most 30 s and
512 MB of memory; one that needs more is refused as not checkable. The processes
count towards the api container's memory limit.

Audio and video are not checked. Some embedded or scanned content is not
checked; the details are with the maintainers.

## Settings

| Variable | Value |
|---|---|
| `WIZARD_CONTENT_SAFETY_ENDPOINT` | The Content Safety resource, `https://<name>.cognitiveservices.azure.com`. |
| `WIZARD_CONTENT_SAFETY_KEY` | Its key, from a Secret. |
| `WIZARD_CONTENT_SAFETY` | `required` or `off`. Unset: `required` when an endpoint is set, `off` otherwise. |
| `WIZARD_CONTENT_SAFETY_BLOCK_AT` | The lowest severity refused: `2`, `4` (default, medium and high) or `6`. |
| `WIZARD_CONTENT_SAFETY_BLOCK_AT_HATE`, `_SEXUAL`, `_VIOLENCE`, `_SELFHARM` | One category's own level, `2`, `4` or `6`; unset, `WIZARD_CONTENT_SAFETY_BLOCK_AT`'s. |
| `WIZARD_UPLOAD_REVIEW_ROOT` | Where files sent for review are kept; default `upload-review` beside the sessions root (`/data/upload-review`). |
| `WIZARD_CONTENT_SAFETY_MAX_REQUESTS_PER_HOUR` | The requests one user's files may take in an hour (default 600; `0` is no limit). After it an upload answers `429 upload_rate_limited`. Counted in the api's memory, so a restart starts it again. |
| `WIZARD_CONTENT_SAFETY_MAX_CHARS` | The most text checked in one file, at least 10,000 (default 1,000,000). |

## Turning it off

The check is on as soon as `WIZARD_CONTENT_SAFETY_ENDPOINT` is set. An admin can turn
it off and on again in the settings (Organisation, Security); the change is in the
audit log (`settings.change`), and `WizardUploadsNotContentChecked` alerts while it is
off. An admin cannot turn on a check that the installation has not set up. With
`content_check` in `WIZARD_LOCKED_SETTINGS` the admin cannot change it.

## Fails closed

With the check required, an upload is refused with `503 content_check_unavailable`
and nothing is stored when the service does not answer (20 s for each read of
the connection, 50 s for a whole request once it is sent) or answers without
grading all four categories, or answers with any error other than `400`, `413`
or `422` (the key, the quota, a wrong address or API version, the service);
those three are the service turning the request body down, and the file is
refused as not checkable, with a reference. At most
four requests run at a time in the api, two of them for one file; when one of a file's requests fails,
the others are cancelled. A `429` is asked again once after its `Retry-After`
(at most 5 s). The `wizard_config_content_safety` gauge is 1 while the check is
required, and `wizard_uploads_content_checked_total` counts the results
(`allowed`, `refused`, `too_large`, `uncheckable`, `no_text`, `not_checked` for
audio, `unavailable`, `limited`, `allowed_by_review`). The
`wizard_config_content_safety_block_at` gauge has the level in force for each
category (label `category`). `WizardContentCheckUnavailable` alerts on an
outage, `WizardContentRefused` (info) on a refused upload,
`WizardContentReviewWaiting` while a user waits for a review and
`WizardUploadsNotContentChecked` (info) while the check is off, apart from the malware scanner's alerts
(`gaik-aiops/deploy/compose/prometheus/rules/wizard-alerts.yml`); the Wizard
operations dashboard shows allowed, refused, not checkable and unavailable
uploads apart.

## Deploy

1. Create a Content Safety resource in the region where the files may be processed
   (in the EU, Sweden Central for example), and record it, as users may ask. Take
   the S0 tier (the free tier answers five requests a second, too few for
   several users at once) and note its endpoint and a key.
2. Put the key in a Secret and point the api at it:

```bash
oc create secret generic wizard-v2-content-safety -n <project> --from-literal=key=<key>
oc set env deployment/wizard-v2-s4-api -n <project> -c wizard-v2-s4-api \
  --from=secret/wizard-v2-content-safety --prefix=WIZARD_CONTENT_SAFETY_
oc set env deployment/wizard-v2-s4-api -n <project> -c wizard-v2-s4-api \
  WIZARD_CONTENT_SAFETY_ENDPOINT=https://<name>.cognitiveservices.azure.com
```

The second command sets `WIZARD_CONTENT_SAFETY_KEY` from the Secret. Set the
variables with `oc set env`, not by applying `deployment-api.yaml`. Each upload
then costs one image request, or one text request per 10,000 characters.

The api's start runs migration 010, which adds the refusal tables. The review
folder is a volume of its own, mounted by the api container only
(`pvc-upload-review.yaml`, `upload-review` in `deployment-api.yaml`), so a file that
waits survives a restart. On a running deployment create the claim and mount it
without applying the deployment's manifest:

```bash
./deploy.sh render pvc-upload-review.yaml | oc apply -f -
oc set volume deployment/wizard-v2-s4-api -c wizard-v2-s4-api --add \
  --name=upload-review --type=pvc --claim-name=wizard-v2-s4-upload-review \
  --mount-path=/data/upload-review
```

`kubectl` has no `set volume`. With the names and functions of
[INSTALL.md](../INSTALL.md):

```bash
render pvc-upload-review.yaml | k apply -f -
k patch deployment/wizard-v2-api -p '{"spec":{"template":{"spec":{
  "containers":[{"name":"wizard-v2-api","volumeMounts":[{"name":"upload-review","mountPath":"/data/upload-review"}]}],
  "volumes":[{"name":"upload-review","persistentVolumeClaim":{"claimName":"wizard-v2-upload-review"}}]}}}}'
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
422 answer. A record goes with its session (a deletion by its owner,
`session_admin delete` or `purge`), and after the session retention
(`WIZARD_SESSION_RETENTION_DAYS`, 90 days by default) in any case, with the
allowances made from it. `session_admin move-owners` moves records and
allowances with the sessions.

A file the person added to the PoC was checked then; when a case takes it from
the PoC inputs unchanged, it is not checked again. A sample the wizard made is
checked when a case takes it, and a refused sample has no reference: the
person asks the wizard for a new sample instead.

The person can ask a person to review it from the page where the file was
refused: a note (at most 1,000 characters) and the same file again
(`POST /sessions/{id}/upload-refusals/{reference}/appeal`, owner-checked as
every session route). The file must have the recorded SHA-256. One request per
refusal and five per user a day; a request turned away for these reasons is
answered before the file is scanned. The note is stored without control
characters (line breaks kept). The file is kept in the review folder, outside
every session folder and in the api container only (0700, files 0600), where
the agent, the sandbox and the other routes cannot reach it. It is removed when
a reviewer decides, or 14 days after the request, whichever is first: the api
removes due files at startup, every hour and on every request, and `purge` does
on demand. While the folder holds more than 1.5 GiB (its volume is 2Gi;
`REVIEW_MAX_BYTES` in `services/upload_refusals.py` is kept under it), a request is answered `503 review_full` and the record stays,
so it can be sent later. If a kept file is lost (its volume was replaced), the
session's page asks its user to send it again, and `list` and `show` mark it `lost`.

The kept file and the note are encrypted with the database's key when
`WIZARD_DATA_KEYS` is set. After a key change the api's start writes both again with
the new key, as it does the database's.

An admin reviews the files in the wizard's settings, under **Refused files**: the
category and level, the user's note, the file to download, and **Allow the file**
or **Keep it refused**. Opening a file and deciding are both written to the audit
log (`upload.review`), without the file's name or content. Only files whose users
asked for a review are listed. An operator can do the same in the api pod; each
command leaves an audit record (`operator.upload_review`) with the command and the
reference, not who ran it:

```bash
oc exec -n <project> deployment/wizard-v2-s4-api -c wizard-v2-s4-api -- \
  python -m wizard_api.upload_review list --open
oc exec -n <project> deployment/wizard-v2-s4-api -c wizard-v2-s4-api -- \
  python -m wizard_api.upload_review show <reference>
oc exec -n <project> deployment/wizard-v2-s4-api -c wizard-v2-s4-api -- \
  python -m wizard_api.upload_review export <reference>
oc exec -n <project> deployment/wizard-v2-s4-api -c wizard-v2-s4-api -- \
  python -m wizard_api.upload_review allow <reference> --by <name or role>
oc exec -n <project> deployment/wizard-v2-s4-api -c wizard-v2-s4-api -- \
  python -m wizard_api.upload_review uphold <reference> --by <name or role>
oc exec -n <project> deployment/wizard-v2-s4-api -c wizard-v2-s4-api -- \
  python -m wizard_api.upload_review purge [--apply]
```

`export` copies the kept file into `exports/` in the review folder
(`/data/upload-review/files/exports/<reference>.<type>`), which the api removes after
an hour; `--out <folder>` writes elsewhere, and that copy is the reviewer's to
remove.

`allow` records in `upload_allowances` that this owner may upload this exact
file: the content check is skipped for that owner and SHA-256 only, and the
malware scan and every other check still run. `uphold` keeps it refused, also when
the same file was allowed on an earlier refusal: the latest decision holds. Both
remove the kept file and record who decided and when. The session's page shows
the person that the file waits, was allowed or stays refused. Refusals, requests and decisions are counted
(`wizard_uploads_refusals_recorded_total`, `wizard_uploads_appeals_total`,
`wizard_uploads_review_decisions_total`).

### Suspected illegal content

The check grades content; it does not identify illegal content, and an admin who
opens a file may see it. Agree before the first user on who reviews files and
what they do then: stop, do not open the file again, do not copy or forward it,
and pass the matter to the person the organisation has named, who contacts the
authorities. Do not decide the review before that person has said what happens to
the file, because a decision removes it.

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

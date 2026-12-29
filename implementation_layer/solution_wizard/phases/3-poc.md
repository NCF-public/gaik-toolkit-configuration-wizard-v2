# Solution Wizard instructions, phase 10: the proof of concept

Part of the wizard's instructions. SKILL.md comes first: its rules hold in this phase
too, and its table "Where each phase's instructions are" says when to read this file.

## Phase 10: Proof-of-Concept Scaffolding 

Run the PoC scaffolder. It validates the blueprint, generates the complete `poc/` folder,
and writes all deterministic files (requirements, schema, eval script, run_poc.py for
common patterns):

```bash
python scripts/scaffold_poc.py --blueprint <output_dir>/use_case.blueprint.json
```

**Test material: ask for a real sample first.** The PoC is tested on at least one real sample
input of the kind it will process. Ask the user for one in the reply that presents the package
(the handoff message below), and wait for it before you judge a run:

- In the wizard's web app, the PoC tab has a test data step ("Testiaineisto" in Finnish) where
  the user adds the file with "Add file" ("Lisää tiedosto"). The test run starts by itself once
  they have added a file of their own; `poc/sample_input/.uploaded` names the files they added.
- Elsewhere (Claude Code), ask them to put the file in `poc/sample_input/`.

Only when the user has no sample, **ask for permission** to generate synthetic test data, and
write it only after a yes. Synthetic data uses invented organisations and people only, never a
real customer's names or details, and covers the target output: each field the PoC should find,
with a value of the right kind, in a format the PoC reads. Write it to `poc/sample_input/` and
record the choice as an assumption ("Tested on synthetic data; no real sample was available").
In the web app the files show as the wizard's example, and the user starts the run with "Run the
test" ("Aja testi"). `scaffold_poc.py --synthetic` writes only a placeholder page for
document/RAG cases: it shows that the package runs, not what it extracts.

Audio cannot be synthesised. For an audio use case ask for a recording; if the user has none,
offer a short script with invented people and details that they can read aloud and record.

**The test run uses every test file.** When the user gives several samples of the same kind
(three invoices, two orders), each one is a case of its own: the package reads them all
(`"multiple": true` for that input on a page) and writes one result per input, never only
the first file or the first row of a list. Take the files from
`find_inputs(sample_dir, ".pdf", ...)` in the package's `input_bundle.py`, never from a
listing of `sample_input/` of your own: it gives the user's own files when they added any
(so the wizard's example does not run as a case beside them) and leaves out the bundle
file, `review_decision.json` and its template; `<m>` below is the number of files it
returns. Near its end the run prints
`INPUTS: processed <n> of <m>` and, for each file, the result file it led to or why it was
skipped. A run that processed fewer inputs than it was given has not passed, whatever its
exit code.
A file of questions or rows counts as processed only when at least one of them
got a result; the run prints `ERROR on <file>:<n>: <why>` for each that did not.

**Every file the user should see lies directly in `output/`.** The result files, the export
and the file that stands in for another system (`output/simulated_crm.json`) have no folder
of their own: the test page lists and shows only the files directly in `output/`, so a record
saved in `output/crm/` looks like nothing was saved.

**A list the user supplies is used whole.** When a step chooses from a reference list (a
routing list, a catalogue, a price list, a policy table), the run reads the list from the
file and gives the model every column of every row, never only the names it returns: a column
such as `typical_requests` or `description` is the user's own rule for choosing. Do not write
your own description of a category or a code into the schema or the prompt, and do not copy
the list's values there: the list changes, and your wording would overrule it. An input line
matched to a row takes its code, name and unit from that row, in every output. Two limits:
- **Personal data** that does not help the choice (a contact's name, email, phone or address
  in a routing list) is left out of what the model gets; the code adds it to the result from
  the chosen row when the output needs it. Say in the README which columns are left out.
- **A long list** (more than about 200 rows) is first narrowed in code: search the input's
  words, codes and names in every column, and give the model the rows that match best, at most
  200, each with its columns. The log says `LIST <file>: <n> of <m> rows given`, and an input
  no row matches becomes a question for the person, never a guess. Never cut the list at its
  first rows.

**What was open stays on the record after it is settled.** The first result is made from the
input alone, and each gap, conflict and request the solution cannot meet is raised there as a
question, also when a file in the same run answers it (a customer's reply, agreed details, a
clarification). Where the solution has a review step, such an answer is a proposal: the item
still waits in `pending_review.json` with its question, the answer's value as the proposed one
and the file it came from, and the reviewer's decision settles it. Without a review step the
answer is applied in the same run. Either way the final record keeps a `resolved_issues`
list: the question, the value as first given, the value now, and what settled it. Such a file
is never a case of its own; tell it from the inputs by what it contains, not only by its name.

**A summary keeps the identifiers.** A summary the solution writes names the numbers,
amounts, dates and names the matter is about (the invoice number, the sum), as written in
the input, and calls a customer or a person by name, never only by a code from a list; say so
in the field's description.

This holds for a package you wire yourself (`template_wired=False`). A package whose
`run_poc.py` is fixed (`template_wired=True`) prints no `INPUTS:` line: leave its
`run_poc.py` as generated, with two exceptions: the review step below, and an agreed
requirement the fixed run cannot meet (the user requires every test file in one run, or
Phase 11 finds something `not met` that only a change to it mends). Once you have changed
a fixed `run_poc.py`, the package is one you wire yourself from then on, and every rule
here for such a package holds for it: the files come from `find_inputs`, every one of them is processed in one run, and the run prints the
`INPUTS:` line. The fixed RAG package indexes every document in `sample_input/`
in one run, so all of them are tested together. The fixed audio and document packages,
left as generated, read one file a run: with several samples, each is tested in a run of
its own (`python poc/run_poc.py --input <file>`; in the wizard's web app, a run with that
file alone in the test data step), and a sample no run has read is `not tested` in
Phase 11's check, never passed.

A run that fails or gives a wrong result is fixed and run again in Phase 11.

**A human review step is built one fixed way.** When the workflow has a `human_review` step,
or a step where the solution asks a person something before it goes on (a confirmation, a
correction, a choice between conflicting values), the package you wire builds it as two
passes with these file names, and no other way:

1. **First pass, no decision yet.** The run does the steps before the review, then writes
   `output/pending_review.json` and stops:
   `{"review_step": "<step id>", "package": "<digest>", "items": [{"item": "<input file or record id>",
   "input_sha256": "<hash of the input file>", "proposed":
   {"<field>": <value>}, "questions": ["..."], "conflicts": ["..."]}]}`. Every question the
   person must answer and every conflict the run found is listed there: the run never
   answers its own question. Where the schema has `reviewer_notes`, the code empties it before
   `proposed` is written, whatever the extraction put there. `package` is `package_digest(poc_dir)` from the package's `input_bundle.py`: a
   SHA-256 over every file of the package that decides a run (not `README*`, hidden files,
   `ui/`, `sample_input/`, `output/`, `__pycache__/` or the schema model and the
   `schemas/*.hash` a run saves), so a
   decision can be told from one made for an earlier version, whichever file changed. Call
   it; do not write a digest of your own. Call it, and `load_decision`, first in the run,
   before the schema is loaded or anything is written, and use that value in both files. A
   run never writes the package's own files (`schemas/output_schema.py`, the requirements
   JSON): each run starts from a fresh copy, so a file it rewrites makes every decision stale. `input_sha256` is `file_sha256(path)` of the input
   file the item came from, so a decision can be told from one made on another version of
   that file. It also writes
   `output/review_decision.template.json`, the same `package` and items, each with its `input_sha256`, `proposed` values, `questions` and `conflicts`, and with `"decision": ""`, `"corrections": {}` and
   `"answers": {}` for the person to fill in. It prints `PENDING REVIEW: <n> item(s)` and exits 0. No step after the review
   has run for a pending item: no export, no record to another system, no report marked
   approved. When the blueprint sends only some inputs to the review, an input that needs
   none goes to its end in this pass and its outputs are written. In either pass an output
   that covers several inputs together leaves out the pending and the rejected items and
   names the pending ones. When no input needs the review, the run is complete in this one
   pass: every output is written, and no `pending_review.json`, template or
   `PENDING REVIEW` line.
2. **The decision** comes as `review_decision.json`:
   `{"package": "<digest>", "items": [{"item": "<same id>",
   "input_sha256": "<hash of the input file>", "proposed": {"<field>": <value>},
   "questions": [...], "conflicts": [...],
   "decision": "approve" | "correct" | "reject",
   "corrections": {"<field>": <value>}, "answers": {"<question>": "<answer>"},
   "comment": ""}]}`. It is the template with the decisions filled in: `package` and each
   `input_sha256`, `proposed`, `questions` and `conflicts` (what the person looked at) stay
   as the template gave them, whoever writes the file. A decision written without them is stale by the rule in
   step 3, so start from `output/review_decision.template.json` of the latest run, also when
   you write the user's decision from the chat for them.
   **Write a decision from the chat as the person gave it, item by item.** First look for
   required fields of the output schema that an item leaves empty. Such an item is not
   approved by "approve" or "take the values as they are": leave its `"decision": ""`, write
   the other items, and ask for the value in one question, also when you know or can find it.
   Name the field, offer a value you found as a suggestion with its source, and say that
   "not available" is an answer. Their reply is then the correction or the answer, and you
   write the item's decision from it. The run is not started again before that.
   For an item with every required field, "approve" and "take the values as they are" are
   `approve` with empty `corrections` and `answers`. `correct` is only for a change the person
   asked for, and `corrections` and `answers` hold only what they said, never a value you
   worked out, found in an input or think they meant. A test decision they permitted
   (Phase 11.2) is yours to fill in, and its `comment` says so.
   **Never change the package in the reply in which you save a decision, nor between that
   and the end of the second pass**: any change makes the decision stale, and the person has to
   decide again. Settings of a step the solution does not use, and other tidying, wait until the
   second pass is done. When a fault would stop the second pass, or give a wrong result, mend
   the package first and do not save the decision: tell the person what you changed and that a
   first pass runs again. Step 3 says what of their decision then still counts.
   A correction names a field of the output schema; a value inside a list or a nested
   object is named by its path (`lines[1].quantity`, counting from 0). The run reads it from `sample_input/review_decision.json` or from
   `--decision <path>`. With a page, add it to the `inputs` of `ui/solution.json` as
   `"reference": true`, so it goes beside the files. The input loaders never take this file
   for a case input.
3. **Second pass, decision given.** Read the decision with
   `load_decision(sample_dir, poc_dir, args.decision)` from `input_bundle.py`: it returns the
   decision, or `None` when there is none (a first pass). A decision whose `package` is not the digest of the
   package as it is now was made for an earlier version: `load_decision` prints
   `STALE DECISION: made for an earlier version of the package`, leaves it unread and
   returns `None`, so the run makes a first pass. So after you change the package, the next run shows the change, and the
   old `review_decision.json` in `sample_input/` no longer counts; tell them so. When the
   person had already decided, they decide again only on what changed: do not make them
   start over, and never copy the old file as it is. When any change since the
   version they decided on touched the output
   schema or a step after the review (an export, a record saved to another system, a rule
   that decides what an approval leads to), or you cannot tell, nothing is carried over: every item is decided
   again, on a package that now does something else with an approval. Otherwise, after the
   new first pass, say what changed in the package, show the decisions you would carry over and ask; on the user's yes,
   write `review_decision.json` again from the new template, and carry over
   the earlier `decision`, `corrections`, `answers` and `comment` only for an item whose
   `proposed` values, `questions`, `conflicts` and `input_sha256` are the same in the new
   template as in the earlier decision (they decided on these very values and questions).
   An earlier entry that lacks `proposed`, `questions`, `conflicts` or `input_sha256`
   cannot be compared and is never carried over, and neither is a test decision you wrote
   yourself (its `comment` says `TEST DECISION`): it was never the person's. Every item that changed or cannot be
   compared keeps `"decision": ""`. Tell them
   which decisions you carried over, which items need a new decision and why, and that a
   new run is needed. Without their yes, write nothing: they decide on the new template. Each run works in a new folder, and a model does not
   give the same answer twice, so the second pass takes each item's record from the
   `proposed` values in the decision file and does not make it anew: the person's decision
   is on the values they saw. An item whose entry has no `proposed` stays pending, and so
   does one whose input file no longer has the `input_sha256` of its entry
   (`item_is_stale(entry, path)`; a file replaced
   under the same name is a new input: the run prints `STALE ITEM: <item>` and makes that
   item's record anew for a new decision). For each
   item: `approve` goes on along the approved branch; `correct` writes every correction and answer into the record first and then goes
   on as approved; `reject` follows the rejected branch of the blueprint and exports
   nothing. An item listed in the decision file needed the review and still does: this
   pass never decides that anew. With an empty or unknown `decision` it stays pending:
   the file being there is never an approval. An input with no entry goes by the blueprint's
   rule: when it needs the review it stays pending, and when it needs none it runs to its
   end again, so the new folder holds every result. A record saved to another system is
   keyed by the item id and its `input_sha256`, never by a value the run extracted, so a
   later pass replaces it and never adds a second one; what cannot be replaced (a sent
   message) is only written to a file in the PoC. A correction that names a field or a path the
   output schema does not have stops the run with an error that names it; a field the
   schema has and the record left empty can be filled in. What the person says that fits no
   other field goes into `reviewer_notes` where the schema has it, never only into `comment`,
   which no output shows. A value the solution works out from other fields (a status, a total)
   is worked out again in code after the corrections, never by a new model call, except a field the person corrected: that one
   keeps the person's value. Then the steps after the review
   run, and every output the blueprint names is written (each of
   `technical_spec.output_types`, and a file that stands in for each integration target).
   `approve` on an item whose record lacks a required field does not go through: the
   item stays pending with a question that names the field. The person can settle that
   question by saying that the value is not available: the answer `"not available"` in
   `answers` leaves the field empty (this one answer is never written into the record, also
   with `correct`) and no longer holds the item back, and the
   record's `resolved_issues` says it. A report a person reads shows the field as "not
   available": make the PDF from a copy of the record with those words in the field, never the
   result JSON, which the page shows as it is. The question says that this answer is
   possible. Only the person gives it, or a test decision
   they permitted (Phase 11.2), never the run, and a field a later step cannot do
   without (an amount to pay, the record's own number) does not take it. A PDF made after the decision gets
   `reviewed=True` in `write_pdf_report`, so that it does not say that nobody has checked it:
   only when every record in it was approved or corrected by the person, never for a
   `TEST DECISION`. The run prints
   `REVIEW APPLIED: <a> approved, <c> corrected, <r> rejected, <p> pending`. While anything
   is pending (a file added after the decision, a stale item, an empty decision), the run
   writes `output/pending_review.json` again for those items only, and the template again
   with every item: the ones already decided with their decision, corrections and answers
   as given, the pending ones with `"decision": ""`. So the person has something to decide
   the pending ones from, and saving the filled-in template as `review_decision.json`
   loses no decision already made. In the `INPUTS:` line an input whose item is
   pending or rejected counts as processed. `load_decision` reads the file as `utf-8-sig`, so one saved
   with a byte order mark is still a decision.

Say in the README which two commands make the two passes. Say in the handoff message too
what the first run can look like: when an input needs the reviewer, the run ends without
an error and waits; that input is not saved or exported yet, and the test is done only
after a second run with the decision. When only some inputs go to the review, an input
that needs no review gets its result in the first run. Tell the user what to do when something waits: fill in the template or
give the decision in the chat, then make the second pass (the README's second command;
in the wizard's web app "Run the test again"). In the wizard's web app, ask them also to
write to you when a run has ended, since a finished run does not reach you by itself.

A package whose `run_poc.py` is fixed (`template_wired=True`) has no review step as
generated. When the workflow has one, add it to that `run_poc.py` before the handoff
message, the two passes above and nothing else, and treat the package as one you wire
yourself from then on (above). The review step is those two passes or it is not there: a
file of your own that only flags an input for the person (a `<name>_review.json`, a
`needs_review` field in the result) while the run goes on to write the final result is not
a review step, so never write one in its place, in a new package or when you mend one in
Phase 11. In the fixed RAG package the documents stay one index, read as generated, and
never become cases of their own: a review item there is one question with its answer.
Its `item` is the question's file and line (`questions.txt:2`), or its number where the
questions were piped or given with `--query`. Its `input_sha256` is one SHA-256 over the
`file_sha256` of every indexed document, in the order of their sorted names, and then the
question's text, so that a decision is stale once a document or the question has changed:
compare that hash yourself where the two passes call `item_is_stale`, which hashes one
file. The `INPUTS:` line counts the documents indexed. Generating `run_poc.py` again (the scaffolder, after a blueprint change in
Phase 11) writes the fixed file anew without the step: add it again before the next run.
If the step cannot be added, tell the user so in the handoff message, and report the
review as `not tested` in Phase 11's check.

**After the scaffolder runs, check its output:**

1. If `pattern` is `audio_to_structured`, `document_to_structured`, or `rag` (template_wired=True):
   - The `run_poc.py` is fully generated. Your job is to write the `prompts/extraction_requirements.md`
     content (for non-RAG patterns) and the use-case-specific `README.md` prose.
   - Read the scaffolder's generated `poc/prompts/extraction_requirements.md` -- it was auto-generated
     from `target_output_spec`. Review it and refine the requirements text to be clear and precise,
     applying the citation, date and decision rules of Step 4.2.
   - Read `poc/README.md` and fill in any placeholder text that needs domain knowledge.

2. If `pattern` is `_generic` (template_wired=False) -- a custom/hybrid pipeline:
   The generated `run_poc.py` is **not** a bare skeleton -- it is a **per-step wiring guide**.
   For each automated step it already contains:
   - a labelled block `# ----- Step: <id> (<Component>) -----`,
   - the component's **reference call pattern** (import, constructor, main method, return shape)
     embedded as comments, drawn from `registries/component_reference_cards.json`,
   - pre-declared output variables named after the blueprint artifacts (they chain correctly),
   - inline input loaders (one per user-upload artifact) and the schema-reuse helpers.

   Your job is to **fill one call per labelled block**, following the reference call pattern.
   Only read `readme_path` / `example_script_path` from the registry if a card is insufficient
   for a tricky component.

   **You MUST honour the result contract** so the validation block works:
   - assign `extracted_fields` (dict or list[dict]) -- the structured output, if the pipeline extracts;
   - assign `source_text` (str) -- the grounding text for hallucination detection (transcript,
     parsed document, or a concatenation for hybrids, e.g.
     `source_text = f"DOCUMENT:\n{parsed_text}\n\nTRANSCRIPT:\n{transcript}"`).
   Leave them as `None` / `""` if there is no extraction/validation step.

   - Use the fixed schema naming (`schemas/output_schema.py` / `output_schema_requirements.json`) so
     the schema-reuse helpers find the approved schema.
   - **Use `_load_output_schema()` and pass both of its return values** to the extracting
     component (`extraction_model=` *and* `requirements=`). Do not write your own loader.
     Given only one of the two, `extract()` silently derives a fresh schema from the prose
     instead: two extra LLM calls, a different shape on every run, and the schema the user
     approved at the Specification step is never the one used. Measured 23 Sep 2026 on UC02 —
     the re-derivation also hit the component's own `parent_with_nested_list` guard and the
     run died before any extraction happened.
   - The saved `output_schema_requirements.json` must be the one `generate_schema.py` writes
     (`model_name`, `requirements_type`, `requirements`). Hand-writing it in the wizard's own
     `target_output_spec` shape makes the helper fall through to regeneration.
   - Write `prompts/extraction_requirements.md` if the pipeline includes extraction (then run
     `generate_schema.py` as in Phase 4).
   - After wiring, and with the user's yes, confirm that
     `python -c "import ast; ast.parse(open('<output_dir>/poc/run_poc.py').read())"` passes (the full
     path: Bash starts in the wizard folder).
   - **No values from the user's material in the code or its comments** (Constraints): a
     name, an identifier or a quoted sentence from the sample becomes a general rule or an
     invented placeholder.
   - **A finished `run_poc.py` has no TODO/FIXME markers.** The wizard reads them as "not
     finished": the package is not offered as ready, its download answers 409 and the sandbox run
     stays disabled until the last marker is gone. Wire every `out = None  # TODO: wire ...` line
     of the skeleton, and put follow-up ideas ("swap the in-memory store for pgvector in
     production") in `README.md`, never as a marker in the entrypoint.
   - **Literal names in `config.yaml`.** Write the real model and deployment names, and only
     the settings `provider_config.py` reads. Do not invent placeholders such as
     `model: env:ANSWER_DEPLOYMENT`: nothing in the package sets that variable, and the sandbox
     passes only the provider's own settings (`provider_config.py` drops an unset `env:` value and
     falls back to the provider default, with a warning, which is a guess you did not mean to make).
     Credentials stay in `.env`, never in `config.yaml`.
   - **`Path` objects are not JSON.** `ReportSpec.sources` holds `Path` objects (its values are
     `list[Path]`), so `json.dumps(spec.sources)` raises `TypeError: Object of type PosixPath is not
     JSON serializable` and the run dies before any model call (UC04, 5 Oct 2026). To print or save
     a spec, use `spec.model_dump(mode="json")` or `spec.save(path)`; to print the sources,
     `{k: [str(p) for p in v] for k, v in spec.sources.items()}`.
   - **Match documents to a manifest with `document_manifest.py`; do not write your own lookup.**
     When the package gates documents with a manifest (access control, classification, a
     catalogue), load it with `DocumentManifest.load(manifest_path)` from the scaffolded
     `poc/document_manifest.py` and get each document's record with `manifest.require(path)`
     (or `manifest.entry_for(path)`, which returns None). It matches a full path, the manifest's
     own relative key (`documents/<name>.pdf`) and a unique bare file name alike, and a miss
     names the file and the manifest's keys. A hand-written lookup keyed the manifest one way and
     searched it another in four UC03 packages in a row (5 Oct 2026: every document dropped,
     refused, or `KeyError: '<name>.pdf'`). When paths are relative to a bundle file, pass its
     folder: `DocumentManifest.load(manifest_path, search_roots=[bundle_dir])`.
     **Take the list of documents from `manifest.documents()`** too; do not join the manifest's
     paths to a folder yourself. They are relative to the manifest, and a package that read the
     manifest with the helper but joined its paths to the bundle's folder found no file
     (UC03, 6 Oct 2026).
   - **Find inputs with `input_bundle.py`; do not list `sample_input/` yourself.** Inputs may sit
     in subfolders and be named by a bundle file (`poc_input_bundle.json` with
     `input/<name>.wav`, `poc_input/documents/`). Use `find_input(sample_dir, ".wav", ".mp3",
     hints=("meeting",))` from the scaffolded `poc/input_bundle.py` for each input: it takes the
     file the bundle names, else searches `sample_input/` and its subfolders, never returns the
     bundle file itself, and a miss lists what is there. `load_bundle(sample_dir)` gives the
     bundle (or None) and `bundle.dir("documents")` a folder it names. When the case says it
     supplies a bundle, the package must run from that bundle as delivered: a finder that read
     only the top level of `sample_input/` did not start on the customer's layout (UC05,
     6 Oct 2026).

3. When the user said yes to the page (`technical_spec.ui.include: true`), the scaffolder
   also writes the package's test page: `poc/app.py` (a standard-library server),
   `poc/ui/index.html` and `poc/ui/solution.json` (the name, inputs, output fields, workflow
   steps and the page's view and settings from the blueprint, as data), with the page's font
   files and the GAIK mark beside them, and the README's browser section. Without a yes there
   is no page, and the CLI is the interface. **The PoC's browser page** below says how the
   page is chosen, adapted and refused. The page's "Download source code" hands out a zip of the
   package's Python files, `README.md`, `config.yaml`, `requirements.txt`, `.env.example`
   (left out if it gives a key a value), `.gitignore`, the text files in `schemas/` and `prompts/` and the page's own files, and
   nothing else: never another hidden file, a credential-named file, `sample_input/`,
   `output/` or `evals/ground_truth/`. Keep code and settings in those places and names.

**The PoC's browser page (`technical_spec.ui`).** Ask the page question in Round 2 and
record the answer as `technical_spec.ui.include: true|false`; write no page without a yes.
The page is the same fixed code in every package that has one:
1. Leave `app.py`, `ui/index.html`, `ui/fonts/` and `ui/gaik.svg` as written and write no
   front-end code: no other page, server or screen. The page starts `run_poc.py` as it is,
   with the user's files in `sample_input/` (and a typed question as a text file there), so
   the entrypoint keeps reading its inputs from `sample_input/` and writing its results to
   `output/`. If you later change what the solution takes in or the steps it runs, change
   the code as the change table in Gate 3 says, and edit `ui/solution.json` (its `inputs`
   and `steps`) to match, leaving the rest of the page as it is. Mark a lookup that only
   goes beside the file the run works on `"reference": true` (the page refuses it alone),
   and keep the key off an input the run can work on by itself. Add no such input to a
   package whose `run_poc.py` is fixed (`template_wired=True`): its run reads no lookup.
   Keep each input's `multiple` in step with the run: `false` where it reads one file
   (`find_input(..., pick_first=True)` takes the first), `true` only where it reads them all. Do not generate the whole
   package again only to bring the page up to date: that writes `run_poc.py`, `README.md`
   and `config.yaml` anew over what you wired (Gate 3: regenerate only the affected
   files). A value the run needs besides the files (a client account, a period, a
   reference) comes from the page's text field, which the page writes as
   `sample_input/input.txt`, in a package you wire yourself (`template_wired=False`) whose
   view is not access: put `text` in `technical_spec.input_types` so the field is there,
   read the value from that file (one `name: value` a line), and keep a command-line
   argument for the same value. The audio, document and RAG packages and the access view
   have no text field (the access view's question box takes only the question): take such
   a value from `config.yaml` or a command-line argument there, and say in `settings.intro`
   which value the page runs with. The page has no other fields; say in `settings.intro`
   what to type there.
2. The page shows the result in one of three views, chosen from what the solution delivers
   first and its components second: extraction (the record beside the original, with each
   value's source when the solution traces sources), synthesis (a report with its sources and
   downloads; the report's `Unresolved:` conflicts and `(missing: ...)` gaps stand out) or
   access (questions and answers with their citations). Set `technical_spec.ui.view` only
   when that choice is wrong.
3. Adapt the page with `technical_spec.ui.settings` only: `title` (at most 200 characters),
   `intro` (1000), `labels` (field key to label, each 200), `field_order` and `hidden_fields`
   (at most 200 field keys each), `question_label` (200) and `downloads` (a subset of `.pdf`,
   `.docx`, `.md`, `.csv`, `.json`, `.txt`, `.xlsx`). Any other key stops generation.
4. When the user wants a user interface beyond what the views give
   (sign-in, roles or several users, a dashboard, full case management, bulk editing of many
   records), say so plainly, set `technical_spec.ui.out_of_scope` to that interface and why,
   and add an `Assumption` that names what is delivered instead: the page (if they want it),
   the CLI, and the run contract (`POST /api/run`, `GET /api/solution`) a real front end can
   call. `out_of_scope` is about the interface only; other things the PoC leaves out (a real
   CRM, an ERP submission) go in the assumptions, not there.
5. The page shows results; it takes no decisions and keeps no state between runs (each run
   works in a new folder). When the workflow has `human_review` steps, the person decides
   the fixed way of Phase 10 ("A human review step is built one fixed way"): the run writes
   `output/pending_review.json` and the decision template (the page lists both for
   download) and stops, and the answer comes as `review_decision.json` beside the files or
   with `--decision` on the command line. A run that stops at a pending decision exits 0,
   but it is only the first half of Gate 3's test run: the run with the decision is the
   other half (Phase 11). Say so in the README and in `settings.intro`.
6. A report's reviewer edits need no code of yours: `poc_output.run(main)` lists them in
   `output/report_changes.md` from the `review_log.json` that `ReportWriter` and
   `Report.save()` write, so keep the workspace or the saved report under `output/`.
   `MultiSourceReportGenerator` also has its report reviewed and corrected but writes no
   log, so there is no list: when the package uses it, tell the user that the reviewer's
   changes cannot be shown and that the report must be checked against its sources.
7. The views read these outputs: synthesis `output/report.md` and `output/sources.json` (a
   list of `{"title", "document", "page"}`) beside any `.pdf` or `.docx`; access
   `query_result.json` or `session_results.json` items with `query`, `answer` and
   `citations` (`{"document", "page", "quote"}`), its question arriving as
   `sample_input/question.txt` beside the documents; extraction `<input>_result.json` with
   `<input>_source_trace.json` (`{"sources": [{"record", "field", "quote", "document",
   "page", "verdict"}]}`), as the templates write them. When the page shows sources
   (`evidence`, on when a step uses SourceTracing), a `run_poc.py` that writes no
   `_source_trace.json` is reported by the package check, and the package cannot be
   downloaded until it does.

**PDF report (when `technical_spec.output_types` includes `"pdf"`):** the scaffolder
automatically copies `poc/pdf_report.py` (a ReportLab renderer), adds `reportlab` to
`poc/requirements.txt`, and injects a block in `run_poc.py` that writes `output/result_report.pdf`
alongside the JSON. No manual wiring is needed — just verify the block is present. Only with a
`human_review` step do you change it: the block runs in the second pass, after the decision is
applied, and its `write_pdf_report` call gets `reviewed` (Phase 10). The renderer
handles structured (dict / list[dict] → tables) and unstructured (str → titled sections) output;
the `_pdf_source` variable set in `run_poc.py` is what gets rendered (defaults to the extracted
fields, falling back to the grounding text).

**External services (when `technical_spec.external_services` is not empty):** the scaffolder
adds each service's package to `poc/requirements.txt`, its variables, empty, to
`poc/.env.example` under a comment naming the service, and a section on the services and their
keys to `poc/README.md`; the documents list them too. The code that calls a service is yours to
write, in the service's own step, and it must not stop the run:

- Get the package with `external_service(name, module, env_vars)` from the scaffolded
  `provider_config.py`, never with an `import` statement of your own. It returns `None` and
  prints `SKIPPED <name>: ...` when the package is not installed or a variable is empty. That is
  how the wizard's sandbox runs the PoC: it installs nothing and holds only the model provider's
  key, so the test run checks the GAIK steps.
- On `None`, use the service's `fallback` so that the steps after it still run and the run ends
  normally. Put the call itself in `try`/`except Exception` as well, print
  `SKIPPED <name>: <error>` and fall back the same way: a service can be down or refuse a request.
- Send only what `data_sent` names, read only the service's own variables, and never pass a
  model provider's key to it.
- A fixed template (audio, document, RAG) runs only its module: add the service's block to the
  generated `run_poc.py` after the module's run.

```python
import os

from provider_config import external_service

search = external_service("Tavily web search", "tavily", ("TAVILY_API_KEY",))
supplier_news = []  # fallback: the supplier news field stays empty
if search is not None:
    try:
        client = search.TavilyClient(api_key=os.environ["TAVILY_API_KEY"])
        supplier_news = client.search(supplier_name)["results"]
    except Exception as exc:  # the service is down or refused the request
        print(f"SKIPPED Tavily web search: {exc}. The run goes on without it.")
```

**After completing the above, generate the documentation suite immediately.** Do not wait
until Phase 12 — generate it now so the user has everything at the same time as the PoC:

```bash
python scripts/generate_docs.py --blueprint <output_dir>/use_case.blueprint.json --output-dir <output_dir>
```

Then fill the `<!-- AGENT: ... -->` narrative markers in each of the five generated documents
(`docs/genai_product_canvas.md`, `docs/technical_specification.md`, `docs/user_guide.md`,
`docs/developer_guide.md`, `docs/evaluation_plan.md`). Keep the deterministic facts as
generated; only author the narrative sections, with invented examples and nothing from the
user's files (Constraints). The blueprint is fully validated at this point, so the facts in the
documents are correct and stable.

**Finally, print the handoff message.** The scaffolder already prints one, but reinforce it
in the conversation with use-case-specific details (the kind of input, not names or values
from the user's files):

```
Your PoC and documentation have been generated:

  poc/               -- runnable proof of concept
  docs/              -- complete documentation suite

To run the PoC:
  1. Install dependencies:   pip install -r poc/requirements.txt
  2. Set up your environment: cp poc/.env.example poc/.env  (fill in your API key and the
     keys of any external service it lists)
  3. Add a sample input file: <use-case-specific instruction from technical_spec.input_types>
  4. Run the pipeline:        python poc/run_poc.py
  5. Inspect the output:      check poc/output/ for the generated result

When you are ready, paste the output here or describe what you see.
I will help you interpret the result and refine if needed.
```

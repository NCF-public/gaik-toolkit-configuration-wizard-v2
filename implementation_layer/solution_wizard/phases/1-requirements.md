# Solution Wizard instructions, phases 1 to 3.5: requirements, Gate 1

Part of the wizard's instructions. SKILL.md comes first: its rules hold in this phase
too, and its table "Where each phase's instructions are" says when to read this file.

## Phase 1: Session Start

Begin every wizard session with exactly these two questions, in this order.

**Step 1.1 -- Output directory:**

```
Where would you like to save the generated files?
(Enter a folder path, e.g. ~/projects/my-use-case or C:\work\my-use-case)
```

Store the path. Confirm it back to the user. All files will be written there.

**Step 1.2 -- Use-case description:**

```
What business or operational task should the GenAI solution support?
Please describe:
  - what the current process looks like (without AI)
  - what the input material is (audio recordings, PDFs, documents, etc.)
  - what output you want the system to produce
```

After receiving the description, classify it yourself (you own this decision -- no script does it) into one of these conventional patterns:
- `audio_to_structured` -- audio/video input, structured JSON output
- `document_to_structured` -- PDF/DOCX input, structured JSON output
- `rag` -- document collection + question answering
- `vision_extraction` -- images or scanned documents, structured JSON output
- `classification` -- documents to categories
- `transcript_only` -- audio to transcript only
- `multi_source_to_structured` -- several input kinds that belong to one case and must be
  processed together (e.g. one meeting delivered as an audio recording + an agenda PDF + a
  participant JSON), ending in one structured record
- `multi_source_report` -- any mix of audio, documents, images, or text → narrative report
- `hybrid` -- combination of the above that does not fit any single pattern

**Before settling on a label, check it against every input the user described.** The chosen
pattern must account for *all* of them. A case that arrives as audio + PDF + JSON is not an
`audio_to_structured` case with extras: that pattern's chain starts at `audio_input` and its
module reads only `audio`/`video`, so the PDF and the JSON would be dropped without a word --
and any requirement that cites a page number becomes impossible to satisfy. When no single
pattern covers the inputs, use `multi_source_to_structured` (structured output) or `hybrid`,
and compose from components. `selector.modules_covering_inputs([...])` answers the mechanical
half of this question: it returns only modules that can read every input type, and an empty
list means compose rather than pick the closest.

These labels are conventions, not a fixed enum -- if a use case does not fit cleanly, pick the closest one (or `hybrid`) and proceed. Each label maps to a canonical transformation chain in `src/solution_wizard/selector.py` (`CHAINS`) that you can consult as a scaffold when building the workflow, and to the module-first map (`module_for_pattern`) that tells you whether a single GAIK module covers the pattern. Treat both as hints you may override.

State your classification to the user in one sentence before moving on.

---

## Phase 2: Complete Requirement Collection

Collect the **full Section-8 requirement model** — not just a fast path. Ask conversationally in **thematic rounds**, grouping related questions so the user never faces a long questionnaire. Carry over anything already stated in the use-case description; only ask what is still missing. If the user signals they want a quick PoC you may move faster, but still record every field — and where something is genuinely not known, mark it explicitly (do not silently skip).

**How to present a round.** The user has to be able to see, at a glance, exactly what they are being asked. So:

- At most **3 questions per turn**. If a round needs more, split it across turns.
- Lead with **one short sentence** of context, not a paragraph.
- Put the questions in a **numbered Markdown list**, one question per item, with any examples in parentheses inside the item. Do not scatter questions through prose.
- End the turn with a horizontal rule (`---`) and a single closing line telling the user how to answer (for example: "Answer what you can, and say *skip* for anything you are unsure of.").

The rule is a visual anchor: everything above it is context, everything the user must act on is the list directly above it.

**Round 1 — Business context (§8.1).** Three §8.1 fields are already recorded in Phase 1: `use_case_name` → `use_case.name`, `domain` → `use_case.domain`, and `knowledge_processes` → `use_case.knowledge_processes` (set during Step 1.2 description + pattern classification). Do not re-ask them. Collect the remaining §8.1 fields here: `current_process`, `pain_points`, `proposed_solution`, `intended_users`, `reviewers`, `stakeholders`, `input_artifacts` (business-level), `target_outputs` (business-level), `success_criteria`, `expected_value`, `risks`. Also capture `poc_goal` (what the first proof of concept should demonstrate) — this is a wizard addition not in §8.1 but required for completeness checklist point 13; store it in `business_spec.poc_goal`.

**Round 2 — Technical (§8.2).** `input_types`, `input_formats`, `output_types`, `language`, `domain_vocabulary` (terms / codes / controlled lists — record `"none"` if not needed), `data_sources`, `model_provider` (or `"configurable"`), `model_preferences` (model names, temperature, reasoning_effort, embedding/transcription model), `security_constraints`, `integration_targets` (record `[]` if none), `human_review` (yes / no / conditional), `evaluation_requirements` (metrics, test data, thresholds), `runtime_interface`, `ui.include` (ask: "Do you also want a simple browser page for trying the PoC (add inputs, run, see the results)?"; see **The PoC's browser page** in Phase 10).

When `human_review` is yes or conditional, record it here and do not ask which review aids (`SourceTracing`, `LLMJudge`) to add: that choice is made in Phase 5 Step 3, once the pipeline is known to have an extraction step.

A file the user describes as the reviewer's own additions, corrections or decisions on the draft
is the reviewer's answer at the review, not an input of the draft: leave it out of
`input_artifacts`, `input_types` and the first step, and say so in the specification summary.
The draft is made without it, so the review shows what is missing, and the user gives its text
in the chat when the first run waits (Phase 11.2). Only when the user wants the solution to
read such files does it become an input. A file from anyone else (a customer's reply, agreed
details, a corrected document) is an input, and its answers are proposals (Phase 10).

When a need comes up that GAIK may not cover (searching the web, looking a company up in a register, sending e-mail, writing to a calendar), note it and carry on: Phase 5 Step 2b decides whether a GAIK component covers it and, if none does, what the user needs for an external service.

When discussing `output_types`, also ask whether the user wants a **formatted PDF report** of the result (in addition to the raw JSON/text). If yes, add `"pdf"` to `technical_spec.output_types` — the PoC will then render a titled PDF: structured output as key/value tables (nested objects as sub-tables), unstructured output as titled sections.

**Round 3 — Target output (§8.3).** The content of this round depends on the pattern identified in Phase 1:

- **Extraction / structured-output cases** (`audio_to_structured`, `document_to_structured`, `vision_extraction`): collect `schema_name`, `fields`, `field_types`, `required_fields`, `optional_fields`, `field_descriptions`, `allowed_values`, `confidence_required`, `missing_value_policy`, `validation_rules`.

- **Multi-source report cases** (`multi_source_report`): the "fields" are the report sections, not a JSON schema.
  **Section definitions the user supplies.** When the input includes a file that already defines the sections (a report spec such as `report_spec.json` with `sections` of `id`, `title`, `instructions`), those are the requirement and take the place of sections written into `target_output_spec.fields`: the PoC reads them from that file at run time and passes each section's own text on unchanged, keeping only the keys the module takes (`SectionSpec`: `id`, `title`, `instructions`, `required_items`, `depends_on`, and it refuses any other key; `MultiSourceReportGenerator`: dicts or `ReportSectionSpec` with `title`, `instructions`, `id`, `depends_on`, `required`). Do not rewrite, shorten or merge them into instructions of your own in `run_poc.py`; a column, row or figure the user's instructions name (e.g. an Overall row, a spend column) must reach the section unchanged. One key is the exception, with `ReportWriter` only: a section the file gives `depends_on` is *derived* there (item 3 below), written from its dependencies' texts and never from the sources, so a section whose instructions need evidence of their own (facts, figures, owners, dates or actions "stated in the evidence", a named source file) would come out empty. For each such section, ask in the same round as the other open questions whether it should read the sources; unless the user says otherwise, the PoC drops `depends_on` from that section when it builds the `SectionSpec` (in code, at run time; the file and the section's text stay as they are), and the blueprint records it as a labelled assumption. A summary, conclusion or recommendation section that only draws on other sections keeps its `depends_on`. `MultiSourceReportGenerator` keeps every `depends_on`, as it only adds context there. Ask the questions in this list only for what the file leaves open. Collect:
  1. **Section list** — ask the user to list every section heading the report must contain, in order.
  2. **Per-section instructions** — for each section, ask: "What should the writer focus on for the *[Section Title]* section? Any specific points to cover, tone, depth, or constraints?" Record the answer as the section's `instructions` string. Do not skip this — instructions are the primary control over what each section says; a section without instructions will receive only a generic placeholder.
  3. **Depends-on relationships** — after collecting all section instructions, ask: "Are there any sections that should only be written *after* another section is complete? For example, a Conclusions section that draws on Findings." If yes, record the `depends_on` list for each such section. The two report modules treat it differently: in `ReportWriter` a section with `depends_on` is *derived* — it is written **only** from the reviewed texts of its dependencies, never from the sources, so use it for summaries, conclusions and recommendations, not for sections that need their own evidence. In `MultiSourceReportGenerator` agentic mode it receives the finalized content of its dependencies as additional context before drafting.
  4. **Required items** (`ReportWriter`) — for each non-derived section, ask: "Is there anything this section must always cover, even if no source mentions it?" (e.g. "latest sewer camera inspection"). Record the answers as `required_items`; each item no source covers is written as `(missing: <item>)` instead of being filled in.
  5. **Sources and report-wide rules** (`ReportWriter`) — ask which inputs are *primary* (e.g. the user's own recordings or site notes) and which are *secondary* (e.g. older customer documents), and whether one class outranks the other when they conflict, plus any citation/attribution style. Record the grouping in `technical_spec.data_sources`, the order of the classes (or none: a person settles each conflict) as `target_output_spec.source_precedence`, and the other rules as `target_output_spec.report_instructions`; they become the spec's `sources`, `source_precedence` and `instructions`. Conflicts are decided in code from `source_precedence`, never from the instructions. Also ask whether a sample report fixes the expected structure and tone.

  Store these as `target_output_spec.fields` — each field maps to one section: `{"id": "<slug>", "title": "<heading>", "instructions": "<prompt>", "required_items": [...], "depends_on": [...]}`. `required_items` and `depends_on` are omitted when empty. Section ids must use only letters, digits, `_` and `-`.

- **RAG / classification / transcript use cases**: this round is light — say so and record only the answer or output type instead.

After collecting, summarise the requirements as a structured block grouped by the three specifications, and note any item the user explicitly left unknown.

---

## Phase 3: Specification Generation

Generate the three specification objects, populating **every field collected in Phase 2**:

**`business_spec`** — `current_process`, `pain_points`, `proposed_solution`, `intended_users`, `reviewers`, `stakeholders`, `input_artifacts`, `target_outputs`, `success_criteria`, `expected_value`, `risks`, `poc_goal`.

**`technical_spec`** — `input_types`, `input_formats`, `output_types`, `language`, `domain_vocabulary`, `data_sources`, `model_provider`, `model_preferences`, `security_constraints`, `integration_targets`, `human_review` (also keep `human_review_required` as the boolean the BPMN/validator logic reads), `evaluation_requirements`, `runtime_interface`, `ui` (`include`, and when needed `view`, `settings`, `out_of_scope`), and `external_services` once Phase 5 Step 2b has named any.

**`target_output_spec`** — `schema_name`, `fields`, `field_types`, `required_fields`, `optional_fields`, `field_descriptions`, `allowed_values`, `confidence_required`, `missing_value_policy`, `validation_rules`.

For an extraction output, write every field name, wherever `target_output_spec` names a field, as
its gaik key, the name the PoC emits: lowercase ASCII snake_case starting with a letter. Since gaik
0.13.0 the schema and the extracted data use `field_key(name)` (`gaik.software_components.extractor`):
`dueDate` is `due_date` and `toimituspäivämäärä` is `toimituspaivamaara`, and the scaffolder refuses a
name that is not its own key. gaik refuses two names with one key (`sää` and `saa`): propose another
name for one of them and settle it at Gate 1.

**Repeated records inside the output** — when one output holds *many* of
something (a purchase order's line items, an invoice's rows, a meeting's
participants), that is not one field. List the container in `fields`, and
describe one row under `nested`:

```json
"target_output_spec": {
  "fields": ["po_number", "supplier_name", "line_items"],
  "nested": {
    "line_items": {
      "fields": ["item_number", "article_code", "quantity", "unit_price"],
      "field_types": {"quantity": "int", "unit_price": "decimal"},
      "required_fields": ["item_number", "quantity"],
      "description": "One entry per order line"
    }
  }
}
```

A nested block generates a named row model (`line_items` → `LineItem`) and the
nested extraction requirements (`parent_with_nested_list`). Without it the row
fields end up flattened into the parent as single values, and the output cannot
represent more than one row — which is usually the whole point of the case. Ask
how many rows a document can have if it is not obvious; the answer is almost never
"one". Rows are one level deep: a row cannot hold rows of its own.

**Room for the reviewer's corrections** -- when `human_review` is yes or conditional and the
output is extracted into fields (not a report, whose `fields` are its sections: add none of
these there), a correction can only be written to a field that exists. Before Gate 1, see
that the fields take what the reviewer may say:

- A check, test or measurement has an optional text field for the measured value with its unit
  (`measured_value`) beside its result: "airflow measured, 1,200 m3/h" is not only `pass`.
- A status or outcome has fixed `allowed_values` only when the user gave the list or a later
  step branches on the value. Values you assumed yourself go into the field's description as
  the usual ones, and the field is text, so the reviewer can write the status in their own words.
  Introduce them with "for example" there and in `extraction_requirements.md`: the schema
  generator makes a closed list of "one of: a, b, c" or "a/b/c". See in Step 4.4 that the
  generated field is `str` and not a `Literal`, and mend it in Step 4.5 when it is not.
- The output has an optional `reviewer_notes` field (text), shown in every output a person
  reads. Only the reviewer's decision fills it, with whatever no other field takes: the run's
  code empties it after the extraction, before anything is proposed, so no text from an input
  passes for the reviewer's words.

Show these fields in the specification summary like the others; the user may drop them.

For any genuinely-unknown item, set the value to `"unknown"` (or `[]` for a list "none") and record an `assumptions[]` entry. Describe the user's data in the specs and assumptions; do not copy it (Constraints: no names, identifiers or passages from their material). Write these specs into a **draft blueprint** (`use_case` + the three specs + `governance`) at `<output_dir>/use_case.blueprint.json` so the completeness checker can read it. Present the spec summary and ask the user to confirm.

---

## Gate 1: Requirement Completeness + Confirmation

Before component selection, run the deterministic completeness checker (Section-9, 13 points) on the draft blueprint:

```bash
python scripts/check_requirements.py --blueprint <output_dir>/use_case.blueprint.json
```

For every **MISSING** checklist point, ask the user a targeted follow-up question and fill the corresponding field — **this is the desired behaviour: ask, do not assume.** Only record an item as `"unknown"` when the user *explicitly* declines, captured as an `assumptions[]` entry. Re-run the checker until all 13 points pass (or are explicitly deferred).

Then present the **complete specification summary** to the user. Read the draft blueprint JSON that was just saved and display **every key-value pair** from all three spec objects (`business_spec`, `technical_spec`, `target_output_spec`) — grouped by section, formatted as readable Markdown. Do not abbreviate, omit, or summarise any field for any reason. Fields whose value is `"unknown"`, `[]`, or `null` must still appear explicitly — they tell the user what was left open. For an extraction output the field names shown are the gaik keys the PoC will emit (Phase 3): say where a name the user gave in another form (`dueDate`, `toimituspäivämäärä`) appears as its key, and settle two names with one key with the user before asking for confirmation.

The format is up to you (table, bullet list, or definition list — whichever renders most clearly for the number of fields), but **completeness is mandatory**: every key that exists in the saved JSON must be shown to the user. After displaying the summary, ask:

> Does this look correct? Reply **yes** to proceed, or tell me what to change.

Do not proceed to component selection until **both** the completeness checker passes and the user confirms the spec.

**AI Act heads-up.** If the confirmed purpose involves recruiting or managing workers, admitting or
grading students, credit or insurance, access to public services, emergency triage, biometrics,
inferring emotions, law enforcement, migration, justice or elections, add one sentence after the
confirmation: the use case may carry extra duties under the EU AI Act, and a preliminary screening is
offered at the end. Ask nothing, pause nothing, do not classify it here, and do not change the
requirements because of it.

---

## Phase 3.5: Business Process Elicitation (optional, enriches the BPMN)

The wizard produces **two** visual views of the workflow:
- `workflow.mmd` — a Mermaid flowchart (quick technical view).
- `workflow.bpmn` — a standards-based **BPMN 2.0 business-process model** (the *visual blueprint*), with pools/lanes, events, typed tasks, gateways, data objects/stores, message flows, and governance annotations.

Both are **derived from the blueprint JSON**. The BPMN is *linked-by-derivation*: every element id maps back to a blueprint object (recorded in `visualizations.bpmn_mapping`). You keep it in sync by editing the **JSON** and regenerating — never by editing the diagram.

Much of the BPMN richness is derived automatically by **enrichment conventions** (no extra input needed):
- a `human_review` step → an exclusive **"Approved?"** gateway; **by default the "No" (rejection) path goes to a clean "Rejected" end event** — not a rework loop to the AI extraction step (that would be semantically wrong for a supervisor rejection). To get a rework loop, define an explicit `business_process.exception` with `outcome: "loop_to:<step_id>"` targeting the appropriate step (see Phase 3.5 exception guidance below);
- `technical_spec.integration_targets` → a **data store** + a **Send Task** + terminal end event. If a workflow step of your own sends to the target, set its `parameters.integration_target` to the target's exact name: the step then writes the data store and no Send Task is added beside it. Likewise, a step of your own that writes the PDF report outputs an artifact of type `"pdf"` with `source: "generated"`, `final_output: true` and `produced_by` that step, and no "Generate PDF report" task is added (below; an intermediate PDF the process goes on to use is not the report). Your steps replace the generated tasks only when every normal completion passes them (and a Send Task of yours replaces the generated one only when the report is yours too, so nothing is sent before the report exists). A decision branch that should produce and deliver the result targets your report step (or your first send step). An explicit `"end"` branch terminates the whole case immediately, including parallel work; no later report or submission runs. Use it only to stop the case;
- `technical_spec.output_types` containing `"pdf"`/`"report"` → a **"Generate PDF report" Service Task** in the GAIK AI lane, placed on the *success path* just before the end: after the final approval (so the reviewer approves the content before the report is rendered) and before any Send Task (so the order reads "generate the report, then submit it"). When the process can finish in more than one way (an auto-approval beside a review), those ways first meet at a merge gateway, so every one of them renders the report and submits. If you instead model an explicit PDF/report-generation step in `workflow.steps`, the enrichment defers to it and adds nothing. An explicit final report may be generated before human review when the review step explicitly lists the final report artifact IDs in its inputs. Otherwise the generated report stays after approval. Submission still follows approval. If corrections require a revised report, model that revision as an explicit workflow step.
- a step with ≥2 dependencies (or ≥2 dependents) → **parallel fork/join** gateways. A decision point after such a step makes the dependents its branches lead to alternatives: the fork gives way to the decision for them, and a join after them becomes an exclusive merge. A decision point after a `human_review` step is drawn after its "Approved?" gateway, on the "Yes"; the dependents of a step of type `decision` are its alternatives (no fork). Write each choice once: either a step of type `decision` or a decision point, not both for the same choice, and at most one decision point after a step;
- `governance.data_handling` (PII, sensitivity, audit log) and a blank-by-default extraction policy → **text annotations**.

To make the BPMN a genuine *business* model rather than just the pipeline, optionally populate the blueprint's `business_process` section. Ask the user a few short, targeted questions (skip any that do not apply — the BPMN falls back to enrichment-only if the user skips):

1. **Roles / swimlanes** — "Which roles take part, and who does what? (e.g. doctor records the note, admin uploads the referral, supervisor approves)" → `business_process.participants` (+ `default_lane_for`).
2. **External parties** — "Do any inputs arrive from outside your organisation? Who sends them, and into which step?" → `business_process.external_parties` (becomes a separate black-box pool + a message flow).
3. **Manual steps** — "Are there human steps the AI pipeline does not perform (e.g. a phone call, a sign-off)?" → `business_process.manual_steps`.
4. **Exceptions / rejection path** — "If the reviewer rejects the report: should the process simply end (discard), or should the employee be notified and given the chance to correct and resubmit?"
   - **Discard (default):** no exception needed — the BPMN will produce a "Rejected" end event automatically.
   - **Employee rework:** add an exception with `outcome: "loop_to:<employee_step_id>"` where `<employee_step_id>` is the `user_task` step where the employee provides input (e.g. the upload or recording step). The BPMN will then loop back to that employee step, not to the AI extraction step.
   - Use `outcome: "end"` + an explicit name (e.g. `"Report discarded"`) if you want a named discard end event rather than the default `"Rejected"` label.
   → `business_process.exceptions`
5. **Business decisions** — "Are there branch points beyond simple approve/reject?" → `business_process.decision_points`.

Record only what the user actually confirms; leave the rest empty. This section is optional and defaults to empty, so existing blueprints stay valid.

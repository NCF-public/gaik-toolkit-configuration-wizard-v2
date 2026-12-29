# Solution Wizard instructions, phases 4 to 6: schema, components, blueprint, Gate 2

Part of the wizard's instructions. SKILL.md comes first: its rules hold in this phase
too, and its table "Where each phase's instructions are" says when to read this file.

## Phase 4: Schema Design (conditional)

Invoke this phase only for extraction and structured-output use cases (patterns: `audio_to_structured`, `document_to_structured`, `vision_extraction`). Skip for `rag`, `classification`, `transcript_only`.

**Step 4.1 — Confirm field list with the user**

1. Present the field list from `target_output_spec` to the user.
2. Ask: "Are these the right fields? Add, remove, or rename any before I generate the schema."
   Show a field the user adds or renames as its gaik key (Phase 3), and settle two names with one
   key, before they confirm, so the PoC emits the keys the user approved.
3. After confirmation, record the agreed field definitions in the blueprint under `target_output_spec`.

**Step 4.2 — Write `extraction_requirements.md`**

Write `<output_dir>/poc/prompts/extraction_requirements.md` now (before calling `generate_schema.py`).
The file must contain detailed, domain-specific instructions: field definitions, Finnish-language cues,
allowed values, output format policy. The quality of this file directly determines extraction accuracy.

The model copies what this file shows, literally. These rules came out of UC05 (meeting record from
audio + agenda PDF, 4–5 Oct 2026), where the same misses recurred in every run because the prompt
said nothing about them or showed a placeholder:

- **Show each citation format as a filled-in example, never as a placeholder.** Write
  `meeting.wav` and `agenda.pdf|2` with the real input file names, not `<audio file_name>`: the
  model returned `<audio meeting.wav>` in every citation, angle brackets included. A file name
  that carries personal data (a person's name) is shown with an invented name of the same form.
- **Example values are invented.** An example in this file or in a schema field description
  never comes from the user's sample or documents (Constraints): write "Example Ltd", not the
  supplier the sample names.
- **Normalise dates to ISO 8601 (`YYYY-MM-DD`)**, taking the year from the document or meeting
  date when the source says only "September 29th". Keep a date the source does not pin down
  (`next Friday` with no reference date) as `null` with the reason, not as spoken text.
- **Keep dates as written only on purpose.** Since gaik 0.13.0 the schema generator gives a date
  field the format written in that field's own line, else one the file gives for all dates ("Use
  DD.MM.YYYY for all dates"). A sentence that keeps dates as written ("Keep all dates as
  written", "Preserve original wording, dimensions, dates, and labels", "Säilytä päivämäärät
  sellaisinaan") makes the date fields without a format of their own text, unless the file names
  ISO 8601 anywhere, asks to convert dates (the ISO rule above does both) or gives a format for all
  dates, or the sentence covers one part of the document only (under a `## Line items` heading,
  "in the notes"). Write it only when the user wants dates as written, drop the ISO rule then, and
  give a date field that still needs a format its pattern in its own line (`YYYY-MM-DD`; naming
  ISO 8601 there cancels the sentence for every field).
- **A statement that something was *not* decided is not a decision.** "We will not approve the
  budget today; finance has to answer first" belongs under unresolved issues (or the equivalent
  open-items field), never as a decision. Say so in the decisions field's rule.
- **Record a gap once.** A missing owner or due date of an action stays on that action
  (`owner: null` plus its uncertainty reason); do not repeat it as an unresolved issue.
- **Cite every source an item rests on.** When a decision settles an agenda item, cite the
  recording *and* the agenda page; when sources conflict, cite both sides.

**Step 4.2b — Present the extraction prompt and get user approval**

Before calling `generate_schema.py`, show the extraction prompt you just wrote and ask the user to review it:

```
Here is the extraction prompt I've written. It tells the AI model exactly what to extract from each input and how to handle edge cases. Please check it carefully — the accuracy of the extracted fields depends directly on this prompt.

[paste the full content of extraction_requirements.md]

Does this look right? You can:
- Ask me to add or remove fields
- Correct field descriptions, examples, or allowed values
- Adjust any handling rules (e.g. what to do when a field is missing or ambiguous)
```

If the user requests changes, edit `extraction_requirements.md` accordingly, show the updated version, and ask again. Repeat until the user explicitly approves. Only then proceed to Step 4.3.

Do NOT call `generate_schema.py` before the user has approved the extraction prompt.

**Step 4.3 — Generate schema using GAIK SchemaGenerator (one API call)**

Call `generate_schema.py` with the just-written requirements file and the extraction provider and model chosen in Phase 2 (`model_provider`, `model_preferences`):

```bash
python scripts/generate_schema.py \
    --requirements <output_dir>/poc/prompts/extraction_requirements.md \
    --schema-name <SchemaClassName> \
    --output-dir <output_dir>/poc \
    --provider <extraction provider> \
    --model <extraction model or deployment>
```

Add `--base-url` for `openai_compatible` or LiteLLM. Without `--provider` the script uses Azure; if the provider is still `"configurable"` or unknown, ask before this paid call. The model must support structured output (see Phase 6, step 8). When the script stops with `<KEY> not found in environment` before any call and `<KEY>` is the provider's API key: in the web chat, whose server holds only the Azure credentials, the schema can be generated on the server's Azure deployment instead. Do not offer the retry when the provider is already `azure` or a self-hosted endpoint, or when the blueprint allows no external model API (`external_model_api_allowed` is false or `local_processing_required` is true); stop and tell the user instead. Otherwise ask the user first, in the language you reply in, each time the schema is generated: the field requirements would be sent to Azure to generate the schema; the PoC is configured for the provider they chose (name it), but this server's test run of it also uses Azure, since the server has no key for that provider, so the sample files of the test run would go to Azure too. A provider is often chosen for where the text is processed, so never retry without that yes. On a yes, run it once more with the same files, `--provider azure` and no `--model` or `--base-url`; on a no, tell the user the schema could not be generated here and stop. The script itself reports missing Azure credentials; never read or print environment values. When the retry succeeds, tell the user the schema was generated on the server's Azure deployment and keep the case's provider and model in `models`: the schema does not depend on the provider that generated it, and the PoC keeps its configured provider. When the retry is refused or fails, tell the user the schema could not be generated here and stop. In a local session, name the variable the script reported and wait for the user to set it. Never ask the user to paste a key into the conversation; a key belongs only in the `.env` of the machine that runs the script or the PoC.

This calls the GAIK `SchemaGenerator` once and writes these files:
- `poc/schemas/output_schema.py` -- the generated Pydantic model
- `poc/schemas/output_schema_model.json` -- the same model as data (gaik 0.11 and later),
  which the audio and document PoCs load (see Step 4.5)
- `poc/schemas/output_schema_requirements.json` -- the `ExtractionRequirements` payload
- `poc/schemas/output_schema.json` -- JSON Schema (documentation)

**Write these files with the script — never by hand.** The PoC reuses them through
`_load_output_schema()`, which expects the script's own envelope (`model_name`,
`requirements_type`, `requirements`). A hand-written file in the wizard's
`target_output_spec` shape does not load, and the PoC then derives its own schema at
runtime — so the user reviews one schema in Step 4.4 and the PoC extracts against another.

**Step 4.4 — Present the generated schema to the user for review**

Show the contents of `poc/schemas/output_schema.py` and ask the user to do a final sanity-check on the Python types (the field names and descriptions were already approved in Step 4.2b — this check is about types and structure):

```
The schema has been generated from your approved extraction prompt. Here it is:

[paste output_schema.py content]

Quick sanity check:
- Are all fields present?
- Do the Python types look right (str, int, list[str], date, etc.)?
- Should any field use an enum instead of a plain string?

If anything looks off, I'll fix it directly — no need to regenerate from scratch.
```

**Step 4.5 — Apply user corrections (no second SchemaGenerator call)**

If the user requests changes, apply them **directly** to `output_schema.py` and
`output_schema_requirements.json` -- do NOT call `generate_schema.py` again.
Update only the specific fields the user asked to change. SchemaGenerator was called once
to establish the base schema; all subsequent refinements are made by you as the agent.

How the PoC reads the schema depends on its template and on the gaik release:

- **Audio and document PoCs**, with gaik 0.11 or later (the release the PoC pins):
  `load_schema()` rebuilds the model from `output_schema_model.json` and does not import
  `output_schema.py`. Before that, the PoC itself imports `output_schema.py` when it is
  newer than the model file, to write the model file again, and stops with the reason when
  that cannot be done. With gaik 0.10, which has no saved-schema format, `load_schema()`
  imports `output_schema.py`.
- **Custom (`_generic`) and hybrid PoCs** import `output_schema.py` directly with every
  gaik release: for them the `.py` file is the schema, and the model file is not read.

After every edit to `output_schema.py`, write the model file again:

```bash
python scripts/refresh_schema_model.py --schemas-dir <output_dir>/poc/schemas
```

The script tells you now what the audio and document PoCs would otherwise find at the next
run. If it exits with an error, nothing was written: fix `output_schema.py` and run it
again. It refuses what the saved format cannot hold: a class name other than `model_name`
in the requirements JSON, a field type the schema generator does not produce, a field
constraint (`ge`, `le`, `min_length`, `max_length`, `max_digits` and the like), a `Field`
option other than the description and the default, and validators, serializers, methods,
private attributes or config options other than `extra` on the class. The one constraint
kept is a pattern on a text field, written as the schema generator writes it:
`Annotated[str, constr(pattern=r"...")]`, also inside `Optional[...]` or `list[...]`, with
nothing but the pattern in that `constr(...)`. The other ways Pydantic takes a pattern are
refused: `Field(pattern=...)`, `constr(pattern=...)` as the whole type, and
`Annotated[str, StringConstraints(pattern=...)]`. Keep the generated `DecimalField` /
`OptionalDecimalField` helpers as they are. When the wizard's own gaik has no saved-schema format, the script
writes nothing and warns if an older `output_schema_model.json` is there: run it again with
gaik 0.11 or later before an audio or document PoC run.

After each edit, confirm the change with the user before proceeding.

**Schema constraint checklist — apply before Step 4.6**

Two constraints must be satisfied before approving any schema. Check both every time:

1. **ExtractionRequirements `field_type` enum** — when editing `output_schema_requirements.json` directly (e.g. adding a field manually), `field_type` must be one of: `str`, `int`, `float`, `bool`, `list[str]`, `date`, `decimal`, `list[dict]`. The value `"dict"` is **not** in this enum and will cause a `ValidationError` at runtime. For a nested object field, write `"field_type": "str"`; for an array of objects write `"field_type": "list[dict]"`.

1b. **`default` is a string or null** — in `output_schema_requirements.json`, a field's `default` must be a string or `null`, never a list, number or object (for a `list[str]` field write `null`, not `[]`). The audio and document templates' `run_poc.py` resets other values to `null` with a warning, but do not rely on that: validate the file after any hand edit.

2. **Azure OpenAI structured output — no bare `dict` types** — when `provider: azure` (including the legacy `azure_openai` alias, or Azure routed through LiteLLM), the Pydantic schema in `output_schema.py` must **never** contain `dict | None` or `list[dict]` as field types. Azure OpenAI's structured output API requires `additionalProperties: false` on every JSON object, which bare Python `dict` does not satisfy. For every nested-object field, define a named sub-model:

   ```python
   class Medication(BaseModel):
       model_config = ConfigDict(extra='forbid')
       name: str | None = None
       dose: str | None = None
       frequency: str | None = None
   ```

   Then use `list[Medication] | None` instead of `list[dict] | None`. This applies to any field the user described as a nested object (medications with dosages, social history sub-fields, address objects, etc.).

   If the SchemaGenerator emits `list[dict]` or `dict` for such a field, replace it with a named sub-model before presenting the schema to the user.

**Step 4.6 — Record approval**

Once the user approves, confirm:
```
Schema approved and saved to: <output_dir>/poc/schemas/output_schema.py
This schema will be used by the PoC pipeline. scaffold_poc.py will use it as-is.
```

Record the approval in the blueprint `change_log`.

---

## Phase 5: Component Selection

Select components by reading the registry fields directly. No scoring or rules tables are used — reason from `input_artifact_types`, `output_artifact_types`, `best_for`, and `known_limitations` for each entry.

**First, load the full registry.** The summary table at the end of this document is only a quick reference. For the authoritative fields you reason from, read `registries/gaik_component_registry.json`, or print a compact summary of all entries with:

```bash
python scripts/run_wizard.py --show-registry
```

This prints each component's name, type, input/output artifact types, `best_for`, and `known_limitations` — the exact fields you need for the steps below.

**Accuracy override (check BEFORE Step 1)**

Before applying the module-first rule, check whether the user has described any of the following about their documents:

- Scanned or image-based pages (not digital/native text)
- Complex or multi-column layouts
- Difficult, nested, or merged tables
- Mixed image and text content
- Accuracy is critical / extraction errors are not acceptable

If **any** of the above apply, prefer `VisionExtractor` over `DocumentsToStructuredData`, regardless of the module-first rule. VisionExtractor sends the full visual context directly to a vision LLM in a single pass, which delivers higher fidelity on visually complex documents. Flag the cost trade-off to the user: *"VisionExtractor could be more expensive, but delivers higher fidelity on visually complex documents."* Ask whether the higher accuracy is worth the potential added cost before confirming the choice. If the user says cost is a concern, offer `DocumentsToStructuredData` with `parser_choice="vision_parser"` as a cheaper alternative and note that accuracy may be lower on complex layouts.

**Provenance override (check BEFORE Step 1)**

Before applying the module-first rule, check whether the use case needs anything that points *into* the recording rather than merely repeating its words:

- Timestamps, time-coded segments, subtitles, or captions
- Speaker labels / speaker attribution ("who said what", diarization)
- Citations or evidence that must locate a claim in the audio (e.g. `file|start|end`)
- Per-speaker summaries, or owners/actions attributed to named speakers

If **any** of the above apply, do **not** select `AudioToStructuredData` — it wraps `Transcriber` on the hosted path, which returns plain text only. Decompose into explicit steps and choose the transcription component by capability:

| Need | Component | Where the data is |
|------|-----------|-------------------|
| Speaker labels (with or without timestamps) | `Transcriber(transcription_model="whisper_local", diarization=True)` | `.segments` — **not** `.srt_content`/`.vtt_content`, which carry timings only |
| Timestamps only, no speaker labels | `ParallelTranscriber(config=TranscriptionConfig(response_format="srt"))` | `.content` (SRT), `.plain_text` for the bare text |
| Neither | module-first rule applies unchanged | — |

`whisper_local` requires a self-hosted transcription endpoint (`local_api_base` + `local_api_key`); `Transcriber` raises `ValueError` at transcribe time without both. gaik has **no** environment fallback for these — they are constructor kwargs that must be passed explicitly, and they are separate from `api_config` (which carries the OpenAI/Azure credentials and is unused on this path). In generated code pass, in **every** package that uses `Transcriber`, also with a hosted model (it then returns `{}`, and a test run can still be given the organisation's own Whisper server; name no `transcription_model` in the code, let the stage's config decide), `**local_transcriber_options(config, audio_config, enhanced_transcript=enhance)` from the PoC's `provider_config.py`, with the value the `Transcriber`'s `enhanced_transcript` gets (left out, the helper takes `transcript_enhancement()`'s value, which is off on an own server unless `config.yaml` turns it on, and stops when enhancement is on and the OpenAI/Azure credentials enhancement needs are not set): it reads them from `LOCAL_TRANSCRIBER_API_BASE` / `LOCAL_TRANSCRIBER_API_KEY`, the convention `toolkit_demo_app` already uses, and checks the host against the governance flags (see the Transcriber card's `construct_whisper_local`). When speaker labels are required, ask the user whether they have such an endpoint before confirming the choice. If they do not, say so plainly: speaker attribution is unavailable, and offer `ParallelTranscriber` with `response_format="srt"` for timestamps alone.

Do **not** route diarization to `ParallelTranscriber` with the `gpt-4o-transcribe-diarize` backend. It requests diarized output and parses the speaker field, then discards it when building the SRT — the caller receives timestamps only.

**Step 1 -- Module-first rule**

Check whether a single GAIK software module covers the use case end-to-end:

| Pattern | Module to try first |
|---------|-------------------|
| Audio/video → structured JSON | `AudioToStructuredData` (subject to provenance override above) |
| PDF/DOCX → structured JSON | `DocumentsToStructuredData` (subject to accuracy override above) |
| Document collection → answer | `RAGWorkflow` only when image-aware parsing (scans, figures) is required: it always parses with `VisionRagParser` (Docling + a vision model). Otherwise compose a text parser such as `PyMuPDFParser` with the RAG components |
| Any mix of audio, documents, images, or text → narrative report (not structured JSON) | `ReportWriter` (subject to the report-writer rule below) |

**Report-writer rule.** `ReportWriter` (report writer v2, CURACT) is the default for `multi_source_report`: it curates section-bound fact units with verified verbatim quotes, marks uncovered required items as `(missing: …)`, decides conflicts between primary and secondary sources in code from `source_precedence` (or leaves them for a person), reviews every section with a separate `DraftReviewer` call, and saves every stage as editable files so a human can correct `knowledge/*.json` or `report/sections/*.md` and rerun only the later stages. `module_for_pattern` may still return the legacy `multi_source_report_generator`; override it with this rule. Fall back to the legacy `MultiSourceReportGenerator` only when a `ReportWriter` limitation blocks the use case:

- scanned or image-only PDFs (no text layer — `ReportWriter` raises; the legacy module has vision/multimodal/docling parsers via `parser_choice`);
- source types only the legacy module reads: `.xls`, `.aac`, `.mov`/`.mkv`/`.avi` video, or `.tiff`/`.bmp`/`.gif` images (neither module reads `.pptx` or `.doc`);
- audio sources while the text provider is not OpenAI/Azure — `ReportWriter` sends recordings through its single config, whereas the legacy module takes a separate `transcriber_options={'ctor': {'api_config': ...}}`;
- structured extraction from images (legacy `image_options` with `VisionExtractor`).

- the installed gaik has no `gaik.software_modules.report_writer` (it ships after gaik 0.8.1; ask the user to check with `python -c "import gaik.software_modules.report_writer"` in the environment the PoC will run in, or run it yourself after their yes) — a PoC that imports it would fail at startup.

State the reason to the user when choosing the legacy module. Never select both.

**Figures in a report.** `ReportWriter` reads `.xlsx` and `.csv` sources itself: every sheet becomes a table with its row numbers, and the writer quotes figures from those tables and cites the sheet and rows. For a `multi_source_report` use case do not add a calculation step of your own (a `custom` component, pandas code) to the blueprint. Put what the figures need into the section's `instructions` instead: which sheet or table is authoritative, the formulas, the rounding. Add a separate calculation step only when the user asks for one and has given the formulas and the file's layout (sheet names, the row that holds the column headers, the column names). Ask for these; do not assume them. Code written without seeing the file reads the first row as the header, and a workbook with a title or metadata rows above its header then yields no figures or stops the run (UC04, 5 Nov 2026). If such a step is added, it finds the header row by the column names, and when it finds no matching table it leaves the figures to `ReportWriter` instead of writing "unavailable" or exiting.

If the module's `input_artifact_types` and `output_artifact_types` match the use case, select it and note the components it contains (from `uses_components`). Stop here unless the user needs custom control over individual steps.

Both sides of that match matter. `input_artifact_types` must cover **every** input kind the case
has, and `output_artifact_types` must be the shape the user asked for -- a mixed-source case whose
output is a structured record with citations matches no module today (the per-kind modules read one
kind; `MultiSourceReportGenerator` reads the mix but writes prose), so it composes from components.

**Owner of a document index.** gaik's `VectorStore`, `PgVectorStore` and `RAGWorkflow` take an
`owner`, and the generated packages refuse an index without one. Documents that belong to one user
get that user's id; documents meant for everyone go into an index of their own with one common
owner, or nobody finds them. A fixed owner is for an index the package fills itself: rows that name
no owner are left out without an error, so an index filled earlier or by another program is indexed
again or read without an owner. Ask which of these it is when the solution reads an index it does
not fill. The owner is a filter inside gaik, not access control to the database or the folder.

**Step 2 -- Compose from components when no module fits**

If no module covers the full chain, or the user needs to skip/add/reorder steps, select individual components by matching each transformation step against `input_artifact_types` and `output_artifact_types` in the registry. Use `best_for` and `known_limitations` to choose between alternatives. Common reasoning:

- Input is audio → `Transcriber` produces the transcript. **Finnish audio → set `Transcriber(enhanced_transcript=True)` (Finnish-tuned two-pass enhancement, run internally) — do NOT add a separate `TranscriptEnhancer` step.** Not when the blueprint allows no external model API (`external_model_api_allowed: false` or `local_processing_required: true`): enhancement sends the transcript to a chat model, so the PoC templates turn it off there. They turn it off by default on the organisation's own Whisper server too (`whisper_local`, also when a test run is given one). Hand-wired code does the same with `enhanced_transcript=transcript_enhancement(config, audio_config)` from the PoC's `provider_config.py`; set `transcript_enhancement: true` at the top level of `config.yaml` only when the user asks for it knowing that the text then goes to a cloud model. For non-Finnish audio, leave it off and flag that enhancement would need prompt customisation. Use a standalone `TranscriptEnhancer` only to enhance an existing text transcript (no audio step).
- Input is audio **and** timestamps or speaker labels are required → see the provenance override above: speaker labels → `Transcriber(transcription_model="whisper_local", diarization=True)`, timestamps only → `ParallelTranscriber(response_format="srt")`. The hosted models (`whisper`, `whisper-1`, `gpt-4o-transcribe`) return plain text — `Transcriber` populates `.segments`/`.srt_content`/`.vtt_content` on the `whisper_local` path only, and silently ignores `diarization` on every other model.
- Long media (roughly > 25 min) or bulk throughput matters → `ParallelTranscriber` (FFmpeg chunking, parallel calls) instead of `Transcriber`; note it has no Finnish enhancement.
- Input is a PDF/DOCX that must become text before any other step → add an explicit parser step. `DocumentsToStructuredData` and `RAGWorkflow` already parse internally, so only add a parser when neither module is selected. There is no single default parser — choose by capability:

  | Need | Parser | Why |
  |---|---|---|
  | Page-level citations from a text-layer PDF, at the lowest cost | `PyMuPDFParser`; call `parse_document(path, use_markdown=False)` | Structured mode inserts explicit `=== PAGE N ===` markers and per-line `[x:,y:]` position tags into `text_content`. It is local and makes no model calls. The position tags add noise, so extraction must tolerate or remove them. Preserve `(file_name, page_number, page_text)` through downstream steps. It has no OCR, so scanned PDFs may produce empty or incomplete text; empty extraction logs a warning but does not raise an exception. |
  | Page-level citations from a scanned, image-based, or visually complex PDF | `VisionParser(use_context=False)`; call `convert_pdf(path, clean_output=False)` | This is the only parser returning a native `list[str]` with one item per PDF page. Page number is the list index plus one; the caller must add the filename. `clean_output=True` merges the pages into one list item and destroys page-level attribution. For strict grounding, use `use_context=False` so text from the preceding page is not supplied while parsing the current page. Preserve `(file_name, page_number, page_text)` instead of joining the list. |
  | Cross-page table continuity with page-level citations | `VisionParser(use_context=True)`; call `convert_pdf(path, clean_output=False)` | Previous-page context can help continue split tables while retaining separate page outputs. However, the model sees the preceding page's final 500 characters, so strict page attribution becomes less certain. Flag this tradeoff when citations must identify exactly where each statement appeared. Preserve `(file_name, page_number, page_text)` instead of joining the list. |
  | Standalone image such as PNG, JPG, WEBP, or TIFF | `VisionParser`; call `convert_image(path)` | This is a different method from `convert_pdf()`. It returns one Markdown `str` and has no `clean_output` parameter or page concept. The source can be attributed to the image filename, but not to a page number. |
  | Complex tables or layouts spanning pages, without page provenance | `MultimodalParser` | The whole PDF is supplied in one request, allowing the model to reason across pages. The current API returns one flattened `ParseResult.clean_markdown` value and has no per-page mode. |
  | Layout- and OCR-oriented local parsing, without page provenance | `DoclingParser(enable_ocr=True)` | Runs Docling locally with OCR and table-structure processing. Its public return value contains one flattened `text_content` string; the page information available inside Docling's internal document object is not exposed by this parser. |
  | Figures and diagrams must be described at their document positions | `VisionPlusParser` | Combines Docling layout processing with vision-generated image descriptions inserted into the Markdown. `metadata.pages_with_images` identifies pages containing detected images, but arbitrary text is not mapped to pages. Do not use it for text-level page citations. |
  | Fast, free parsing of a text-layer PDF when page provenance is unnecessary | `PyMuPDFParser`; call `parse_document(path, use_markdown=True)` | Uses no model calls and extracts the PDF text layer locally. It has no OCR; scanned documents may return empty or incomplete `text_content` -- check the returned `content_length`/`word_count` fields rather than assuming success means real content. |
  | Word `.docx` documents | `DocxParser` | Extracts paragraphs and tables with `python-docx`. A DOCX file is reflowable and has no stable page model, so reliable `file_name\|page_number` attribution cannot be recovered. A legacy binary `.doc` (Word 97-2003) is not supported: `python-docx` cannot open it, so `DocxParser` refuses it with `FileTypeMismatchError` saying to save it as `.docx`, and `is_supported_file()` returns False for it. gaik has no conversion step. |
  | Docling parsing offloaded to a remote GPU service | `DoclingApiClientParser` | Performs remote Docling-style parsing. It returns `dict["parsed_markdown"]`, unlike local `DoclingParser`, which returns `dict["text_content"]`. It requires `api_base` and `password`; generated code may read these from `DOCLING_API_BASE` and `DOCLING_API_PASSWORD`, but GAIK itself has no environment fallback. Remote `metadata` is undocumented, so page provenance must not be assumed. Ask whether the endpoint is available before selecting it. |

  **No parser other than `VisionParser` (called with `clean_output=False`) or `PyMuPDFParser` (called with `use_markdown=False`, text-layer PDFs only) can support `file_name|page_number` citations.** If a use case needs page-level citations and the source is a `.docx`, that requirement cannot be satisfied by any current parser -- flag it as a gap (e.g. cite by paragraph index or section heading instead) rather than silently picking the closest parser. Here `file_name` is the parser's output field; when the pages go on to `AnswerGenerator(citations=True)`, put them on each chunk as `metadata["document_name"]` and `metadata["page_number"]` (those exact keys): the generator builds `[document_name, page X]` from them. A page under another key, such as `page`, gives `[document_name]` with no page, and a name under another key, such as `file_name`, leaves the bare reference `[N]`.

  Return shapes differ and are a common PoC failure: `VisionParser` → `list[str]`; `PyMuPDFParser`/`DocxParser`/`DoclingParser` → `dict` with `text_content`; `VisionPlusParser`/`DoclingApiClientParser` → `dict` with `parsed_markdown`. Check the reference card's `returns` before writing the step.
- Text/transcript → structured JSON → `Extractor`
- Extracted fields that people read as a Word file, with no model call → `FieldsToDocx().write(record, path, title=..., labels=..., trace=..., appendix=...)` after the `Extractor`: one record per file, a label and value table, an evidence column when `SourceTracing` checked the values (pass its report as `trace`), and the source text or transcript as an optional appendix (`fields-to-docx` extra). A report written as prose sections → `ReportSynthesizer` or `ReportWriter` instead.
- Input is a website or web pages → `WebScraper(allowed_domains=[...])` crawls them into Markdown (`crawl(start_url, max_pages=..., max_depth=..., include_patterns=[...])`, or `scrape(url)` for one page). Feed `CrawlResult.to_model_text()` (the pages marked as data) to `DataExtractor` as one document and ask for the source page URL from its `Source:` lines, or index the pages for RAG. It reads HTML only (linked PDFs need a parser step), stays inside `allowed_domains` (required; `allow_any_domain=True` only when the operator chooses the URLs) and obeys robots.txt; a site that builds its content with JavaScript needs `render_js="auto"` and the `web-scraper-browser` extra.
- Question answered by searching public websites with verified verbatim quotes (standalone or as an extra source for `ReportWriter`) → `WebResearcher(config, mode="searxng" | "openai" | "claude")` with `ResearchRequest(instructions=..., domains=[...])` (`web-research` extra; `claude` mode also needs `llm-anthropic`; `searxng` mode needs a SearXNG instance with JSON enabled via `SEARXNG_URL`). Every cited page (HTML or PDF) is fetched with `WebScraper`/PyMuPDF and quotes are verified in code; call `result.save_source_document(dir)` or `result.save_sources(dir)` to feed `ReportWriter`. Keep confidential text out of instructions because queries go to the search service. For the same reason it conflicts with `local_processing_required`, even with a local model, and needs the data owner's approval when `external_model_api_allowed` is false. Use `WebScraper` instead when the URLs to crawl are already known. The wizard's sandbox has neither the `web-research` nor the `web-scraper` extra: a PoC that must run there takes a web search as an external service with a fallback (Step 2b) instead.
- Image or visually complex PDF → `VisionExtractor` (note: could be more expensive; flag cost tradeoff — see accuracy override above)
- Document type detection needed → `DocumentClassifier`
- Text or PDF/DOCX classification where calibrated confidence, low cost and speed matter, and the text may leave for TypeSafe (US) → `JevClassifier` (needs a gaik-decide key; text only, no image input, no written reasoning). Keep `DocumentClassifier` for images, written reasons, or content that must stay with the chosen LLM provider. Never add both for the same classification step.
- Natural-language questions over already-structured data → a text-to-SQL agent, **not** a parser/extractor/RAG chain: data in a PostgreSQL database → `PostgresAgent`; data in CSV/Excel/Parquet/JSON files → `TabularAgent` (loads files into DuckDB, one table per Excel sheet, handles messy report layouts). Both answer read-only analytical questions (aggregation, filtering, joins) and expose the SQL used; neither produces charts or statistical models.
- Mixed source files (PDF with a text layer, DOCX, XLSX/CSV, TXT/MD, recordings, images) → Markdown texts with per-file provenance and a primary/secondary class → `SourceNormalizer`. Normalized sources + section specs → section-bound fact units with verbatim quotes, missing required items and source conflicts (`structured_json`) → `KnowledgeCurator`. Curated knowledge → reviewed report sections, `report.md`/`report.docx` → `ReportSynthesizer`. These are the three stages `ReportWriter` runs; compose them yourself only when a stage must be skipped or replaced (e.g. the curated knowledge itself is the deliverable, or the knowledge is written by hand).
- A spreadsheet (`.xlsx`, `.csv`) that must be read as text, with the sheet and row of every value citable, to feed an `Extractor`, a report or a RAG chain → `SpreadsheetParser` (local, no model call; returns Markdown tables with a `Row` column). Questions answered from the data itself → `TabularAgent`; mixed files → `SourceNormalizer`, which calls this parser
- Any generated text (summary, minutes, report section) must be fact-checked and **corrected** against reference material, with an auditable edit log → `DraftReviewer` (exact search-and-replace edits; returns the repaired text). Use `LLMJudge` instead when the goal is a score or pass/fail verdict rather than a corrected text. Do not add `DraftReviewer` after `ReportSynthesizer`/`ReportWriter`, which already use it.
- Output validation required → `LLMJudge` (extraction patterns only — see Step 3)
- Each extracted value must be shown with the quote it came from, so that a reviewer can check it quickly, or an audit trail of where each value came from → `SourceTracing` after the extraction step (extraction patterns only — see Step 3). It works around `Extractor`/`DataExtractor`, `VisionExtractor`, `DocumentsToStructuredData` and `AudioToStructuredData` and never replaces them.

**Step 2b -- Needs outside GAIK (external services)**

When the registry and the reference cards have no component for a need (no entry whose artifact types and `best_for` cover it: a business register lookup, a currency rate, sending e-mail), do not stretch a component to fit and do not invent a GAIK capability. Instead:

1. **Name the external API or framework** that meets the need, and its Python package if it has one, and say plainly that it is outside GAIK. Name only a service you know exists; if you are not sure one does, say so.
2. **Explain what the user needs for it**: an account and an API key, the cost (free tier, price per call, subscription), the terms of use, what the PoC would send to the third party, and whether `governance.data_handling` allows that. A service that receives the case's data conflicts with `local_processing_required`, and needs the data owner's approval when `external_model_api_allowed` is false. A library that runs locally sends nothing; say so.
3. **Ask whether they can provide it**, and wait for the answer.
4. **Record it** in `technical_spec.external_services`, one entry per service, with their answer in `user_can_provide`:

   ```json
   "external_services": [
     {
       "name": "Tavily web search",
       "purpose": "Finds recent public news about the supplier named in the invoice",
       "python_package": "tavily-python>=0.5",
       "env_vars": ["TAVILY_API_KEY"],
       "docs_url": "https://docs.tavily.com",
       "data_sent": "The supplier's company name, as a search query",
       "user_can_provide": true,
       "fallback": "The supplier news field is left empty"
     }
   ]
   ```

   `python_package` is one plain PyPI requirement (a name, optional `[extras]` and version specifiers, no spaces): users install the file with `pip install -r`, so the blueprint refuses a URL, a path, a pip option or an environment marker. It also refuses a project the PoC installs for itself (`gaik`, `pydantic`, `python-dotenv`, `pyyaml`, `reportlab`), which a service's line would pin against the PoC. `env_vars` are the service's own UPPER_CASE names: the blueprint refuses gaik's own (`GAIK_*`, `LLM_PROVIDER`, `TTS_ENDPOINT`, `TYPESAFE_*`, the transcriber's settings and the rest), a model provider's (`AZURE_*`, `OPENAI_*` and the rest) and the network and installer settings (`HTTPS_PROXY`, `SSL_CERT_FILE`, `PIP_*` and the like), which would route the model calls through the service. `data_sent` says what leaves; for a library that runs locally write `"none"` and nothing more (`"nothing"` and `"no data"` count the same). Any other wording counts as data sent, also one that starts with "none" ("None of the documents; the query goes to the service"), so with `local_processing_required` the validator refuses it. `fallback` is what the PoC does without the service, as in the sandbox, which has no key for it.
5. **A need the user cannot meet** keeps its entry with `user_can_provide: false` and goes to `assumptions` as an open item ("Web search is not available yet; the supplier news field stays empty", `impact: component_selection`). Tell the user what the PoC will do without it.

Give the service its own workflow step with `component: "custom"`, listed in `components.custom_components`, so that the diagrams and the documents show it. `technical_spec.integration_targets` is something else: where the approved result is sent, which the PoC does not call.

**A service added or changed after Gate 2 is approved** (a new entry, another `data_sent`, another package or key) changes what the user approved: a new third party gets data. In the web app, call the `reopen_gate` tool for Gate 2 before you make the change, then present the change at Gate 2 again; elsewhere, show the change and ask the user to confirm it before you go on. The server notices such a change on its own only after Gate 3 is approved.

**Step 3 -- Add review aids when appropriate (`SourceTracing`, `LLMJudge`)**

**Skip this step entirely when `pattern == multi_source_report`.** `LLMJudge` validates structured extraction output against a schema, and `SourceTracing` links extracted values to quotes; neither has a meaningful role when the output is a narrative report. Never include them in a report-writing pipeline. `ReportWriter` already fact-checks every section with its built-in `DraftReviewer` and its curated facts carry verbatim quotes; for `human_review == yes` or accuracy-critical reports, tighten that review instead (keep `strict_review` on, its default, and add a separate `reviewer` model — see its card's `spec_settings`). RAG patterns are unchanged: answers cite their sources with `AnswerGenerator.citations`.

For all other patterns, when the pipeline has an extraction step and `human_review` is yes or conditional, or the user wants output checking or evidence, there are two review aids, and they do different jobs:

- **`SourceTracing`** links every extracted value to a short verbatim quote in the source (and, for PDFs, to its position on the page), then compares the value with the quote and gives a verdict (verified / check / reworded / unchecked). It is plain code: no second model call, only the quote tokens added to the extraction output. It needs the model to copy quotes, and it shows the reviewer where to look.
- **`LLMJudge`** has a second model read the source and score each field. It costs one more model call, and it can catch a value that is in the text but wrong for the question. Note its limitation: it is not a substitute for human review in safety-critical workflows.

Choose them like this:

1. **Ask once**, with both recommended: "Which checks should help your reviewer? (a) Source tracing and LLM judge (recommended): every value links to its quote in the source, and a second model scores each field. (b) Source tracing only: cheap and deterministic. (c) LLM judge only: a second model flags values that look wrong. (d) Neither: the reviewer reads the output unaided." State the cost of each in plain words. Ask it with the other Step 4 questions, not as a separate round.
2. **Do not ask** when the user has already said what they want: use that. When the requirements ask for evidence — for example "cite the source", "show where each value came from", "audit trail", "traceable to the document", a regulated or audited domain — add `SourceTracing`.
3. **No user to answer** (the wizard runs unattended): add `LLMJudge` when `human_review == yes` (what this step has always done), and add `SourceTracing` as well when the requirements ask for evidence. When `human_review` is no, add `LLMJudge` only if the user explicitly wants output quality checking.

Order in the workflow: extraction → `SourceTracing` → `LLMJudge` → the `human_review` step. Tracing comes first because it is cheap and needs no model, and the reviewer sees both sets of flags. Record the choice by the steps the blueprint contains; a `SourceTracing` step takes `source_text` and `structured_json` and produces a `validation_report`, with `source = "text"` or `"files"` in its `parameters` (see its card). `SourceTracing` composes around the extraction step or module — keep that step, never replace it — and for `AudioToStructuredData` and `DocumentsToStructuredData` the PoC must pass the schema and requirements itself (see the card). A judge step takes the source it checks against as well as the `structured_json`: for `LLMJudge` the `transcript`, `enhanced_transcript` or `parsed_text` (`AudioToStructuredData` and `DocumentsToStructuredData` list theirs among their outputs), or the `pdf` or `image` itself for its `validate(source_pages=...)`, which is all `LLMJudgePanel` has. With `validation.hallucination_check: true` the validator refuses a judge step without one (rule 14).

The fixed PoC templates for audio and document extraction inject `SourceTracing` (like `LLMJudge`): the generated `run_poc.py` asks the extractor for the quotes before the run, checks the values against the text it read afterwards, writes `output/<input>_source_trace.json` and prints what a reviewer should look at. The schema must exist for that, so on the first run, when the pipeline generates the schema, tracing is skipped with a note; the next run traces. The RAG template has no extraction step and does not inject it. Any other block the fixed template does not cover (for example `DocumentClassifier` or `DraftReviewer`) still makes the scaffolder use the `_generic` template: the generated `run_poc.py` then has a labelled block per step with the card's reference calls, and you wire the evidence request on the extractor call and the check yourself from the card's recipe. Tell the user when that happens.

`SourceTracing` is not a confidence score: `VisionExtractor.include_verification` is the model's own rating of a value, not evidence, and the two can be used together.

**Step 4 -- Configure component options**

Every selected component exposes behaviour-changing options. Read each selected component's reference card in `registries/component_reference_cards.json` and look at its `options` array — each option has a `default`, an `effect`, a `selection_relevant` flag, and an `infer_from` hint telling you which requirement drives it. For each option:

- **Infer it** from the requirements you collected in Phase 2 whenever the `infer_from` rule applies. Examples:
  - `language == Finnish` + audio → `Transcriber.enhanced_transcript = True`
  - timestamps or speaker labels required → `Transcriber.transcription_model = "whisper_local"` (+ `local_api_base`, `local_api_key`); timestamps alone are cheaper via `ParallelTranscriber.response_format = "srt"`
  - multiple speakers / meeting / interview **and** whisper_local selected → `Transcriber.diarization = True`, then ask for `speaker_count` (exact) or `min_speakers` + `max_speakers` (range)
  - `human_review == yes` or `confidence_required` → `VisionExtractor.include_verification = True` (a confidence rating, not evidence; evidence is `SourceTracing`, Step 3)
  - queries mix exact terms with concepts → `Retriever.hybrid_search = True`
  - the index only has to serve a PoC or a small collection and no database should be set up → `VectorStore(persist=False)` (`persist=True` keeps a local Chroma index between runs); a shared or production index, or keyword search next to similarity search → `PgVectorStore`
  - results must be re-sortable by a business field (date, price, priority), or several ranked lists must be merged into one → add `Ranker` (`order_by(field=..., direction="asc"|"desc")`, `fuse(*lists, weights=...)`). Note `Ranker` returns `list[tuple(Document, float)]` while `Retriever` returns `list[Document]` — use `Ranker.to_documents()` when handing results to `AnswerGenerator`. Do **not** add `Ranker` merely to rank one list from `PgVectorStore.search_hybrid()`, which already fuses with RRF server-side
  - citation/traceability requirement on answers from retrieved documents → `AnswerGenerator.citations = True` (or `RAGWorkflow.citations = True`); on extracted field values (the user wants each value linked to its quote in the source) → add `SourceTracing` (Step 3), not a RAG option. The blueprint's `traceability` section is a different thing: it maps requirements to components
  - scanned/image PDFs → `DoclingParser.enable_ocr = True`, or `DocumentsToStructuredData.parser_choice = "docling"` (the accepted literals are `vision_parser`, `docling`, `pymupdf`, `docx` — only the first carries the `_parser` suffix; the registry component *ids* `docling_parser`/`pymupdf_parser`/`docx_parser` are a different namespace and raise `ValueError` if passed here)
  - access controls on a database → `PostgresAgent.table_allowlist = [...]` (required for every `PostgresAgent`: the tables the agent may read; collect them before the completeness gate)
  - source spreadsheets are human-facing reports (title rows, subtotals) → `TabularAgent.layout_inference = "auto"` (default; clean machine exports → `"never"` to skip the layout LLM call)
  - `ReportWriter`: its behaviour knobs are `ReportSpec` fields, not constructor or `run()` kwargs, so its card lists them under `spec_fields` and `spec_settings` (same shape as `options`) — read both. `strict_review` stays `True` (the default: a reviewer edit that cannot be applied stops the run), set explicitly while the PoC pins any gaik release before 0.12.0 (0.11.1 and older); `False` only when the user accepts a report with unresolved reviewer corrections that a person reads in `report/review_log.json`; `human_review == yes` or accuracy-critical → also a separate `reviewer` model; `.docx` output requested → `docx = True` (needs the Pandoc binary; otherwise `docx = False`); audio sources → `transcription_language` from the input language and a `transcription` model; the report must read as an independent text with no source references (customer-facing, or the user says not to cite files or recordings) → `citations = False`, otherwise leave the default `True`
- **Ask the user** when an option is `selection_relevant` but cannot be inferred from the requirements.
- **Conditional options**: when an option's `infer_from` field encodes a condition (e.g. `"diarization_required → ask for speaker count"`), only surface that option — either by inferring or asking — when the condition holds. If the condition does not hold, leave the option at its default silently.
- **Record** every chosen non-default option in the corresponding `workflow.steps[].parameters` so the PoC scaffolder and BPMN reflect it.

**Avoid redundant components (subsumption rule).** A card / registry entry may list `subsumes` or `uses_components`. If a capability is already provided internally by a selected component or module, do **not** add the inner component as a separate step:

- `Transcriber(enhanced_transcript=True)` subsumes `TranscriptEnhancer` for audio — never add both.
- A module (`AudioToStructuredData`, `DocumentsToStructuredData`, `RAGWorkflow`, `ReportWriter`, `MultiSourceReportGenerator`) subsumes its `uses_components` — never add those as separate steps; configure the module's own options instead (e.g. `parser_choice`, `citations`, the `ReportWriter` spec settings).
- `SourceNormalizer` subsumes the parsers, `Transcriber` and `VisionParser` it dispatches to; `ReportSynthesizer` subsumes `DraftReviewer`.

`validate_blueprint.py` emits a Rule-12 warning if a redundant sub-component slips through; treat it as a prompt to consolidate.

**Step 5 -- Present selection to the user**

Show the transformation chain and the selected components, each with a plain-language rationale **and the options you set**:

```
Transformation chain:
  audio_input → raw_transcript (enhanced) → structured_json → validated_output → approved_report

Selected:
  Module: AudioToStructuredData
    (contains, internally: Transcriber + TranscriptEnhancer + SchemaGenerator + DataExtractor)
    options: enhanced transcription is on (language is Finnish)
  + SourceTracing  (reason: the supervisor sees the quote behind each value and where it sits in the source)
  + LLMJudge  (reason: human_review=yes; pre-screens output before supervisor review)

Why not a separate TranscriptEnhancer step? The Transcriber/module already enhances Finnish audio internally.
Why not VisionExtractor? Input is audio, not an image or scanned document.
Why not RAGWorkflow? Output is structured JSON, not a free-text answer.
```

For each non-default option in the summary, show three things: the value set, why it was set (the `infer_from` trigger), and a brief description of its effect (from the card's `effect` field). Example: `enhanced_transcript = True  (language is Finnish → two-pass enhancement improves Finnish accuracy)`

Always explain why plausible alternatives were not selected when they exist, and which behaviour-changing options you set and why.

List each external service from Step 2b apart from the GAIK components, as outside GAIK, with what it receives and whether the user can provide it.

**Step 5 -- User confirmation**

Ask: "Does this selection look right? Should I add, remove, or change anything?"
Apply any requested changes before proceeding.

---

## Phase 6: Artifact Declaration and Blueprint Assembly

**Start from the template, not from scratch.** Read `templates/blueprint_template.json` for the exact structure (every top-level section, the artifact shape, the workflow-step shape). Also read the example blueprint in `examples/` that most closely matches the use-case pattern — `incident_reporting_blueprint.json` (audio→structured), `document_extraction_blueprint.json` (document→structured), or `rag_workflow_blueprint.json` (RAG). Use it as a worked reference for how artifacts, steps, and traceability fit together.

Then fill the template in:

1. **Declare all artifacts** (inputs → intermediates → outputs) with correct `source`, `optional`, `final_output`, and `produced_by` fields. Remember: `source: "user_upload"` artifacts must NOT have `produced_by`; `source: "generated"` artifacts MUST have `produced_by` pointing to the step that creates them. `optional` is required on every artifact.
2. **Build workflow steps** from the transformation chain: one step per transformation, typed as `user_task`, `automated_task`, or `human_review`. Artifact types on each step's inputs/outputs must be compatible with the component's `input_artifact_types`/`output_artifact_types` in the registry.

   **Critical: separate notification (AI lane) from review (human lane).** A common mistake is to create one `human_review` step that conflates two actions — e.g. *"Deliver report to supervisor and they review it"*. This places a system-delivery action in the reviewer's swimlane in the BPMN. Instead, create two explicit steps:
   - An `automated_task` (no component required) for the delivery/notification — e.g. *"Send report to supervisor"*. If `integration_targets` is set, the BPMN enrichment will also automatically add a Send Task for the system submission; this notification step covers the human notification.
   - A separate `human_review` step for the reviewer's actual decision — e.g. *"Supervisor reviews and approves"*.
   The BPMN generator places `automated_task` steps in the GAIK AI System lane and `human_review` steps in the reviewer's lane — so only the correct lane gets each action.

   Each step can also carry a `description` (up to 2000 characters, shown as the task's documentation in the BPMN) and a `performed_by`: the id of a `business_process.participants` entry, whose lane then holds the step. Leave `performed_by` empty for the default lane of the step's type; the validator refuses an id that names no participant (rule 16; with no participants it accepts the derived lane ids `system`, `reviewers` and `users`). Each artifact can carry a `label` (up to 200 characters), the display name of its data object in the BPMN; empty means a name derived from the artifact.
3. **Provide required parameters**: if a selected component lists `required_parameters` in the registry, include them in the step's `parameters`. For schema and prompt paths always use the fixed convention: `"schema_ref": "schemas/output_schema.py"` and `"requirements_ref": "schemas/output_schema_requirements.json"` -- do NOT invent use-case-specific schema filenames (e.g. `maintenance_ticket_schema.py`). The scaffold always generates `output_schema.py` regardless of the schema class name inside it.
4. **Set `depends_on`** so the step order is explicit and acyclic.
5. **Record all assumptions** you have made so far, in the `assumptions` array.
6. **Fill `governance.data_handling`** using the answers to question 6 (privacy constraints). If `contains_personal_data` or `output_sensitivity` are unknown, set them to `"unknown"` and note this will block production packaging in V3. These flags decide the providers: with `external_model_api_allowed: false` or `local_processing_required: true`, every stage the PoC uses needs a local endpoint (`whisper_local` for audio, or `openai_compatible`/`litellm` with a `base_url` on `localhost` or on a host the user lists in `models.local_endpoints`). The validator (rule 13) and the scaffolder refuse anything else, and such a blueprint never gets the default provider. List a self-hosted server's host name (no scheme or port) in `models.local_endpoints`; plain http is accepted only for those hosts and `localhost`. A public IP address, `0.0.0.0` and the host of a cloud model API gaik calls (`api.openai.com`, `*.openai.azure.com`, `aitta-api.csc.fi`, ...) are refused there; list a server of the user's own on a public IP address by its DNS name. A public domain name cannot be checked, so ask the user whether each listed host is a server they run themselves. Set `models.provider` explicitly: without it the PoC gets the default `azure`, and the validator and the scaffolder say so. Set `models.allow_provider_fallback: true` only when the user asks for a stage without a provider to fall back to the top-level provider at run time. The validator also checks each external service against these flags (rule 15).
7. **Set `package.output_dir`** to the user's chosen directory.
8. **Validate providers, models and capabilities for each stage** before writing `blueprint.models`:
   - Use canonical providers `openai`, `azure`, `anthropic`, `anthropic_foundry`, `google`, `vertex`, `aitta`, `openai_compatible`, or `litellm`. Existing `azure_openai` blueprints remain accepted as an alias for `azure`. Native Anthropic on Microsoft Foundry uses `anthropic_foundry`; it is not an Azure OpenAI chat deployment. Native Vertex uses Google Cloud project/location and credentials, while `google` uses a Gemini API key.
   - **Default text model**: when no preference is given for OpenAI/Azure, start with `gpt-6-luna`. Check the current official catalog and the user's account/deployment before a paid call; an Azure deployment can have a different name. Other providers need a model from their own catalog. Do not claim any model is universally available, infer a model from a provider name, or silently switch providers after a failed request.
   - **Provider of a PoC that runs in the wizard's sandbox: `azure`, unless the user names another.** The sandbox holds only the Azure OpenAI credentials (`AZURE_*`), so a stage on `openai` or any other provider has no key there and the run stops at its first model call (UC03 and UC04 did, 5 Oct 2026, after the agent recorded "ASSUMPTION: provider OpenAI" for a case that did not name one). When the user does not state a provider, choose `azure` for every stage and say so; do not pick `openai` as a neutral default. When the user names a provider the sandbox cannot serve, record it, tell them the PoC will not run in the sandbox as it stands, and ask. As a last resort, in the sandbox only, the generated `provider_config.py` moves a stage whose provider has no key to `azure` when Azure credentials exist, drops that stage's model names (they belong to the other provider) and prints a warning: that makes the run possible, it does not make the choice right.
   - Keep a shared `models.provider`/`extraction_model` only as a fallback. Use `models.transcription_config`, `parser_config`, `extraction_config`, `embedding_config`, `answer_config`, and `judge_config` for independent stage choices. These dictionaries contain provider, model/deployment and nonsecret settings such as `base_url` or `model_family`; never put API keys or tokens in the blueprint, generated files, prompts or conversation. The generated `config.yaml` stores `stages.transcription`, `parser`, `extraction`, `embedding`, `answer`, and `judge`. Generated Python calls `get_stage_config(config, '<stage>')` from `provider_config.py`; that helper builds each stage through `get_llm_config` using the selected provider's own credentials. A `models.<stage>_model` belongs to `models.provider`; when that stage's config selects another provider, put the model inside the config (the scaffolder refuses the mix). `openai` and `openai_compatible` stages both read `OPENAI_API_KEY`/`OPENAI_BASE_URL`, so the scaffolder refuses them in one PoC; give one of them a separately keyed provider instead.
   - **Capabilities**: text extraction/schema generation needs structured output; parsing images or visually extracting PDFs needs image input as well. Aitta and generic OpenAI-compatible chat endpoints do not automatically provide images, embeddings or audio. Select and test an actual supported model. An unsupported stage needs its own capable provider; do not reuse another provider's key or endpoint.
   - **Audio**: hosted Transcriber, ParallelTranscriber and TextToSpeech accept native OpenAI/Azure configurations only. Audio-to-text and speech deployments are separate from chat models. For Aitta/Google/Anthropic/LiteLLM text pipelines, provide a separate native OpenAI/Azure transcription config. The existing explicitly configured local-Whisper modes have their own endpoint and capability rules from Phase 5. For self-hosted Whisper set `transcription_model: whisper_local` in `models.transcription_config` (provider `openai` or `azure`) and have the user set `LOCAL_TRANSCRIBER_API_BASE` and `LOCAL_TRANSCRIBER_API_KEY` in `.env`; the generated PoC passes them to `Transcriber`. With `external_model_api_allowed: false` or `local_processing_required: true`, transcript enhancement is off, the stage reads no cloud credentials, the endpoint must be on `localhost` or a host in `models.local_endpoints`, and either provider combines with a local `openai_compatible` stage. When external APIs are allowed, enhancement uses the stage's credentials, so an `openai` transcription stage cannot share a PoC with an `openai_compatible` stage; use `azure` for it. Without those credentials the PoC stops before the audio is uploaded and names the variables to set; a user without an OpenAI/Azure account turns enhancement off instead (`enhanced_transcript=False`, also passed to `local_transcriber_options`).
   - **Embeddings**: configure a separate embedding model/deployment, never the chat model. Anthropic/Foundry has no native embedding API; use another embedding provider. Aitta, custom compatible endpoints and LiteLLM require an explicit offered embedding model. Verify vector dimensions, use the same provider/model for ingestion and query embedding, and rebuild the collection when either changes.
   - **Optional backends**: add `gaik[llm-google]` for native Google/Vertex, `gaik[llm-anthropic]` for Anthropic/Foundry, or `gaik[llm-litellm]` for LiteLLM, alongside component extras. LiteLLM is an optional backend with an explicitly routed model ID such as `azure/<deployment>` or `openai/<model>`; do not add such prefixes to native provider model IDs. Generic OpenAI-compatible endpoints need an explicit `base_url` and model. Aitta uses CSC's documented `https://aitta-api.csc.fi/openai/v1` endpoint and may need its 600-second cold-start timeout.
   - **Endpoints**: Since gaik 0.11.0, a client sends its key only to the provider's own host, the address set in that provider's variable (`OPENAI_BASE_URL`, `AZURE_ENDPOINT`, `AITTA_BASE_URL`, `DOCLING_API_BASE`, `LOCAL_TRANSCRIBER_API_BASE`, `GAIK_DECIDE_URL`; plain http works for that address, with a warning outside a private network), this machine for a local model server, Docling or Whisper, and hosts listed in `GAIK_ALLOWED_ENDPOINT_HOSTS`. Anything else raises `EndpointNotAllowedError` (a `ValueError`) when the component is built. The generated PoC's `get_stage_config` also allows a stage address on this machine and the hosts in `models.local_endpoints`, over http too. Read service addresses from those variables. When the user's server is not a self-hosted one on their own network, have them list its host in `GAIK_ALLOWED_ENDPOINT_HOSTS` in `.env` (`http://host` for plain http) rather than in `models.local_endpoints`, which also counts it as local processing; never build that list from user input.
   - **Blocked replies**: Since gaik 0.13.0, a model call through gaik's provider layer (the `get_stage_config` configs a PoC passes) raises `ContentBlockedError` (a `RuntimeError` from `gaik.software_components.llm`; `.reason` is `content_filter` or `refusal`) when the provider's content filter blocked the request or the reply, or the model refused, instead of returning empty or partial output; it is not retried. A PoC that processes several files catches it per file and reports that file as blocked in its own words, never with `.refusal_text`, which can quote the document. Tell the user; do not switch providers on your own.
   - **Sampling and reasoning**: omit temperature (`temperature: null` for constructor parameters) for the default GPT-6 setup unless explicitly using a supported `reasoning_effort: none`. Recognized GPT-6/GPT-5.6 paths normalize incompatible sampling controls; do not describe every newer model as rejecting temperature unconditionally. GPT-6 supports `low`, `medium`, `high`, `xhigh`, and `max`; Sol/Luna also support `none`, Astra does not. Set `model_family` for a custom Azure deployment alias. PostgresAgent/TabularAgent drop their `0.0` default for GPT-6/GPT-5.6 automatically; pass `temperature=None` only for other reasoning deployments that reject it. SchemaGenerator is the exception to omitting temperature: keep its defaults, since with no effort its requirements parses send GPT-6 Sol/Luna and GPT-5.6 `reasoning_effort='none'` so their `temperature=0` applies (reasoning with free sampling dropped fields); give it an effort only when schema design should reason. For other model families and native Google/Anthropic, verify their own options rather than applying OpenAI rules globally.
   - Omit an unspecified reasoning effort rather than treating omission as guaranteed zero reasoning. With shared `api_config`, VisionExtractor/MultimodalParser read a configured effort from that dictionary; their legacy constructor defaults do not force that effort on the shared client. GPT-6 tool calling with reasoning requires the Responses API; the shared Chat Completions path does not make that combination available automatically.
   If a required provider, model or capability is unavailable, record the gap and resolve that stage's choice with the user before claiming the PoC is runnable.

Write the draft to a file in the user's output directory (e.g. `<output_dir>/use_case.blueprint.json`) and run the validator:

```bash
python scripts/validate_blueprint.py --blueprint <output_dir>/use_case.blueprint.json
```

If validation fails, explain each error in plain language and propose a fix. Apply the fix and re-validate before proceeding. Do not show the user raw validation output; translate errors into clear explanations.

---

## Gate 2: Workflow Validation

Save the validated blueprint to the user's output directory and generate **both** visual views in one step. `run_wizard.py` validates, generates `workflow.mmd` (Mermaid) and `workflow.bpmn` (BPMN), then saves `use_case.blueprint.json` (including `visualizations.bpmn_mapping`):

```bash
python scripts/run_wizard.py --blueprint <output_dir>/use_case.blueprint.json --output-dir <output_dir>
```

(To regenerate only one view after an edit: `python scripts/generate_mermaid.py ...` or `python scripts/generate_bpmn.py --blueprint <output_dir>/use_case.blueprint.json --output-dir <output_dir>`.)

Show the Mermaid diagram in the conversation and point the user to the BPMN visual blueprint:

```
Here is the workflow diagram (Mermaid):

[paste workflow.mmd content]

I also generated workflow.bpmn — the BPMN visual blueprint. It is the
standards-based business-process view (lanes, gateways, data stores, message
flows). Open it in bpmn-js, Camunda Modeler, or draw.io to see the full model.

Does the workflow look correct?
  - Are all the steps right?
  - Is anything missing or in the wrong order?
  - Should any step be added or removed?
  - Do the roles/lanes, hand-offs, and exception paths match your process?
  - The PoC may send its model keys to the hosts in models.local_endpoints:
    [list them, or "none"]. Are these all servers you run yourself?
```

The BPMN is the **visual blueprint**, derived from the JSON and linked by `visualizations.bpmn_mapping`. If the user requests changes — including business-level changes to lanes, participants, hand-offs, or exception paths — apply them to the blueprint JSON first (the `workflow`/`artifacts`/`business_process` sections), re-validate, and regenerate **both** diagrams. **Never edit the Mermaid or BPMN files directly.**

### Self-review before presenting Gate 2

Before you present the workflow, review the generated BPMN once against the requirements the user confirmed at Gate 1. The review finds process errors; it never approves Gate 2: the user does.

**The snapshot.** In the web app, call the `review_bpmn` tool with purpose `"review"`. It returns the diagram the user sees, drawn now from the current blueprint, its element mapping and that blueprint, under one digest. Elsewhere, review `workflow.bpmn` with `visualizations.bpmn_mapping` in `use_case.blueprint.json`, just after `run_wizard.py` wrote them. You have the XML, not a picture: claim nothing about layout or looks.

**What counts.** Only consequential process errors, each checked against what the user agreed:

- a required step is missing, or runs before the step whose output it needs;
- an approval or rejection route leads to the wrong place (a rejection that still produces and delivers the result, an approval that ends the case without it);
- a correction path does not return to the step that redoes the work, or loses the case;
- a required output is not produced, or not delivered to its target;
- a fork or join can deadlock (a parallel join waiting for a branch that may not run) or process the same case twice;
- a step sits in the wrong role (a human decision in the system lane, an automated step given to a reviewer the user did not name).

Respect the semantics already agreed: a branch to `"end"` stops the whole case and is no error when the user wants the case stopped; a loop the user described (resubmission, rework) is legitimate; where the user allowed automation, do not add a human review. An inclusive gateway, a loop or a repeatable step is no finding by itself.

**What to do with a finding.**

| Finding | Action |
| --- | --- |
| A clear error: you can name the violated requirement, the BPMN elements, a concrete path through them, and a correction in the blueprint | Correct it in the blueprint |
| Uncertain: the requirements allow more than one reading | Explain it to the user; change nothing |
| Cosmetic: names, layout, order of lanes | Leave it |
| A defect of the generator: the blueprint is right but the diagram is not | Report it; do not restructure the blueprint around it |

**The cycle.** Review once, make all clear corrections in one batch in `use_case.blueprint.json` (never in the BPMN), regenerate, then check once (`review_bpmn` with purpose `"verify"` in the web app). The check covers only the review's findings and any problem the corrections introduced, nothing new. Then stop. If something is still wrong, say so plainly, do not present the workflow as ready, and leave the decision to the user at Gate 2. Reaching the end of the cycle with an open finding is not a success. If the review finds nothing to correct, there is no verification. In the web app the server allows one review and one verification per cycle and refuses further rounds; a retry or a change to the files does not open a new one. A later request from the user to change the workflow does.

**Telling the user.** In the Gate 2 message, give a few lines in plain words, with the steps' ordinary names, not element ids: what you checked, what you corrected and why, and what is open for the user to decide. Report only on the snapshot you checked last: if the workflow changed after it, do not say it passed.

Once the user confirms:

```
Your blueprint has been saved to: <output_dir>/use_case.blueprint.json
Your Mermaid diagram has been saved to: <output_dir>/workflow.mmd
Your BPMN visual blueprint has been saved to: <output_dir>/workflow.bpmn
```

Ask: "Shall I scaffold the proof of concept now?" If yes, continue to Phase 10.

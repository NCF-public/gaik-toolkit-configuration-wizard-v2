# Solution Wizard instructions, phases 12 and 13: documents, Gate 4 and templates

Part of the wizard's instructions. SKILL.md comes first: its rules hold in this phase
too, and its table "Where each phase's instructions are" says when to read this file.

## Phase 12: Documentation Review

The documentation suite was generated at the end of Phase 10. By the time the user
reaches this phase (after Gate 3 and any refinements), the five docs already exist in
`<output_dir>/docs/`.

This phase has two jobs:

1. **If any blueprint changes were made during Phase 11 Gate 3**, regenerate and re-fill
   only the affected document(s) using the selective table in §11.1. Run `generate_docs.py`
   for those files and re-author their `<!-- AGENT: ... -->` markers.

2. **Confirm the complete output** to the user so they know everything is ready:

```
Your complete solution package is in: <output_dir>/

  use_case.blueprint.json  -- validated executable blueprint
  workflow.mmd             -- Mermaid workflow diagram
  workflow.bpmn            -- BPMN visual blueprint (open in Camunda / draw.io)
  poc/                     -- runnable proof of concept
  docs/
    genai_product_canvas.md     -- business overview
    technical_specification.md  -- components, workflow, schema
    user_guide.md               -- how to run the solution
    developer_guide.md          -- package structure and extension points
    evaluation_plan.md          -- metrics and test approach
```

3. **Offer the AI Act screening (optional).** Ask:

   > Would you like a preliminary EU AI Act screening of this solution?

   Put the question in your Phase 12 message itself, as its last paragraph above the line that
   tells the user to approve the gate: in the web session that is the Gate 4 (Handover) message.
   Ask it for every solution, in these words, as a question and not as a remark ("an optional
   screening is available", "ask me if you want one"). Do not judge whether this use case needs
   one, and do not call it low-risk or out of scope: that is what the screening is for. A user who
   approves the gate without answering has declined, and one who asks for it later gets it.

   If the user declines, the wizard is finished: nothing later depends on the screening. If they
   agree, load `<screening_dir>/SKILL.md` and follow it on `<output_dir>`. It screens the **intended
   deployment**, not the PoC, asks the user up to six questions the pack does not answer (the user may
   skip any or all), and writes `ai_act_screening.json` and `docs/ai_act_screening.md`. It reads the
   conversation of this session, so do not restate it.

   The screening only **proposes**. Show its result and its proposals by `route`; the user accepts,
   skips or ignores each one, and the wizard carries on either way:

   - **`route: wizard`** — a change to the solution. Ask which of these the user wants; the wizard
     requires none of them. For each accepted change, apply the blueprint-first rule of §11.1: update the
     requirements and the blueprint, re-validate, and regenerate the affected workflow diagrams,
     documents and PoC files. In the same blueprint change, store the facts the user gave in the
     screening under `business_spec.ai_act_context` (`role`, `affected_persons`, `decision_weight`,
     `sensitive_data`, `output_audience`, `deployment_scope`, each the user's answer), so a rerun does not
     ask them again. Record the change in `change_log` with the reason "AI Act screening".
   - **`route: organisation`** — training, notices, registration, internal policy. These do not change
     the pack; list them as the user's to-do list.

   "Required" in the screening describes a duty in the AI Act, not a gate in the wizard, and the wizard
   does not enforce it. A **High-risk** or even **Unacceptable-risk** result is information, not a stop: the brief
   states it plainly with the provision, and what to do about it is the user's choice. A high-risk result
   usually means the intended use carries extra duties, so do not change the requirements because of it.
   Never change the blueprint's wording to lower a classification while the real use stays the same. Do
   not ask again about a proposal the user skipped.

   After any change to the blueprint, the screening is outdated (see Constraints): mark it, mention it
   once and offer to rerun it. A rerun reuses `business_spec.ai_act_context`.

   With a screening, the package also holds:

   ```
     ai_act_screening.json        -- preliminary AI Act screening (data)
     docs/ai_act_screening.md     -- the same as a brief
   ```

---

## Phase 13: Promote to Template Library (gated, optional)

A validated hybrid PoC can be saved to the template library so the **same pipeline shape** is
reused deterministically next time -- no agent wiring required. This is **generalize-then-save,
never a copy**.

**When to offer it (the gate):** ONLY when BOTH are true:
- the pattern was `_generic` (a new custom/hybrid pipeline -- the scaffolder printed a `pattern_key`
  and a `template_save_path`), AND
- the user confirmed at Gate 3 that the output is good.

Never offer promotion for the three fixed patterns (`audio_to_structured`, `document_to_structured`,
`rag`) -- they already have library templates.

**Two triggers, same action:**
- (a) user-initiated: the user says *"save this to the template library."*
- (b) wizard-initiated (gated): after the validated run, ask
  *"This pipeline shape isn't in the template library yet. Do you want to save it as a reusable
  template so similar use cases reuse it automatically?"*

**The action -- generalize, then run the promotion checks:**

1. **Generalise** the validated `poc/run_poc.py` into a template candidate: copy it and replace
   every use-case-specific literal with the matching `${variable}` from the wizard's variable set
   (`${use_case_name}`, `${use_case_id}`, `${schema_name}`, `${language}`,
   `${llm_judge_section_generic}`, `${generic_input_loaders}`, `${generic_pipeline_skeleton}`, etc.).
   Keep every model stage as `get_stage_config(config, "<stage>")`: providers and models come from
   `config.yaml`, never from a `${...}` variable or the legacy `use_azure` flag. Keep all reusable
   structure (helpers, contract, step blocks) as-is. A template is reused for other customers,
   so it carries no customer content or personal data (Constraints): no value, name or quoted
   text from this case's material, in code or comments. Save this candidate as
   `<output_dir>/poc/run_poc.py.tmpl`.

2. **Validate + save** with the promotion script (it does the checks and refuses bad templates):
   ```bash
   python scripts/promote_template.py \
       --blueprint <output_dir>/use_case.blueprint.json \
       --candidate <output_dir>/poc/run_poc.py.tmpl
   ```
   The script enforces: no use-case tokens leak outside `${...}`; it fills cleanly; the filled
   output parses; model stages use `get_stage_config`; gaik imports resolve (on by default;
   `--skip-import-check` when gaik extras are missing); the pattern key is not already in the library.

3. **If the script rejects it**, tell the user honestly that the wiring is too use-case-specific
   to generalise cleanly, and keep it as a one-off rather than pollute the library. Show the
   specific rejection reasons.

4. **If it passes**, confirm where the template was saved and that future blueprints with this
   pipeline shape will reuse it automatically.

Do not promote without explicit user consent (trigger a or b).

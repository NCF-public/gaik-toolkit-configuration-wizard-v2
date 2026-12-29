"""The blueprint's governance flags decide which providers a PoC may use, a provider
fallback happens only when asked for and is logged, and the generated PoC prints
counts and file names instead of the extracted content unless --verbose is given."""

import ast
import importlib.util
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from solution_wizard.blueprint import Blueprint
from solution_wizard.scaffolder import (
    _build_generic_judge_section,
    _build_source_tracing_section,
    _build_variables,
    scaffold_poc,
)
from solution_wizard.validator import validate
from wizard_instructions import instructions_text

EXAMPLES = Path(__file__).parent.parent / "examples"
TEMPLATES = Path(__file__).parent.parent / "templates" / "poc"
LOCAL = {"provider": "openai_compatible", "base_url": "http://localhost:8000/v1", "model": "m"}


def _document(models=None, external=True, local=False, personal="no") -> Blueprint:
    blueprint = Blueprint.from_file(EXAMPLES / "document_extraction_blueprint.json")
    if models is not None:
        blueprint.models = models
    handling = blueprint.governance.data_handling
    handling.external_model_api_allowed = external
    handling.local_processing_required = local
    handling.contains_personal_data = personal
    return blueprint


def _rule13(result):
    return [issue.message for issue in result.errors if issue.rule == 13]


def _load(path: Path, name: str, folder: Path):
    copy = folder / f"{name}.py"  # the templates end in .tmpl, which the importer skips
    copy.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    spec = importlib.util.spec_from_file_location(name, copy)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- governance


@pytest.mark.parametrize(("external", "local"), [(False, False), (True, True)])
def test_a_blueprint_without_external_models_refuses_a_cloud_provider(tmp_path, external, local):
    blueprint = _document(external=external, local=local)  # the example uses azure_openai
    problems = _rule13(validate(blueprint))
    assert problems and all("'azure'" in p for p in problems)
    with pytest.raises(ValueError, match="governance"):
        scaffold_poc(blueprint, tmp_path)


def test_a_blueprint_without_external_models_never_gets_the_default_provider(tmp_path):
    blueprint = _document(models={"extraction_model": "m"}, external=False)
    problems = _rule13(validate(blueprint))
    assert len(problems) == 1 and "no provider is set for the extraction, parser" in problems[0]
    with pytest.raises(ValueError, match="default 'azure'"):
        scaffold_poc(blueprint, tmp_path)


def test_local_endpoints_satisfy_the_governance_flags(tmp_path):
    blueprint = _document(models=dict(LOCAL), external=False, local=True)
    assert _rule13(validate(blueprint)) == []
    poc = scaffold_poc(blueprint, tmp_path)["poc_dir"]
    config = yaml.safe_load((poc / "config.yaml").read_text(encoding="utf-8"))
    assert config["governance"]["external_model_api_allowed"] is False
    assert config["governance"]["local_processing_required"] is True
    assert config["allow_provider_fallback"] is False


def test_a_host_the_owner_lists_counts_as_local():
    models = {**LOCAL, "base_url": "https://llm.internal.example/v1"}
    assert _rule13(validate(_document(models=models, external=False)))
    models["local_endpoints"] = ["llm.internal.example"]
    assert _rule13(validate(_document(models=models, external=False))) == []


def test_a_missing_provider_is_reported_when_external_models_are_allowed():
    result = validate(_document(models={"extraction_model": "m"}))
    assert any(i.rule == 13 and "No provider is set" in i.message for i in result.warnings)
    assert _rule13(result) == []


def test_the_scaffold_says_which_stages_got_the_default_provider(tmp_path):
    notes = scaffold_poc(_document(models={"extraction_model": "m"}), tmp_path)["notes"]
    assert len(notes) == 1 and "default 'azure'" in notes[0]
    assert scaffold_poc(_document(), tmp_path / "named")["notes"] == []


def test_stages_with_their_own_local_provider_need_no_models_provider():
    models = {"parser_config": dict(LOCAL), "extraction_config": dict(LOCAL)}
    assert _rule13(validate(_document(models=models, external=False))) == []


def test_a_listed_host_may_use_plain_http_and_a_malformed_entry_is_named(tmp_path):
    models = {**LOCAL, "base_url": "http://gpu.lan:8000/v1", "local_endpoints": ["gpu.lan"]}
    blueprint = _document(models=models, external=False)
    assert _rule13(validate(blueprint)) == []
    scaffold_poc(blueprint, tmp_path)
    models["local_endpoints"] = ["http://gpu.lan:8000"]
    problems = _rule13(validate(_document(models=models, external=False)))
    assert any("must be a host name" in p for p in problems)


@pytest.mark.parametrize(
    "entry",
    [
        "8.8.8.8",  # a public IP address
        "134744072",  # the same address as one number
        "0x08080808",  # and in hex
        "8.8.8",  # a short form the resolver reads as 8.8.0.8
        "0.0.0.0",  # where a server listens, not a server
        "api.openai.com",
        "my-resource.openai.azure.com",
        "aitta-api.csc.fi",
        "europe-west4-aiplatform.googleapis.com",
    ],
)
@pytest.mark.parametrize("external", [True, False])
def test_local_endpoints_refuse_public_addresses_and_cloud_model_hosts(tmp_path, entry, external):
    """A listed host gets the stage's key over plain http and counts as local processing,
    so neither a public IP address nor a cloud model API host may be listed."""
    models = {**LOCAL, "local_endpoints": [entry]}
    problems = _rule13(validate(_document(models=models, external=external)))
    assert any(repr(entry) in p for p in problems), problems
    with pytest.raises(ValueError, match="local_endpoints entry"):
        scaffold_poc(_document(models=models, external=external), tmp_path)


def test_a_public_ip_address_refusal_says_to_list_the_servers_dns_name():
    models = {**LOCAL, "local_endpoints": ["8.8.8.8"]}
    problems = _rule13(validate(_document(models=models, external=False)))
    assert any("public IP address" in p and "DNS name" in p for p in problems), problems


def test_local_endpoints_keep_private_addresses_and_own_host_names(tmp_path):
    models = {
        **LOCAL,
        "base_url": "http://192.168.1.20:8000/v1",
        "local_endpoints": ["192.168.1.20", "10.0.0.5", "gpu.lan", "llm.example.org"],
    }
    blueprint = _document(models=models, external=False)
    assert _rule13(validate(blueprint)) == []
    poc = scaffold_poc(blueprint, tmp_path)["poc_dir"]
    config = yaml.safe_load((poc / "config.yaml").read_text(encoding="utf-8"))
    assert config["governance"]["local_endpoints"] == [
        "10.0.0.5",
        "192.168.1.20",
        "gpu.lan",
        "llm.example.org",
    ]


def test_the_refused_cloud_hosts_are_the_ones_gaik_sends_keys_to():
    endpoints = pytest.importorskip("gaik.software_components.endpoints")
    from solution_wizard.scaffolder import CLOUD_MODEL_API_HOSTS

    gaik_hosts = {host for hosts in endpoints.PROVIDER_HOSTS.values() for host in hosts}
    assert set(CLOUD_MODEL_API_HOSTS) == gaik_hosts


@pytest.mark.parametrize("external", [True, False])
def test_rule_12_suggests_transcript_enhancement_only_when_external_models_are_allowed(external):
    blueprint = Blueprint.from_file(EXAMPLES / "incident_reporting_blueprint.json")
    assert {"Transcriber", "TranscriptEnhancer"} <= {s.component for s in blueprint.workflow.steps}
    blueprint.governance.data_handling.external_model_api_allowed = external
    hints = [i.message for i in validate(blueprint).warnings if i.rule == 12]
    assert len(hints) == 1
    assert ("enhanced_transcript=True" in hints[0]) is external
    if not external:
        assert "stays off" in hints[0]


@pytest.mark.parametrize("external", [True, False])
def test_rule_12_suggests_no_enhancement_on_any_parent_when_external_models_are_forbidden(
    external,
):
    """AudioToStructuredData uses TranscriptEnhancer too, and the audio PoC keeps its
    enhancement off as well when the blueprint allows no external model API."""
    blueprint = Blueprint.from_file(EXAMPLES / "incident_reporting_blueprint.json")
    [step] = [s for s in blueprint.workflow.steps if s.component == "Transcriber"]
    step.component = "AudioToStructuredData"
    blueprint.governance.data_handling.external_model_api_allowed = external
    hints = [
        i.message
        for i in validate(blueprint).warnings
        if i.rule == 12 and "'TranscriptEnhancer'" in i.message
    ]
    assert len(hints) == 1 and "'AudioToStructuredData'" in hints[0]
    assert ("enable it via an option" in hints[0]) is external
    assert ("stays off" in hints[0]) is not external


def test_every_function_the_transcriber_cards_call_is_imported_by_the_generic_poc():
    """The cards are what an agent wires into the _generic skeleton; a helper it calls
    and the skeleton does not import stops the PoC at that line."""
    import json

    card = json.loads(
        (Path(__file__).parent.parent / "registries" / "component_reference_cards.json").read_text(
            encoding="utf-8"
        )
    )["Transcriber"]
    import re

    text = (TEMPLATES / "_generic" / "run_poc.py.tmpl").read_text(encoding="utf-8")
    statement = re.search(r"^from provider_config import (\([^)]*\)|.*)$", text, re.MULTILINE)
    assert statement, "the _generic template imports nothing from provider_config"
    (node,) = ast.parse(statement.group(0)).body
    imported = {alias.name for alias in node.names}
    constructs = {key: value for key, value in card.items() if key.startswith("construct")}
    assert "construct_whisper_local" in constructs
    for key, snippet in constructs.items():
        assert "os.environ" not in snippet, key
        for helper in (
            "get_stage_config",
            "external_model_forbidden",
            "local_transcriber_options",
            "transcript_enhancement",
        ):
            if f"{helper}(" in snippet:
                assert helper in imported, (key, helper)
    assert "=transcript_enhancement(config, audio_config)" in constructs["construct_finnish"]
    assert "enhanced_transcript=True" not in constructs["construct_finnish"]
    assert (
        "**local_transcriber_options(config, audio_config" in constructs["construct_whisper_local"]
    )


def test_every_text_that_has_the_agent_call_local_transcriber_options_passes_the_enhancement():
    """Left out, the helper decides itself, so with transcript_enhancement: true a
    Transcriber whose enhancement is off stopped without OpenAI/Azure keys."""
    import json
    import re

    card = json.loads(
        (Path(__file__).parent.parent / "registries" / "component_reference_cards.json").read_text(
            encoding="utf-8"
        )
    )["Transcriber"]
    texts = {key: value for key, value in card.items() if isinstance(value, str)}
    for option in card["options"]:
        texts.update({f"{option['name']}.{k}": v for k, v in option.items() if isinstance(v, str)})
    texts["SKILL.md"] = instructions_text()
    calls = {
        where: re.findall(r"local_transcriber_options\(([^)]*)\)", text)
        for where, text in texts.items()
    }
    calls = {where: found for where, found in calls.items() if found}
    assert {"construct_whisper_local", "local_api_base.infer_from", "SKILL.md"} <= set(calls)
    assert "local_api_key.infer_from" in calls
    for where, found in calls.items():
        for arguments in found:
            assert "enhanced_transcript=" in arguments, (where, arguments)


def test_every_component_that_calls_a_model_has_its_stages_checked():
    """A component missing from the stage map was never checked against the flags."""
    import json

    from solution_wizard.scaffolder import _COMPONENT_STAGES

    registry = json.loads(
        (Path(__file__).parent.parent / "registries" / "gaik_component_registry.json").read_text(
            encoding="utf-8"
        )
    )
    calls_a_model = {c["name"] for c in registry if c.get("supported_providers")}
    assert calls_a_model - set(_COMPONENT_STAGES) == set()


def test_a_judge_panel_on_a_cloud_provider_is_refused():
    blueprint = Blueprint.from_file(EXAMPLES / "incident_reporting_blueprint.json")
    for step in blueprint.workflow.steps:
        if step.component == "LLMJudge":
            step.component = "LLMJudgePanel"
    blocks = blueprint.components.selected_building_blocks
    blueprint.components.selected_building_blocks = [
        "LLMJudgePanel" if b == "LLMJudge" else b for b in blocks
    ]
    blueprint.models = {
        **LOCAL,
        "transcription_config": {"provider": "openai", "transcription_model": "whisper_local"},
        "judge_config": {"provider": "anthropic", "model": "m"},
    }
    blueprint.governance.data_handling.external_model_api_allowed = False
    problems = _rule13(validate(blueprint))
    assert any("judge stage uses 'anthropic'" in p for p in problems)


def test_a_module_named_only_in_selected_modules_counts():
    from solution_wizard.blueprint import SelectedModule

    blueprint = _document(models={**LOCAL, "answer_config": {"provider": "openai", "model": "m"}})
    blueprint.governance.data_handling.external_model_api_allowed = False
    assert _rule13(validate(blueprint)) == []  # no step answers questions
    blueprint.components.selected_modules.append(
        SelectedModule(id="rag_workflow", name="RAGWorkflow")
    )
    assert any("answer stage uses 'openai'" in p for p in _rule13(validate(blueprint)))


@pytest.mark.parametrize("personal", ["yes", "likely", "yes (names, phone numbers)"])
def test_personal_data_sent_to_an_external_provider_is_flagged(personal):
    result = validate(_document(personal=personal))
    assert any(i.rule == 13 and "personal data" in i.message for i in result.warnings)


# --------------------------------------------------------------------------- run time


@pytest.fixture
def provider_config(tmp_path):
    return _load(
        TEMPLATES / "_common" / "provider_config.py.tmpl", "provider_config_under_test", tmp_path
    )


def test_a_stage_without_a_provider_stops_unless_the_blueprint_allows_the_fallback(
    tmp_path, monkeypatch
):
    def generated(models):
        poc = scaffold_poc(_document(models=models), tmp_path / str(len(models)))["poc_dir"]
        module = _load(poc / "provider_config.py", f"provider_config_{len(models)}", tmp_path)
        config = yaml.safe_load((poc / "config.yaml").read_text(encoding="utf-8"))
        del config["stages"]["extraction"]["provider"]  # a stage left without a provider
        return module, config

    seen = []
    module, config = generated({"provider": "openai", "extraction_model": "m"})
    monkeypatch.setattr(module, "get_llm_config", lambda p, **kw: seen.append(p) or {})
    with pytest.raises(ValueError, match="No provider is set for the extraction stage"):
        module.get_stage_config(config, "extraction")
    assert seen == []

    module, config = generated(
        {"provider": "openai", "extraction_model": "m", "allow_provider_fallback": True}
    )
    assert config["allow_provider_fallback"] is True
    monkeypatch.setattr(module, "get_llm_config", lambda p, **kw: seen.append(p) or {})
    errors = io.StringIO()
    with redirect_stderr(errors):
        module.get_stage_config(config, "extraction")
    assert seen == ["openai"]
    assert "no provider is set for the extraction stage; using openai" in errors.getvalue()


def test_run_time_refuses_an_external_provider_before_reading_credentials(
    provider_config, monkeypatch
):
    def no_credentials(provider, **settings):
        raise AssertionError("credentials must not be read")

    monkeypatch.setattr(provider_config, "get_llm_config", no_credentials)
    config = {
        "governance": {"external_model_api_allowed": False},
        "stages": {"extraction": {"provider": "azure", "model": "m"}},
    }
    with pytest.raises(ValueError, match="allows no external model API"):
        provider_config.get_stage_config(config, "extraction")

    monkeypatch.setattr(provider_config, "get_llm_config", lambda p, **kw: {"provider": p})
    config["stages"]["extraction"] = dict(LOCAL)
    assert provider_config.get_stage_config(config, "extraction")["provider"] == "openai_compatible"


# --------------------------------------------------------------------------- PoC output


@pytest.fixture
def poc_output(tmp_path):
    return _load(TEMPLATES / "_common" / "poc_output.py.tmpl", "poc_output_under_test", tmp_path)


FIELDS = [{"invoice_number": "INV-SECRET-1", "total": 99.5, "notes": ""}]


def test_the_default_run_prints_counts_and_field_names_not_values(poc_output):
    out = io.StringIO()
    with redirect_stdout(out):
        poc_output.show_result(FIELDS)
    text = out.getvalue()
    assert "1 record(s), 2 of 3 field value(s) filled" in text
    assert "invoice_number" in text and "INV-SECRET-1" not in text and "99.5" not in text


def test_verbose_prints_the_values(poc_output):
    poc_output.configure(type("Args", (), {"verbose": True, "debug": False})())
    out = io.StringIO()
    with redirect_stdout(out):
        poc_output.show_result(FIELDS)
    assert "INV-SECRET-1" in out.getvalue()


def test_an_error_is_one_short_line_and_debug_shows_the_traceback(poc_output, monkeypatch):
    def main():
        raise RuntimeError("provider refused\nfull body with document text")

    monkeypatch.setattr(sys, "argv", ["run_poc.py"])
    errors = io.StringIO()
    with redirect_stderr(errors), pytest.raises(SystemExit) as done:
        poc_output.run(main)
    assert done.value.code == 1
    text = errors.getvalue()
    assert "ERROR: RuntimeError: provider refused" in text
    assert "Traceback" not in text and "document text" not in text

    monkeypatch.setattr(sys, "argv", ["run_poc.py", "--debug"])
    with pytest.raises(RuntimeError):
        poc_output.run(main)


def test_the_generated_poc_uses_the_output_helper_and_prints_no_extracted_json(tmp_path):
    poc = scaffold_poc(_document(), tmp_path)["poc_dir"]
    run_poc = (poc / "run_poc.py").read_text(encoding="utf-8")
    ast.parse(run_poc)
    assert (poc / "poc_output.py").exists()
    assert "poc_output.show_result(result.extracted_fields)" in run_poc
    assert "print(json.dumps(result.extracted_fields" not in run_poc
    assert "poc_output.add_output_flags(parser)" in run_poc
    assert run_poc.rstrip().endswith("poc_output.run(main)")


@pytest.mark.parametrize("template", sorted(TEMPLATES.glob("*/run_poc.py.tmpl")), ids=str)
def test_every_poc_template_takes_the_output_flags(template):
    text = template.read_text(encoding="utf-8")
    assert "import poc_output" in text and "poc_output.configure(args)" in text
    assert text.rstrip().endswith("poc_output.run(main)")
    assert "print(json.dumps(extracted_fields" not in text
    assert "print(json.dumps(result.extracted_fields" not in text
    assert "_tb.format_exc()}" not in text


def test_judge_and_tracing_lines_show_values_only_with_verbose():
    blueprint = _document()
    blueprint.components.selected_building_blocks.append("LLMJudge")
    judge = _build_variables(blueprint, "document_to_structured")["llm_judge_section"]
    for section in (
        judge,
        _build_generic_judge_section(True),
        _build_source_tracing_section(True, "document_to_structured"),
    ):
        lines = section.splitlines()
        shown = [
            i for i, line in enumerate(lines) if "{flag.value}" in line or "{item.value!r}" in line
        ]
        assert shown, section
        for i in shown:
            assert "poc_output.VERBOSE" in lines[i] + lines[min(i + 1, len(lines) - 1)], lines[i]


def test_transcript_enhancement_is_off_when_no_external_model_is_allowed(provider_config):
    assert provider_config.external_model_forbidden(
        {"governance": {"local_processing_required": True}}
    )
    assert not provider_config.external_model_forbidden({"governance": {}})
    for template in (
        "audio_to_structured",
        "hybrid_dataextractor_pymupdfparser_transcriber_831947a5",
    ):
        text = (TEMPLATES / template / "run_poc.py.tmpl").read_text(encoding="utf-8")
        assert "enhanced_transcript=True" not in text and '"enhanced_transcript": True' not in text
        assert "transcript_enhancement(config, audio_config)" in text


@pytest.mark.parametrize(
    ("model", "config", "on"),
    [
        ("gpt-4o-transcribe", {}, True),
        (None, {}, True),
        ("whisper_local", {}, False),
        ("whisper_local", {"transcript_enhancement": True}, True),
        ("whisper_local", {"transcript_enhancement": "true"}, False),
        ("gpt-4o-transcribe", {"transcript_enhancement": False}, False),
        (
            "whisper_local",
            {
                "transcript_enhancement": True,
                "governance": {"external_model_api_allowed": False},
            },
            False,
        ),
    ],
)
def test_transcript_enhancement_is_off_by_default_on_an_own_server(request, model, config, on):
    pytest.importorskip("gaik")  # provider_config.py imports it
    provider_config = request.getfixturevalue("provider_config")
    assert provider_config.transcript_enhancement(config, {"transcription_model": model}) is on


def test_a_single_rag_question_prints_its_answer_only_with_verbose():
    text = (TEMPLATES / "rag" / "run_poc.py.tmpl").read_text(encoding="utf-8")
    query_branch = text[
        text.index("    if args.query:") : text.index("    else:\n        # Interactive")
    ]
    assert "if poc_output.VERBOSE:" in query_branch
    assert query_branch.index("if poc_output.VERBOSE:") < query_branch.index(
        'print(f"A: {answer}")'
    )


# --------------------------------------------------------------------------- local audio


def _local_audio(provider="openai", external=False) -> Blueprint:
    blueprint = Blueprint.from_file(EXAMPLES / "incident_reporting_blueprint.json")
    blueprint.models = {
        **LOCAL,
        "transcription_config": {"provider": provider, "transcription_model": "whisper_local"},
    }
    blueprint.governance.data_handling.external_model_api_allowed = external
    return blueprint


@pytest.mark.parametrize("provider", ["openai", "azure"])
def test_a_local_whisper_stage_scaffolds_beside_a_local_openai_compatible_stage(tmp_path, provider):
    blueprint = _local_audio(provider)
    assert _rule13(validate(blueprint)) == []
    poc = scaffold_poc(blueprint, tmp_path)["poc_dir"]
    config = yaml.safe_load((poc / "config.yaml").read_text(encoding="utf-8"))
    assert config["stages"]["transcription"]["transcription_model"] == "whisper_local"


def test_an_openai_whisper_stage_with_enhancement_on_still_refuses_openai_compatible(tmp_path):
    with pytest.raises(ValueError, match="would both read OPENAI_API_KEY"):
        scaffold_poc(_local_audio("openai", external=True), tmp_path)


def test_the_local_audio_poc_gives_the_transcriber_its_local_endpoint(tmp_path, monkeypatch):
    poc = scaffold_poc(_local_audio(), tmp_path)["poc_dir"]
    run_poc = (poc / "run_poc.py").read_text(encoding="utf-8")
    assert "**local_transcriber_options(config, audio_config)" in run_poc
    module = _load(poc / "provider_config.py", "provider_config_local_audio", tmp_path)
    config = yaml.safe_load((poc / "config.yaml").read_text(encoding="utf-8"))

    def no_credentials(provider, **settings):
        raise AssertionError("credentials must not be read")

    monkeypatch.setattr(module, "get_llm_config", no_credentials)
    audio_config = module.get_stage_config(config, "transcription")

    monkeypatch.delenv("LOCAL_TRANSCRIBER_API_BASE", raising=False)
    monkeypatch.delenv("LOCAL_TRANSCRIBER_API_KEY", raising=False)
    with pytest.raises(ValueError, match="LOCAL_TRANSCRIBER_API_BASE"):
        module.local_transcriber_options(config, audio_config)

    monkeypatch.setenv("LOCAL_TRANSCRIBER_API_KEY", "test-key")
    monkeypatch.setenv("LOCAL_TRANSCRIBER_API_BASE", "https://whisper.example.com")
    # The refusal names the setting the PoC reads, not the blueprint's.
    with pytest.raises(
        ValueError, match="neither localhost nor listed in governance.local_endpoints in config"
    ):
        module.local_transcriber_options(config, audio_config)

    monkeypatch.setenv("LOCAL_TRANSCRIBER_API_BASE", "http://localhost:8080")
    options = module.local_transcriber_options(config, audio_config)
    assert options == {"local_api_base": "http://localhost:8080", "local_api_key": "test-key"}
    assert module.local_transcriber_options(config, {"transcription_model": "whisper-1"}) == {}

    # The Transcriber the PoC builds takes the self-hosted Whisper path with these options.
    transcriber_module = pytest.importorskip("gaik.software_components.transcriber.transcriber")
    calls = []
    monkeypatch.setattr(
        transcriber_module,
        "whisper_local_transcribe",
        lambda **kw: calls.append(kw) or {"text": "ok", "segments": []},
    )
    transcriber = transcriber_module.Transcriber(
        api_config=audio_config, output_dir=tmp_path / "out", **options
    )
    assert transcriber._resolve_transcription_model() == "whisper_local"
    assert transcriber._transcribe_input_local(tmp_path / "a.wav")[0] == "ok"
    assert calls[0]["api_base"] == "http://localhost:8080"


def test_without_credentials_only_an_unenhanced_local_whisper_run_goes_on(tmp_path, monkeypatch):
    """External model APIs allowed and no Azure key: enhancement could not run, so the
    helper stops before the upload unless the caller has turned enhancement off."""
    poc = scaffold_poc(_local_audio("azure", external=True), tmp_path)["poc_dir"]
    module = _load(poc / "provider_config.py", "provider_config_no_credentials", tmp_path)
    config = yaml.safe_load((poc / "config.yaml").read_text(encoding="utf-8"))

    def no_credentials(provider, **settings):
        raise ValueError("AZURE_API_KEY not found in environment")

    monkeypatch.setattr(module, "get_llm_config", no_credentials)
    monkeypatch.setenv("LOCAL_TRANSCRIBER_API_BASE", "http://localhost:8080")
    monkeypatch.setenv("LOCAL_TRANSCRIBER_API_KEY", "test-key")
    audio_config = module.get_stage_config(config, "transcription")

    # Off by default on an own server, so the run needs no key.
    assert module.local_transcriber_options(config, audio_config)["local_api_key"] == "test-key"
    with pytest.raises(ValueError, match="No audio has been sent"):
        module.local_transcriber_options({**config, "transcript_enhancement": True}, audio_config)
    with pytest.raises(ValueError, match="AZURE_API_KEY"):
        module.local_transcriber_options(config, audio_config, enhanced_transcript=True)
    assert module.local_transcriber_options(config, audio_config, enhanced_transcript=False) == {
        "local_api_base": "http://localhost:8080",
        "local_api_key": "test-key",
    }


def _reviewed_report(folder: Path) -> None:
    """A report as gaik saves it, with one applied and one unresolved reviewer edit."""
    edits = pytest.importorskip("gaik.software_components.draft_reviewer.models")
    models = pytest.importorskip("gaik.software_components.report_synthesizer.models")

    models.Report(
        title="Roof",
        sections=[models.ReportSection(id="roof", title="Roof", text="Laid in 2012.")],
        review_log=[
            models.ReviewEntry(
                section_id="roof",
                applied=[
                    edits.Edit(search="Laid in 2009.", replace="Laid in 2012.", reason="Memo")
                ],
                unresolved=[
                    edits.Edit(search="# Leak\n```", replace="", reason="Not in the sources")
                ],
            )
        ],
    ).save(folder, docx=False)


def test_a_run_lists_what_the_reviewing_model_changed_in_a_report(
    poc_output, tmp_path, monkeypatch, capsys
):
    output = tmp_path / "output"
    monkeypatch.setattr(poc_output, "OUTPUT_DIR", output)
    poc_output.run(lambda: _reviewed_report(output / "workspace" / "report"))

    text = (output / "report_changes.md").read_text(encoding="utf-8")
    assert "Changes made: 1. Changes proposed but not made: 1." in text
    assert text.index("## Proposed but not made") < text.index("## Made")
    made = text[text.index("## Made") :]
    assert made.index("    Laid in 2009.") < made.index("    Laid in 2012.")
    # Text from the report stays inside its code block: no heading or fence of its own.
    assert "\n    # Leak\n    ```\n" in text and "    (nothing)" in text
    printed = capsys.readouterr().out
    assert "REPORT CHANGES: a model changed 1 passage(s) and left 1 proposal(s)" in printed
    assert "2009" not in printed


def test_the_proofreading_of_the_whole_report_is_listed_too(poc_output, tmp_path):
    folder = tmp_path / "workspace" / "report"
    folder.mkdir(parents=True)
    edit = {"search": "colour", "replace": "color", "reason": "style"}
    (folder / "proofread_log.json").write_text(json.dumps({"applied": [edit], "unresolved": []}))
    (folder / "report.md").write_text("# T\n\nThe color is red.\n")
    text = poc_output.show_report_changes(tmp_path).read_text(encoding="utf-8")
    assert "Section: the whole report" in text and "    color" in text


def test_a_run_without_a_reviewed_report_lists_nothing(poc_output, tmp_path):
    (tmp_path / "report_changes.md").write_text("from an earlier run")
    assert poc_output.show_report_changes(tmp_path) is None
    assert not (tmp_path / "report_changes.md").exists()
    (tmp_path / "review_log.json").write_text("not JSON")
    assert poc_output.show_report_changes(tmp_path) is None


def _saved_report(folder: Path, section: str, applied: list, unresolved: list = ()) -> None:
    """The files gaik saves for a report with one section, written by hand."""
    (folder / "sections").mkdir(parents=True)
    (folder / "sections" / "01_roof.md").write_text(f"## Roof\n\n{section}\n")
    (folder / "report.md").write_text(f"# Report\n\n## Roof\n\n{section}\n")
    entry = {"section_id": "roof", "applied": list(applied), "unresolved": list(unresolved)}
    (folder / "review_log.json").write_text(json.dumps([entry]))


def _edit(search: str, replace: str) -> dict:
    return {"search": search, "replace": replace, "reason": "Memo"}


def test_a_change_is_shown_with_the_text_around_it(poc_output, tmp_path):
    _saved_report(
        tmp_path / "workspace" / "report",
        "The roof was renewed in 2012. It leaks at the chimney.",
        [
            _edit("laid in 2009", "laid in 2012"),
            _edit("was laid in 2012", "was renewed in 2012"),
            _edit(" It is blue.", ""),
        ],
    )
    text = poc_output.show_report_changes(tmp_path).read_text(encoding="utf-8")
    first, second, removed = text.split("### ")[1:]
    # Changed again later: shown as it was then, and said.
    assert "    The roof was laid in 2012. It leaks at the chimney." in first
    assert "A later change touched the same place" in first
    assert "    The roof was renewed in 2012. It leaks at the chimney." in second
    assert "later change" not in second
    assert "The passage was removed" in removed and "(nothing)" in removed
    assert "Around it" not in removed
    assert "make every other copy of the report (Word, PDF) again" in text


def test_a_run_that_stops_for_a_decision_lists_the_changes(poc_output, tmp_path, monkeypatch):
    monkeypatch.setattr(poc_output, "OUTPUT_DIR", tmp_path)
    changes = tmp_path / "report_changes.md"

    def stops(code):
        def main():
            assert not changes.exists()  # an earlier run's list is gone before the work starts
            sys.exit(code)

        return main

    _saved_report(tmp_path / "report", "Laid in 2012.", [_edit("2009", "2012")])
    changes.write_text("from an earlier run")
    with pytest.raises(SystemExit):
        poc_output.run(stops(0))
    assert "Changes made: 1." in changes.read_text(encoding="utf-8")
    with pytest.raises(SystemExit):
        poc_output.run(stops(1))
    assert not changes.exists()


@pytest.mark.parametrize(
    "log",
    [
        [{"item": "a.pdf", "decision": "approve", "applied": True}],
        [{"section_id": "a", "applied": ["2012 -> 2013"], "unresolved": []}],
        [{"section_id": "a", "applied": [{"field": "year", "new": "2013"}], "unresolved": []}],
        {"applied": [_edit("a", "b")], "unresolved": []},
        ["a", 1, None],
        "text",
    ],
)
def test_a_log_of_the_packages_own_is_not_the_reviewing_models(
    poc_output, tmp_path, monkeypatch, capsys, log
):
    monkeypatch.setattr(poc_output, "OUTPUT_DIR", tmp_path)
    (tmp_path / "review_log.json").write_text(json.dumps(log))
    poc_output.run(lambda: None)
    assert not (tmp_path / "report_changes.md").exists()
    assert "REPORT CHANGES" not in capsys.readouterr().out


def test_a_list_that_cannot_be_made_does_not_fail_the_run(
    poc_output, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(poc_output, "OUTPUT_DIR", tmp_path)

    def broken(_output_dir):
        raise RuntimeError("disk")

    monkeypatch.setattr(poc_output, "_logs", broken)
    poc_output.run(lambda: None)
    assert "WARNING: the reviewing model's changes could not be listed" in capsys.readouterr().out

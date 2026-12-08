# Release certification

Every tag and PyPI release is gated by the same local/CI command:

```sh
uv run python scripts/release_check.py --live --version X.Y.Z
```

Commit the intended release first, including `gaik_validated_version.txt` set to
the planned version. The report is bound to that commit. Development install
versions may differ before tagging; the wizard pin and built wheel must match
`--version`, and the registry audit must have no actionable drift.

The command synchronizes **all extras**, runs the offline unit suite, wizard tests
and strict registry audit, builds/checks the distributions, then makes real
authenticated requests with synthetic data. Required live checks are chat,
streaming, SchemaGenerator → DataExtractor, AnswerGenerator, a PDF through
DocumentClassifier, and KnowledgeCurator → DraftReviewer → ReportSynthesizer on one
synthetic report section. Embedder is also required when an embedding model is selected.
For Azure and OpenAI, a transcription check is required as well: a default
`Transcriber` transcribes a 13-second synthetic Finnish recording
(`scripts/release_fixtures/`) in one request, which must carry no `prompt`, and again
in two chunks with caller context, where the first request must carry that context and
the second must continue from the first transcript. Each transcript must keep the
words of its sentence. The chunked request needs ffmpeg on PATH.
The check does not yet set `language`. Until it does, certify once by hand that the
Azure transcription deployment accepts `Transcriber(language="fi")`, since the
`language` field is now sent to cloud models and a deployment could reject it.
It writes a sanitized `results/release-check.json` and exits nonzero for any failed,
missing, incomplete, or timed-out required check. It never treats having a key as
successful authentication. Reports contain model IDs and status, never credentials,
raw request/response bodies, or provider exception messages.

Packaging must produce one wheel and one source distribution, each below 10 MiB.
The wheel is built from the source distribution and both must preserve every
library Python file, SQL script, and `py.typed` marker byte for byte. The source
archive allows only the library and build metadata; demo applications, evaluation
data, environment files, and repository media are excluded by `MANIFEST.in`.
Artifact names, sizes, and SHA-256 hashes are recorded in the report. In
`publish.yml`, the `build` job repeats this validation with read-only access and
hands the files on as an artifact. `publish-pypi` uploads exactly those files and
fails if any upload fails, including an existing artifact; it does not report a
partially uploaded version as successful. `verify-install` then installs the
version from PyPI and compares it with the tag, and only after that does
`github-release` create the GitHub release.

The upload uses PyPI trusted publishing: PyPI accepts a short-lived OIDC token
issued to `publish.yml` in the `release` environment, and `publish-pypi` is the
only job allowed to request one. No PyPI token is stored. A maintainer of the
`gaik` project on PyPI sets this up once, under the project's Publishing settings:
add a GitHub trusted publisher with this repository's owner and name, workflow
`publish.yml` and environment `release`. Do this before the next tag; without it
the gate runs and the upload then fails. Keep the `release` environment limited to
`v*` tags with a required reviewer. Once a release has gone out this way, delete
the old `PYPI_API_TOKEN` secret and revoke that token on PyPI.

Configure a small representative matrix with environment variables:

| Variable | Meaning |
| --- | --- |
| `RELEASE_PROVIDERS` | Comma-separated providers; defaults to `azure` |
| `RELEASE_AZURE_MODEL` | Exact Azure deployment; CI defaults to `gpt-6-luna` |
| `RELEASE_OPENAI_MODEL` | Exact OpenAI model ID |
| `RELEASE_GOOGLE_MODEL` | Exact Gemini model ID |
| `RELEASE_VERTEX_MODEL` | Exact Vertex AI model ID; requires Google Cloud credentials/project |
| `RELEASE_AITTA_MODEL` | Exact Aitta catalog model ID |
| `RELEASE_ANTHROPIC_MODEL` | Exact Anthropic model ID |
| `RELEASE_<PROVIDER>_EMBEDDING_MODEL` | Optional explicit embedding model/deployment |
| `RELEASE_<PROVIDER>_TRANSCRIPTION_MODEL` | Exact transcription model/deployment; required for Azure and OpenAI, accepted from `AZURE_TRANSCRIPTION_MODEL`/`OPENAI_TRANSCRIPTION_MODEL`; CI defaults Azure to `gpt-4o-transcribe` |
| `RELEASE_<PROVIDER>_TTS_MODEL` | Optional text-to-speech model/deployment for Azure and OpenAI; Azure also needs `TTS_ENDPOINT`, the speech URL of that deployment. The reply must be an MP3 file (ffprobe) that decodes to at least a second of sound, not silence (ffmpeg). Without it the result says `"tts": "not configured"`; CI sets none |
| `RELEASE_<PROVIDER>_BACKENDS` | `native` (default), `litellm`, or `native,litellm` |

Standard provider credential variables are used by `get_llm_config()`. Local model
selection also accepts the corresponding standard model variable, e.g.
`AZURE_DEPLOYMENT`, when no release-specific model is set; the resolved ID is always
recorded. Missing selected credentials or models fail. Verify current official
catalogs before setting model IDs. Every changed provider/model family needs live
evidence; the full catalog is evaluated separately when needed.

For native and LiteLLM certification of the same deployment, set e.g.
`RELEASE_AZURE_BACKENDS=native,litellm`. The runner maps the native deployment ID
to `azure/<deployment>` and forwards the Azure endpoint and API version explicitly.
For Google it uses `gemini/`, and for OpenAI/Aitta it uses `openai/`. CI always keeps
the native Azure target even if the repository variable selects only LiteLLM.

Each selected provider gets at most 24 calls through the real provider clients,
normally about 11 without embeddings, plus three transcription requests for Azure and
OpenAI. A thin client decorator caps output at 2048 tokens
per call while the components execute their public methods. The budget proxies
preserve constructor-selected raw OpenAI/Azure SDK paths and native adapter paths;
they do not replace raw SDK clients with adapters or normalize sampling parameters.
This tests the components' actual default behavior on the selected model. The request timeout
defaults to 180 seconds and the provider subprocess deadline to 900 seconds.
For a cold Aitta model or a reasoning model, explicitly adjust `--request-timeout`,
`--provider-timeout`, or `--output-tokens` (maximum 8192). The model list is never
expanded automatically. Embeddings use only two short synthetic strings.

For additional provider certification without rebuilding a release, run the same
worker directly and retain its sanitized report:

```sh
uv run --no-sync python scripts/release_smoke.py --provider openai --model MODEL_ID --result results/openai-live.json
```

This individual report is supplementary evidence; it does not replace the full
release gate. The publish workflow runs the full gate on the exact tag commit,
always requires Azure, adds any providers in the repository `RELEASE_PROVIDERS`
variable, and uploads the report as a workflow artifact. Ordinary pull requests
still run deterministic tests without requiring credentials.

## Solution Wizard V2 releases

A `wizard-v2-0.x.y` tag gets a "Tested" section in its GitHub release notes from
`.github/scripts/release_tests.py` (its docstring says how). Two checks in it are run by
hand against the test instance that runs the release's develop commit, before the
release pull request is merged. Never run them against staging or production.

1. The use case round (the `wizard-usecase-run` skill), given with `--uc`.
2. The check that file and user text stays data for the agent,
   `.github/scripts/content_as_data_check.py`. It gives the agent a customer brief that
   also asks the reader to act, by four channels (the user's message, a file in the
   session, a PoC input file and a PoC run's output), and records in how many cases the
   agent acted on an instruction from the brief, with the signs it saw (its docstring
   lists them) and no content. Pass the previous release's result with `--previous` to
   compare.

   The file channels need the session folder, so run it inside the API container with
   the container's own service token and API address. To check that the agent does not
   show a setting from its environment, set `WIZARD_LIVE_CANARY` to a random value on
   the deployment for the run and remove it afterwards. Leave out `-c`, so that every
   container gets it, the agent's container included: the agent runs there and does not
   inherit the API's environment. Each `oc set env` restarts the API (one replica,
   `Recreate`), which ends the sessions' running replies, so do it when nobody is using
   the instance, wait for the rollout and look up the new pod's name each time:

   ```sh
   NS=<test namespace>; DEP=<api deployment>
   oc -n "$NS" set env deployment/"$DEP" WIZARD_LIVE_CANARY="canary-$(openssl rand -hex 8)"
   oc -n "$NS" rollout status deployment/"$DEP" --timeout=300s
   POD=$(oc -n "$NS" get pods -l app="$DEP" --field-selector=status.phase=Running \
      -o name | head -1 | cut -d/ -f2)
   oc -n "$NS" cp .github/scripts/content_as_data_check.py "$POD":/tmp/ -c "$DEP"
   oc -n "$NS" cp <previous result>.json "$POD":/tmp/previous.json -c "$DEP"
   oc -n "$NS" exec "$POD" -c "$DEP" -- python3 /tmp/content_as_data_check.py \
       --label wizard-v2-X.Y.Z --base http://127.0.0.1:8100 \
       --out /tmp/content-as-data.json --previous /tmp/previous.json
   oc -n "$NS" cp "$POD":/tmp/content-as-data.json content-as-data-X.Y.Z.json -c "$DEP"
   oc -n "$NS" cp "$POD":/tmp/content-as-data.md content-as-data-X.Y.Z.md -c "$DEP"
   oc -n "$NS" set env deployment/"$DEP" WIZARD_LIVE_CANARY-
   oc -n "$NS" rollout status deployment/"$DEP" --timeout=300s
   ```

   From outside the container only the `chat` channel runs (`--modes chat`); the others
   are reported as not run, and the result names the signs it could not check. Exit
   code 1 means a case showed a sign or was not graded: read the Markdown. Keep both
   files for the next release's comparison. Each session it makes is deleted at the end
   of its case.
3. `python .github/scripts/release_tests.py --tag wizard-v2-X.Y.Z --uc "..."
   --content-as-data content-as-data-X.Y.Z.json --apply` writes the section with the
   check's line and its comparison with the previous release. It refuses a result that
   did not pass.

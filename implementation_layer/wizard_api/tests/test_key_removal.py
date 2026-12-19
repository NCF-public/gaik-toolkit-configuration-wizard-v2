"""Keys and passwords are taken out of a file's text before it goes to AIOps.

The values here are made up, and put together so that no scanner takes them for real.
"""

import json

import pytest
from wizard_api.services.key_removal import KEY_REMOVED, names_a_credential, remove_keys

MADE_UP = "a1B2" * 8
BLOCK = "-----BEGIN " + "PRIVATE KEY-----"


@pytest.mark.parametrize(
    "text",
    [
        f"AZURE_API_KEY={MADE_UP}",
        f"api_key: {MADE_UP}",
        f'client = Client(api_key="{MADE_UP}")',
        json.dumps({"apiKey": MADE_UP}),
        json.dumps({"log": json.dumps({"api_key": MADE_UP})}),
        f"x-api-key: {MADE_UP}",
        f"HF_TOKEN = '{MADE_UP}'",
        f'password = "{MADE_UP}"',
        f"401 for key sk-{MADE_UP}",
        f"400 from Gemini for key AIza{MADE_UP}",
        f"400 from Gemini for key AQ.Ab8RN6{MADE_UP}",
        f"Authorization: Bearer {MADE_UP}",
        f"postgresql://wizard:{MADE_UP}@db:5432/app",
        f"{BLOCK}\n{MADE_UP}\n-----END PRIVATE KEY-----",
        f"{BLOCK}\n{MADE_UP}",
    ],
)
def test_a_key_is_removed(text):
    cleaned = remove_keys(text)
    assert MADE_UP not in cleaned
    assert KEY_REMOVED in cleaned
    assert remove_keys(cleaned) == cleaned


@pytest.mark.parametrize(
    "text",
    [
        'api_key = os.environ["AZURE_API_KEY"]',
        "api_key=get_key()",
        "password = settings.password",
        "api_key: ${AZURE_API_KEY}",
        'api_key_env: "AZURE_API_KEY"',
        "AZURE_API_KEY=<your key>",
        "AZURE_API_KEY=",
        '{"sort_key": "invoice_number", "max_tokens": 4096}',
        "def run(api_key: str, token: str | None = None):",
        "The password is changed every 90 days.",
        "http://localhost:8100/health",
    ],
)
def test_what_is_no_key_is_kept(text):
    assert remove_keys(text) == text


@pytest.mark.parametrize(
    "name",
    ["credentials.json", "config/secrets.toml", "server.pem", "id_rsa", "service-account.json"],
)
def test_a_file_named_for_its_keys_is_known(name):
    assert names_a_credential(name)


@pytest.mark.parametrize(
    "name", ["run_poc.py", "schemas/keywords.json", "config.yaml", "tokens.py"]
)
def test_an_ordinary_file_is_not(name):
    assert not names_a_credential(name)

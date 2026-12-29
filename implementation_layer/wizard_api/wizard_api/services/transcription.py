"""Which service turns a recording into text in a test run, and the way to it.

An admin adds the organisation's own Whisper servers in the settings and says
whether the deployment's cloud model may be used too; the user picks one of them
in the PoC tab. Servers are rows of ``wizard_settings`` (``transcription:<id>``)
whose key is stored encrypted and never given out.

A run never gets a server's address or key (``services/transcription_relay``).
"""

from __future__ import annotations

import ast
import hashlib
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import time
import wave
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlsplit

import requests
import urllib3
from sqlalchemy import select
from sqlalchemy.orm import Session

from wizard_api import config, data_crypto
from wizard_api.models import OrgSetting, WizardSession
from wizard_api.services import blueprint_service, org_settings, poc_service
from wizard_api.services.org_settings import SettingError

logger = logging.getLogger(__name__)

#: The deployment's own cloud model, which the package's config names.
CLOUD = "cloud"
#: The row that holds whether the cloud model may be used and which service is the default.
OPTIONS = "transcription"
_ROW = "transcription:"
_ID = re.compile(r"[0-9a-f]{8}")
_KEY = re.compile(r"[\x21-\x7e]{1,400}")
MAX_SERVICES = 10
MAX_NAME = 60
LANGUAGE = re.compile(r"[a-z]{2}")
MAX_LANGUAGES = 20
#: Hosts the installer allows on plain http or at an internal address.
HOSTS_ENV = "WIZARD_TRANSCRIPTION_HOSTS"
#: The session metadata key of the user's choice.
CHOICE_KEY = "transcription_service"

CONNECT_TIMEOUT_S = 10
TRANSCRIBE_TIMEOUT_S = 600
TEST_TIMEOUT_S = 60
MAX_ANSWER_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class Server:
    id: str
    name: str
    address: str
    #: Two-letter codes; empty: any language.
    languages: tuple[str, ...]
    #: ``own`` environment or ``external`` service, as the admin says.
    processed: str
    key: str = field(default="", repr=False)

    @property
    def ref(self) -> str:
        """The server as a run was given it: not the same once its address or place changes."""
        now = hashlib.sha256(f"{self.processed} {self.address}".encode()).hexdigest()
        return f"{self.id}-{now[:16]}"


class TranscriptionError(RuntimeError):
    """A run cannot transcribe. ``code`` is for the page; the message is the user's."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class ServerError(RuntimeError):
    """The server did not do its part: ``unreachable``, ``refused``, ``failed`` or ``answer``."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


# --- the address -----------------------------------------------------------------


def listed_hosts() -> set[str]:
    return {h.lower() for h in config.env_list(HOSTS_ENV)}


def clean_address(value: str) -> str:
    """The server's base address, or SettingError."""

    def refuse(code: str, message: str) -> SettingError:
        return SettingError("address", code, message)

    value = value.strip().rstrip("/")
    try:
        parts = urlsplit(value)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        raise refuse("address", "that is not an address") from None
    if (
        parts.scheme not in ("http", "https")
        or not host
        or port == 0
        or len(value) > 300
        or parts.username is not None
        or parts.query
        or parts.fragment
        or not re.fullmatch(r"[\x21-\x7e]+", value)
        or "\\" in value
    ):
        raise refuse("address", "that is not an address")
    if parts.scheme == "http" and host not in listed_hosts():
        raise refuse("address_http", "plain http is only for a host the installation lists")
    return value


_METADATA = {
    ipaddress.ip_address(ip) for ip in ("fd00:ec2::254", "168.63.129.16", "100.100.100.200")
}
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")


def _plain_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """The address, or the IPv4 one an IPv6 form of it leads to."""
    ip = ipaddress.ip_address(raw.split("%")[0])
    if isinstance(ip, ipaddress.IPv4Address):
        return ip
    if inner := ip.ipv4_mapped or ip.sixtofour:
        return inner
    if ip in _NAT64 or (ip in _IPV4_COMPATIBLE and int(ip) > 1):
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip


def _check_reachable(address: str) -> None:
    """Refuse an internal address the installer has not listed. Raises ServerError.

    Asked again at every call: a name can lead elsewhere than when it was saved.
    """
    parts = urlsplit(address)
    host = (parts.hostname or "").lower()
    listed = host in listed_hosts()
    if parts.scheme == "http" and not listed:
        raise ServerError("not_listed")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        raise ServerError("unreachable") from None
    for raw in found:
        ip = _plain_ip(raw)
        # A cloud's metadata service: never, listed or not.
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip in _METADATA:
            raise ServerError("not_listed")
        if not ip.is_global and not listed:
            raise ServerError("not_listed")


# --- what the admin keeps ----------------------------------------------------------


def _server(name: str, value: Any, key: str = "") -> Server | None:
    server_id = name.removeprefix(_ROW)
    if not isinstance(value, dict) or not _ID.fullmatch(server_id):
        return None
    return Server(
        id=server_id,
        name=str(value.get("name") or ""),
        address=str(value.get("address") or ""),
        languages=tuple(value.get("languages") or ()),
        processed="external" if value.get("processed") != "own" else "own",
        key=key,
    )


def servers(db: Session) -> list[Server]:
    """The organisation's servers, without their keys."""
    rows = db.execute(
        select(OrgSetting.name, OrgSetting.value)
        .where(OrgSetting.name.startswith(_ROW, autoescape=True))
        .order_by(OrgSetting.name)
    ).all()
    found = [s for name, value in rows if (s := _server(name, value))]
    return sorted(found, key=lambda s: (s.name.lower(), s.id))


def server_with_key(db: Session, server_id: str) -> Server | None:
    if not _ID.fullmatch(server_id):
        return None
    row = db.execute(
        select(OrgSetting.value, OrgSetting.secret).where(OrgSetting.name == _ROW + server_id)
    ).first()
    return _server(_ROW + server_id, row.value, row.secret or "") if row else None


def options(db: Session) -> dict[str, Any]:
    """``cloud``: whether the cloud model may be used; ``default``: the service's id."""
    value = db.execute(
        select(OrgSetting.value).where(OrgSetting.name == OPTIONS)
    ).scalar_one_or_none()
    value = value if isinstance(value, dict) else {}
    cloud = value.get("cloud") is not False
    ids = ([CLOUD] if cloud else []) + [s.id for s in servers(db)]
    # Nothing set is the deployment as it was. A default that has gone is not
    # replaced: recordings would go somewhere nobody chose.
    default = value.get("default", CLOUD)
    return {"cloud": cloud, "default": default if default in ids else None}


def admin_view(db: Session) -> dict[str, Any]:
    return {
        **options(db),
        "servers": [
            {
                "id": s.id,
                "name": s.name,
                "address": s.address,
                "languages": list(s.languages),
                "processed": s.processed,
            }
            for s in servers(db)
        ],
        "locked": org_settings.locked(OPTIONS),
        "keys_can_be_stored": data_crypto.secrets_can_be_stored(),
    }


def _may_change() -> None:
    if org_settings.locked(OPTIONS):
        raise SettingError(OPTIONS, "locked", "transcription is locked by the deployment")


def save_server(
    db: Session,
    admin: str | None,
    *,
    server_id: str | None,
    name: str,
    address: str,
    languages: list[str],
    processed: str,
    key: str | None,
) -> str:
    """Add a server, or change one (``key`` None keeps its key). Returns its id."""
    _may_change()
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME or not name.isprintable():
        raise SettingError("name", "invalid", "a service needs a name")
    address = clean_address(address)
    languages = list(dict.fromkeys(languages))
    if len(languages) > MAX_LANGUAGES or not all(LANGUAGE.fullmatch(c) for c in languages):
        raise SettingError("languages", "invalid", "languages are two-letter codes")
    if processed not in ("own", "external"):
        raise SettingError("processed", "invalid", "processed is own or external")
    if key is not None and not _KEY.fullmatch(key):
        raise SettingError("key", "invalid", "that is not a key")
    if key is not None and not data_crypto.secrets_can_be_stored():
        raise SettingError("key", "no_data_key", "the deployment has no data key")
    if any(s.name.lower() == name.lower() and s.id != server_id for s in servers(db)):
        raise SettingError("name", "name_taken", "another service has that name")

    if server_id is None:
        if len(servers(db)) >= MAX_SERVICES:
            raise SettingError(OPTIONS, "too_many", f"at most {MAX_SERVICES} services")
        if key is None:
            raise SettingError("key", "key_needed", "a new service needs its key")
        server_id = secrets.token_hex(4)
        row = OrgSetting(name=_ROW + server_id)
        db.add(row)
    else:
        # Not through the ORM row: a lost data key would make its secret unreadable.
        current = next((s for s in servers(db) if s.id == server_id), None)
        if current is None:
            raise SettingError(OPTIONS, "not_found", "there is no such service")
        if key is None and current.address != address:
            # The key was given for the address of before; another one gets its own.
            raise SettingError("key", "key_needed", "a new address needs its key")
        if key is None:
            # Only while the row still has the address the key was given for.
            changed = (
                db.query(OrgSetting)
                .filter(
                    OrgSetting.name == _ROW + server_id,
                    OrgSetting.value["address"].astext == address,
                )
                .update(
                    {
                        "value": {
                            "name": name,
                            "address": address,
                            "languages": languages,
                            "processed": processed,
                        },
                        "updated_by": admin,
                    },
                    synchronize_session=False,
                )
            )
            if not changed:
                raise SettingError("key", "key_needed", "a new address needs its key")
            db.commit()
            return server_id
        db.query(OrgSetting).filter(OrgSetting.name == _ROW + server_id).delete(
            synchronize_session=False
        )
        db.expire_all()
        row = OrgSetting(name=_ROW + server_id)
        db.add(row)
    row.value = {
        "name": name,
        "address": address,
        "languages": languages,
        "processed": processed,
    }
    row.secret = key
    row.updated_by = admin
    db.commit()
    return server_id


def remove_server(db: Session, server_id: str) -> bool:
    _may_change()
    if not _ID.fullmatch(server_id):
        return False
    gone = (
        db.query(OrgSetting)
        .filter(OrgSetting.name == _ROW + server_id)
        .delete(synchronize_session=False)
    )
    db.commit()
    return bool(gone)


def save_options(db: Session, admin: str | None, *, cloud: bool, default: str | None) -> None:
    _may_change()
    ids = ([CLOUD] if cloud else []) + [s.id for s in servers(db)]
    if default is not None and default not in ids:
        raise SettingError("default", "invalid", "the default is not a service in use")
    row = db.get(OrgSetting, OPTIONS)
    if row is None:
        row = OrgSetting(name=OPTIONS)
        db.add(row)
    row.value = {"cloud": cloud, "default": default}
    row.updated_by = admin
    db.commit()


# --- what a package can use --------------------------------------------------------


@dataclass(frozen=True)
class Package:
    """What a generated package says about transcription."""

    transcribes: bool = False
    #: Its code passes a self-hosted server's options to the transcriber.
    takes_own: bool = False
    #: It was made for a self-hosted server (speaker labels need one).
    needs_own: bool = False
    #: The blueprint or the package allows no external model.
    external_forbidden: bool = False
    language: str | None = None


#: Components that transcribe a recording among other work, beside those
#: ``poc_service.package_transcribes`` knows, and the provider's own client.
_ALSO_TRANSCRIBES = re.compile(
    r"\b(SourceNormalizer|MultiSourceReportGenerator|ReportWriter)\b"
    r"|\baudio\s*\.\s*transcriptions\b"
)
#: None of those takes an own server, nor does this one.
_NEVER_OWN = re.compile(_ALSO_TRANSCRIBES.pattern + r"|\bParallelTranscriber\b")


def _sources(poc_dir: str) -> Iterator[str]:
    for relative in poc_service.package_files(poc_dir):
        if relative.endswith(".py") and os.path.basename(relative) != "provider_config.py":
            try:
                yield Path(poc_dir, relative).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue


def _code_only(source: str) -> str:
    """The source without its comments and docstrings, which may name a component the code
    does not use: the files every package gets do. Code that does not parse stays whole.

    The other strings follow as they are: unparsed, a line break in one is written ``\\n``,
    and its letter hides a name at the start of the next line."""
    try:
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                node.value.value = ""
        strings = [
            node.value.decode(errors="replace") if isinstance(node.value, bytes) else node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes))
        ]
        return "\n".join([ast.unparse(tree), *strings])
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return source


#: Those whose transcriber can be handed an own server.
_TAKES_SERVER = frozenset({"Transcriber", "AudioToStructuredData"})
_OWN_MODELS = (None, "whisper_local")


def _called(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    return getattr(node.func, "id", None) or getattr(node.func, "attr", None)


class _TranscriberCalls:
    """The transcriber calls of one source file, read without running it.

    What cannot be followed counts as a call that uses the cloud model.
    """

    def __init__(self, tree: ast.AST):
        self.nodes = list(ast.walk(tree))
        self.values: dict[str, list[ast.AST]] = {}
        for node in self.nodes:
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value:
                targets, value = [node.target], node.value
            else:
                continue
            for target in targets:
                if isinstance(target, ast.Name):
                    self.values.setdefault(target.id, []).append(value)

    def _options(self, node: ast.AST | None, depth: int = 0) -> bool:
        """Whether the value holds what ``local_transcriber_options()`` returned."""
        if node is None or depth > 5:
            return False
        if _called(node) == "local_transcriber_options":
            return True
        if isinstance(node, ast.Dict):
            return any(
                key is None and self._options(value, depth + 1)
                for key, value in zip(node.keys, node.values, strict=True)
            )
        if _called(node) == "dict":
            return any(k.arg is None and self._options(k.value, depth + 1) for k in node.keywords)
        if isinstance(node, ast.Name):
            values = self.values.get(node.id)
            return bool(values) and all(self._options(v, depth + 1) for v in values)
        return False

    def _other_model(self, node: ast.AST) -> bool:
        """Whether the value names a model that is not the own server's."""
        if isinstance(node, ast.Constant):
            return node.value not in _OWN_MODELS
        if isinstance(node, ast.Name):
            return any(
                isinstance(v, ast.Constant) and v.value not in _OWN_MODELS
                for v in self.values.get(node.id, [])
            )
        return False

    def names_other_model(self) -> bool:
        for node in self.nodes:
            given: list[tuple[Any, ast.AST]] = []
            if isinstance(node, ast.Call):
                given = [(k.arg, k.value) for k in node.keywords]
            elif isinstance(node, ast.Dict):
                given = [
                    (getattr(k, "value", None), v)
                    for k, v in zip(node.keys, node.values, strict=True)
                ]
            elif isinstance(node, ast.Assign):
                given = [
                    (getattr(t.slice, "value", None), node.value)
                    for t in node.targets
                    if isinstance(t, ast.Subscript)
                ]
            if any(name == "transcription_model" and self._other_model(v) for name, v in given):
                return True
        return False

    def hands_on_a_transcriber(self) -> bool:
        """Whether a transcriber gets another name or is passed on: its calls are not seen."""
        for node in self.nodes:
            if isinstance(node, ast.alias):
                if node.asname and node.name.rsplit(".", 1)[-1] in _TAKES_SERVER:
                    return True
                continue
            passed: list[ast.AST] = []
            if isinstance(node, ast.Call) and _called(node) not in ("isinstance", "issubclass"):
                passed = [*node.args, *(k.value for k in node.keywords)]
            elif isinstance(node, ast.Assign | ast.Return) and node.value:
                passed = [node.value]
            for value in passed:
                name = getattr(value, "id", None) or getattr(value, "attr", None)
                if name in _TAKES_SERVER:
                    return True
        return False

    def _runs_the_module(self, node: ast.AST) -> bool:
        """Whether this is ``AudioToStructuredData.run()``, which builds a transcriber."""
        if not (isinstance(node, ast.Call) and _called(node) == "run"):
            return False
        given = {k.arg for k in node.keywords}
        if "transcriber_ctor" in given:
            return True
        receiver = getattr(node.func, "value", None)
        if _called(receiver) == "AudioToStructuredData":
            return True
        if isinstance(receiver, ast.Name) and receiver.id in self.values:
            return any(_called(v) == "AudioToStructuredData" for v in self.values[receiver.id])
        return "file_path" in given

    def handed_the_server(self) -> list[bool]:
        """For each call that builds a transcriber, whether it gets the own server's options."""
        module = any(_called(node) == "AudioToStructuredData" for node in self.nodes)
        found = []
        for node in self.nodes:
            if _called(node) == "Transcriber":
                spread = [k.value for k in node.keywords if k.arg is None]
                found.append(any(self._options(value) for value in spread))
            elif self._runs_the_module(node) and (
                module or any(k.arg == "transcriber_ctor" for k in node.keywords)
            ):
                options = [k.value for k in node.keywords if k.arg == "transcriber_ctor"]
                found.append(any(self._options(value) for value in options))
        return found


def _takes_own_server(poc_dir: str) -> bool:
    """Whether every transcriber the code builds is handed an own server and no other model.

    A model named in the code wins over the config, so the recording would go to
    the cloud whatever the user chose.
    """
    handed: list[bool] = []
    for source in _sources(poc_dir):
        if _NEVER_OWN.search(_code_only(source)):
            return False
        try:
            calls = _TranscriberCalls(ast.parse(source))
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return False
        if calls.names_other_model() or calls.hands_on_a_transcriber():
            return False
        handed += calls.handed_the_server()
    return bool(handed) and all(handed)


def _forbids_external(flags: Any) -> bool:
    """Whether governance flags allow no external model; one that is no yes or no forbids."""
    if flags is None:
        return False
    if not isinstance(flags, dict):
        return True
    allowed = flags.get("external_model_api_allowed", True)
    local = flags.get("local_processing_required", False)
    return not (allowed is True or allowed is None) or bool(local)


def _blueprint_flags(draft: dict[str, Any] | None) -> Any:
    governance = (draft or {}).get("governance")
    return governance.get("data_handling") if isinstance(governance, dict) else governance


def package(poc_dir: str | None, draft: dict[str, Any] | None = None) -> Package:
    """``draft`` is the session's blueprint: the agent writes the package, so its
    config alone cannot say that an external service is allowed."""
    if not poc_dir or not os.path.isdir(poc_dir):
        return Package()
    if not poc_service.package_transcribes(poc_dir) and not any(
        _ALSO_TRANSCRIBES.search(_code_only(source)) for source in _sources(poc_dir)
    ):
        return Package()
    settings = poc_service.package_config(poc_dir)
    unreadable = settings is None and os.path.lexists(os.path.join(poc_dir, "config.yaml"))
    settings = settings or {}
    # "sv-FI" is Swedish.
    found = re.match(r"([a-z]{2})(?:[-_]|$)", str(settings.get("language") or "")[:20])
    return Package(
        transcribes=True,
        takes_own=_takes_own_server(poc_dir),
        needs_own=_transcription_model(settings) == "whisper_local",
        external_forbidden=unreadable
        or _forbids_external(settings.get("governance"))
        or _forbids_external(_blueprint_flags(draft)),
        language=found[1] if found else None,
    )


def _transcription_model(settings: dict[str, Any]) -> Any:
    """The transcription model as the package's ``get_stage_config`` finds it."""
    for part, name in (("stages", "transcription"), ("models", None)):
        group = settings.get(part)
        if not isinstance(group, dict):
            continue
        if name is None:
            return group.get("transcription")
        stage = group.get(name)
        if isinstance(stage, dict):
            return stage.get("transcription_model") or stage.get("model")
    return None


# --- the user's choice -------------------------------------------------------------


def session_view(db: Session, session: WizardSession, poc_dir: str | None) -> dict[str, Any]:
    """What the PoC tab shows: the services, which one a run would use, and why not."""
    made = package(poc_dir, blueprint_service.get_active_draft(db, session))
    if not made.transcribes:
        return {"transcribes": False, "services": [], "chosen": None, "language": None}
    kept = options(db)

    def reason(own: bool, external: bool) -> str | None:
        if external and made.external_forbidden:
            return "external_forbidden"
        if own and not made.takes_own:
            return "package"
        if not own and made.needs_own:
            return "needs_own"
        return None

    services: list[dict[str, Any]] = [
        {
            "id": s.id,
            "name": s.name,
            "processed": s.processed,
            "languages": list(s.languages),
            "reason": reason(True, s.processed == "external"),
        }
        for s in servers(db)
    ]
    if kept["cloud"]:
        services.append(
            {
                "id": CLOUD,
                "name": None,
                "processed": "external",
                "languages": [],
                "reason": reason(False, True),
            }
        )
    usable = [s["id"] for s in services if s["reason"] is None]
    picked = (session.session_metadata or {}).get(CHOICE_KEY)
    if picked is not None:
        # A service that is gone is not replaced by another one: the recording
        # would go somewhere the user did not choose.
        chosen = picked if picked in usable else None
    else:
        # A default this package cannot use gives way only to a server of the
        # organisation's own, never to an external service nobody chose.
        own = [s["id"] for s in services if s["id"] in usable and s["processed"] == "own"]
        chosen = kept["default"] if kept["default"] in usable else None
        if chosen is None and len(own) == 1:
            chosen = own[0]
    return {
        "transcribes": True,
        "services": services,
        "chosen": chosen,
        "choice_gone": picked is not None and chosen is None,
        "language": made.language,
        # The tab lists only the files at the top; a run gets the folders too.
        "recording_in_folder": has_recording(
            name for name in poc_service.run_input_files(poc_dir or "") if "/" in name
        ),
        # The finished text goes to the package's other models, unless it allows none.
        "text_may_leave": not made.external_forbidden,
    }


#: Inputs that hold no sound. Any other may be a recording.
_NO_SOUND = frozenset(
    "pdf docx xlsx csv txt md json xml html yaml yml png jpg jpeg gif webp tif tiff".split()
)


def has_recording(names: Iterable[str]) -> bool:
    """``names`` may be paths. A dotfile such as ``.gitkeep`` is no recording."""
    files = [name.rpartition("/")[2] for name in names]
    return any(
        name.rpartition(".")[2].lower() not in _NO_SOUND for name in files if name.rfind(".") != 0
    )


def for_run(
    db: Session, session: WizardSession, poc_dir: str | None, inputs: Iterable[str]
) -> dict[str, Any] | None:
    """The service a run uses, or None when it transcribes nothing. Raises TranscriptionError.

    ``inputs`` are the run's files, those in folders too: without a recording among them
    no service is needed.
    """
    view = session_view(db, session, poc_dir)
    if not view["transcribes"]:
        return None
    if not has_recording(inputs) and view["chosen"] in (None, CLOUD):
        return None
    if view["chosen"] is None:
        if any(s["reason"] is None for s in view["services"]):
            raise TranscriptionError(
                "transcription_not_chosen",
                "choose in the PoC tab which service transcribes the recording",
            )
        if any(s["reason"] == "package" for s in view["services"]):
            raise TranscriptionError(
                "transcription_package",
                "ask the wizard to change the package so that it can use your organisation's "
                "own transcription server",
            )
        raise TranscriptionError(
            "transcription_not_set_up",
            "no transcription service in use suits this solution; ask your administrator",
        )
    service = next(s for s in view["services"] if s["id"] == view["chosen"])
    if service["id"] == CLOUD:
        return {**service, "ref": None}
    server = next((s for s in servers(db) if s.id == service["id"]), None)
    if server is None or server.processed != service["processed"]:
        # An admin changed it after the list above was read.
        raise TranscriptionError(
            "transcription_not_chosen",
            "the chosen transcription service was removed or changed; choose again in the PoC tab",
        )
    return {**service, "ref": server.ref}


# --- the server ----------------------------------------------------------------------


def transcribe(
    server: Server, body: BinaryIO, content_type: str, timeout: float = TRANSCRIBE_TIMEOUT_S
) -> bytes:
    """Pass a transcription request on with the server's key. Raises ServerError.

    The server's own words never come back in an error: they are not ours to show.
    """
    deadline = time.monotonic() + timeout
    _check_reachable(server.address)
    try:
        with requests.Session() as http:
            # No proxy or .netrc of the environment: the key goes to this address only.
            http.trust_env = False
            with http.post(
                f"{server.address}/transcribe",
                data=body,
                headers={
                    "key": server.key,
                    "Content-Type": content_type,
                    "Accept-Encoding": "identity",
                },
                timeout=(CONNECT_TIMEOUT_S, timeout),
                allow_redirects=False,
                stream=True,
            ) as answer:
                if answer.status_code in (401, 403):
                    raise ServerError("refused")
                if answer.status_code in (502, 503, 504):
                    # A proxy or gateway in front of it: the server itself is not there.
                    raise ServerError("unreachable")
                if answer.status_code != 200:
                    raise ServerError("failed")
                if answer.headers.get("Content-Encoding", "identity") != "identity":
                    raise ServerError("answer")
                text = bytearray()
                # What has come, not a full block: a slow answer meets the deadline too.
                while chunk := answer.raw.read1(64 * 1024):
                    text += chunk
                    if len(text) > MAX_ANSWER_BYTES:
                        raise ServerError("answer")
                    if time.monotonic() > deadline:
                        raise ServerError("unreachable")
    except (requests.RequestException, urllib3.exceptions.HTTPError) as exc:
        logger.warning("a transcription server did not answer: %s", type(exc).__name__)
        raise ServerError("unreachable") from None
    try:
        if not isinstance(json.loads(bytes(text)), dict):
            raise ValueError
    except (ValueError, RecursionError):
        raise ServerError("answer") from None
    return bytes(text)


def _sample() -> tuple[bytes, str]:
    """A request with one second of silence, as gaik's transcriber sends a recording."""
    sound = io.BytesIO()
    with wave.open(sound, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\0\0" * 16000)
    request = requests.Request(
        "POST",
        "http://sample.invalid",
        data={"language": "auto", "diarization": "False", "include_words": "True"},
        files={"file": ("sample.wav", sound.getvalue())},
    ).prepare()
    return request.body, request.headers["Content-Type"]


def test_connection(server: Server) -> str:
    """``ok``, or what was wrong. Sends a built-in sample, never a user's recording."""
    body, content_type = _sample()
    try:
        transcribe(server, io.BytesIO(body), content_type, TEST_TIMEOUT_S)
    except ServerError as exc:
        return exc.code
    return "ok"

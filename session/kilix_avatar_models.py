"""Identity-bound avatar chat sizing; acquisition is owned by the caller."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

REQUEST_SCHEMA = "kilix.avatar-chat.sizing-request/v1"
RESPONSE_SCHEMA = "plebian.models.avatar-chat-sizing/v1-development"

# Pinned tier identities; sizing is an estimate, not a performance qualification.
EVALUATED = {
    "qwen3:0.6b": {
        "digest": "7df6b6e09427a769808717c0a93cadc4ae99ed4eb8bf5ca557c90846becea435",
        "model_bytes": 522653767, "parameters": 752000000,
    },
    "qwen3:4b-instruct-2507-q4_K_M": {
        "digest": "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0",
        "model_bytes": 2497293803, "parameters": 4000000000,
    },
    "qwen3:8b": {
        "digest": "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41",
        "model_bytes": 5225388164, "parameters": 8190000000,
    },
    "qwen3.8:27b": {
        "digest": "22130167c4c20e20c7b71454612966ca8e8171e9b3cc8ab6ce8aa6cbfec79643",
        "model_bytes": 17741872154, "parameters": 27300000000,
    },
}
DEFAULT_MODEL = next(iter(EVALUATED))
TIER_LABELS = dict(zip(EVALUATED, ("Low / Fast", "Medium / Mid", "High / Slow", "Max / Slowest")))


def sizer_executable() -> str | None:
    override = os.environ.get("PLEBIAN_MODEL_SIZER")
    if override:
        path = Path(override).expanduser()
        return str(path) if path.is_absolute() and path.is_file() and os.access(path, os.X_OK) else None
    here = Path(__file__).resolve()
    roots = list(here.parents)
    source = os.environ.get("GPU_TERMINAL_SOURCE_HOME")
    if source:
        roots.insert(0, Path(source))
    for root in roots:
        path = root / "kilix-system-monitor/components/plebian-model-sizer/plebian-model-sizer"
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return shutil.which("plebian-model-sizer")


def exact_installed(records: dict[str, dict], model: str = DEFAULT_MODEL) -> bool:
    expected = EVALUATED[model]
    record = records.get(model)
    return (isinstance(record, dict) and record.get("digest") == expected["digest"]
            and type(record.get("size")) is int and record["size"] == expected["model_bytes"])


def fitted_default(records: dict[str, dict], *, allow_uninstalled: bool = False, model: str = DEFAULT_MODEL) -> str | None:
    """Require a live sizing estimate; the installed identity is verified separately."""
    installed = exact_installed(records, model)
    if model in records and not installed:
        return None  # A colliding tag must never be overwritten or promoted.
    if not installed and not allow_uninstalled:
        return None
    tool = sizer_executable()
    if tool is None:
        return None
    expected = EVALUATED[model]
    candidates = [{"id": model, "model_bytes": expected["model_bytes"],
                   "parameters": expected["parameters"], "installed": installed,
                   "runtime_supported": True}]
    request = {"schema": REQUEST_SCHEMA, "models": candidates}
    raw = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
    try:
        result = subprocess.run([tool, "recommend", "avatar-chat", "--catalog", "-", "--json"],
                                input=raw, capture_output=True, timeout=12, check=False)
        if result.returncode or len(result.stdout) > 1024 * 1024:
            return None
        report = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired, RecursionError):
        return None
    digest = hashlib.sha256(raw).hexdigest()
    if (not isinstance(report, dict) or report.get("schema") != RESPONSE_SCHEMA
            or report.get("request_sha256") != digest
            or report.get("resource_source") != "live"
            or report.get("context") != 8192
            or report.get("selected_model", "missing") is not None
            or report.get("qualification_eligible") is not False):
        return None
    rows = report.get("candidates")
    if not isinstance(rows, list) or len(rows) != 1:
        return None
    row = rows[0]
    if (not isinstance(row, dict) or row.get("id") != model
            or row.get("verdict") != "estimated-fit"
            or row.get("installed") is not installed
            or row.get("runtime_supported") is not True):
        return None
    shortlist = report.get("shortlist")
    if installed:
        if shortlist != [model] or report.get("provisional_candidate") != model:
            return None
    elif shortlist != [] or report.get("provisional_candidate") is not None:
        return None
    return model


def select_default_model(records: dict[str, dict]) -> str | None:
    return fitted_default(records)


def wizard_preference() -> tuple[bool, str | None]:
    """Return a saved wizard decision; absence preserves legacy first use.

    A decline prevents first-use auto-download. It never stops an explicit
    model selection or changes an explicitly configured backend.
    """
    base = Path(os.environ.get("GPU_TERMINAL_HOME", "~/.local/gpu_terminal")).expanduser()
    root = Path(os.environ.get("KILIX95_STORAGE_HOME", str(base / "kilix-95"))).expanduser()
    state = Path(os.environ.get("KILIX95_STATE_HOME", str(root / "state"))).expanduser()
    try:
        with (state / "model-wizard.json").open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Model wizard state is too large")
        value = json.loads(raw)
        if value.get("schema") != "kilix.model-wizard/v1":
            raise ValueError("Unrecognized model wizard state")
        choice = value.get("answers", {}).get("system-local-llm", {})
        if choice.get("answer") == "no":
            return True, None
        if choice.get("answer") == "yes":
            if choice.get("phase") == "planned":
                raise ValueError("System-local LLM licences are pending. Run kilix wizard finish.")
            selected = choice.get("models", [])
            if not selected or selected[0] not in EVALUATED:
                raise ValueError("Wizard selected an unsupported system-local LLM")
            return True, selected[0]
        return False, None
    except FileNotFoundError:
        return False, None

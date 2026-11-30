"""Persistent state: local JSON for development, Redis REST for production."""

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import requests

STATE_PATH = Path("state/seen.json")
MAX_SEEN = 6000
MAX_HASHES = 2500
REDIS_KEY = "quickloot:v2:state"


class StateStorageError(Exception):
    """Fail closed: never continue sending if persistent state is unavailable."""


def _backend() -> str:
    backend = os.getenv("QUICKLOOT_STATE_BACKEND", "local").strip().lower()
    if backend not in {"local", "redis"}:
        raise StateStorageError("Invalid QUICKLOOT_STATE_BACKEND; use local or redis.")
    return backend


def _validate(state: dict) -> dict:
    if (not isinstance(state, dict) or not isinstance(state.get("seen"), dict)
            or not isinstance(state.get("sent_hashes"), dict)
            or not isinstance(state.get("initialized"), bool)
            or state.get("version") != 1):
        raise StateStorageError("State is malformed; refusing to reset deal history.")
    for name in ("seen", "sent_hashes"):
        if any(not isinstance(k, str) or not isinstance(v, str)
               for k, v in state[name].items()):
            raise StateStorageError("State contains invalid history entries.")
    return state


def _read_local(path: Path, *, required=False) -> dict:
    if not path.exists():
        if required:
            raise StateStorageError("Migration snapshot missing: state/seen.json.")
        return {"version": 1, "initialized": False, "seen": {}, "sent_hashes": {}}
    try:
        with path.open(encoding="utf-8") as file:
            return _validate(json.load(file))
    except (OSError, ValueError):
        raise StateStorageError("Cannot read local state snapshot.") from None


def _redis(*command):
    url = os.getenv("UPSTASH_REDIS_REST_URL", "").strip().rstrip("/")
    token = os.getenv("UPSTASH_REDIS_REST_TOKEN", "").strip()
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme == "https" and parsed.hostname and
                 parsed.hostname.endswith(".upstash.io") and not parsed.username and
                 not parsed.password and not parsed.query and not parsed.fragment and
                 not parsed.path and parsed.port in (None, 443))
    except ValueError:
        valid = False
    if not valid or not token:
        raise StateStorageError("Missing or invalid Upstash HTTPS REST URL/token.")
    try:
        response = requests.post(url, json=list(command),
                                 headers={"Authorization": f"Bearer {token}"},
                                 timeout=(5, 10), allow_redirects=False)
        if response.status_code != 200:
            raise StateStorageError(f"Redis HTTP {response.status_code}; scan stopped.")
        payload = response.json()
    except (requests.RequestException, ValueError):
        raise StateStorageError("Redis request failed; scan stopped.") from None
    if not isinstance(payload, dict) or "error" in payload or "result" not in payload:
        raise StateStorageError("Redis rejected command or returned invalid data.")
    return payload["result"]


def _decode(value):
    if not isinstance(value, str):
        raise StateStorageError("Redis state has invalid format.")
    try:
        return _validate(json.loads(value))
    except ValueError:
        raise StateStorageError("Redis state contains invalid JSON.") from None


def load_state(path: Path = STATE_PATH) -> dict:
    if _backend() == "local":
        return _read_local(path)
    value = _redis("GET", REDIS_KEY)
    if value is None:
        raise StateStorageError("Redis history missing. Run explicit migration before scanning.")
    state = _decode(value)
    print(f"STATE_LOADED backend=redis seen={len(state['seen'])} hashes={len(state['sent_hashes'])}")
    return state


def save_state(state: dict, path: Path = STATE_PATH) -> None:
    _validate(state)
    # Keep dictionary identities: the scanner retains references while saving.
    for key, limit in (("seen", MAX_SEEN), ("sent_hashes", MAX_HASHES)):
        mapping = state[key]
        for old in list(mapping)[:max(0, len(mapping) - limit)]:
            del mapping[old]
    if _backend() == "redis":
        # XX prevents accidentally recreating a deleted key after initialization.
        result = _redis("SET", REDIS_KEY, json.dumps(state, ensure_ascii=False, separators=(",", ":")), "XX")
        if result != "OK":
            raise StateStorageError("Redis history write not confirmed; scan stopped.")
        print(f"STATE_SAVED backend=redis seen={len(state['seen'])} hashes={len(state['sent_hashes'])}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".state-", dir=path.parent, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(state, file, indent=2, ensure_ascii=False)
            file.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def migrate_state(path: Path = STATE_PATH) -> None:
    """Explicit, idempotent migration; never overwrite existing remote history."""
    if _backend() != "redis":
        raise StateStorageError("Migration requires QUICKLOOT_STATE_BACKEND=redis.")
    existing = _redis("GET", REDIS_KEY)
    if existing is not None:
        state = _decode(existing)
        print(f"STATE_MIGRATION already initialized; preserved seen={len(state['seen'])} hashes={len(state['sent_hashes'])}")
        return
    snapshot = _read_local(path, required=True)
    result = _redis("SET", REDIS_KEY, json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")), "NX")
    if result not in ("OK", None):
        raise StateStorageError("Unexpected migration result.")
    saved = _redis("GET", REDIS_KEY)
    if saved is None:
        raise StateStorageError("Migration verification failed; Redis history missing.")
    state = _decode(saved)
    if result == "OK" and state != snapshot:
        raise StateStorageError("Migration verification failed; history differs.")
    print(f"STATE_MIGRATION {'verified' if result == 'OK' else 'already initialized'} seen={len(state['seen'])} hashes={len(state['sent_hashes'])}")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

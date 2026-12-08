"""
Model ids a provider has retired, learned from the provider's own answers (Decision 116, TODO Task 44).

The model table (registry -> Worker -> cache -> hardcoded, Decision 110) can lag behind a provider: a retired id
stays among the defaults until the registry or a release catches up, and Model = Auto pays a failed call for it on
every start (DEFERRED D11). This module lets the app drop such an id by itself:

- A failure counts only when the provider says the model itself is gone (`gone_reason`): HTTP 400 or 404 with a
  "model does not exist / has been decommissioned / is no longer available" message. Rate limits, server errors,
  timeouts, key and billing errors, OpenRouter's routing answers and image-support refusals never count.
- Such a failure is a suspicion, held in memory. It is confirmed when, within `CONFIRM_WINDOW` seconds, the same
  key gets an answer from another model of the same provider: the key, the network and the endpoint work, so the
  model is what failed. When every model fails (an outage, a moved endpoint) nothing is retired.
- Only an id the provider's current lists offer (its defaults or `model_provider_map`) is retired, and only for
  that provider: a typed typo is not a retirement, and an id two providers share stays with the other one.
- A retired id leaves the defaults (Model = Auto, model rotation) and the Settings model picker (`offered`,
  `without_retired`). `model_provider_map` itself is untouched, because `_identify_provider()` routes by it. A
  retired id that answers again (typed by hand, or tried because every default was retired) is restored.
- The list is `retired_models.json` beside `models_config.json`. Neither it nor the log holds a key; the key is
  hashed in memory only to tell one key's suspicions from another's.
- Every confirmation is also reported to the `subscribe()`d listeners (step b): the application switches the key
  cards that name the model with that key to Auto (`retired_cards`). That includes a model retired earlier and a
  model the lists no longer offer (`listed=False`, not written to the file): the card fails either way.
- Off until `enable()`, which the app calls at start, so tests and tools never write the file by accident.
"""
import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Dict, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from src.utils.log_events import log_event

STORE_NAME = 'retired_models.json'
STORE_VERSION = 1
CONFIRM_WINDOW = 600.0                      # seconds from a "model gone" answer to the other model's answer
GONE_STATUSES = (400, 404)

# Recorded from real answers on 2026-12-03 (Groq, Google) or quoted from each provider's error format.
_RETIRED = re.compile(r'decommissioned|no longer (?:supported|available)'
                      r'|has been (?:retired|removed|shut ?down|discontinued|deprecated)', re.IGNORECASE)
_NOT_FOUND = re.compile(r'does not exist|model not exist|is not found for api version|invalid model\b'
                        r'|not a valid model id|unknown model|no such model|unable to access model', re.IGNORECASE)
_ANTHROPIC_NOT_FOUND = re.compile(r'model:\s*\S+', re.IGNORECASE)     # its not_found_error message, whole
# A 400/404 about something other than the model existing: routing, privacy settings, images, request size.
_NOT_ABOUT_THE_MODEL = re.compile(r'no endpoints found|data policy|not supported by any provider|image|vision'
                                  r'|multimodal|audio|context|token|parameter', re.IGNORECASE)

logger = logging.getLogger(__name__)

Suspicion = Tuple[float, Optional[int], str]      # (monotonic time, HTTP status, reason)


class Confirmation(NamedTuple):
    """A key was told `model` is gone and then reached another model of `provider`."""
    provider: str
    model: str
    key_digest: str             # `key_digest()` of the key; the key itself never leaves the call
    listed: bool                # whether the provider's lists offer the id (only then is it retired)


Listener = Callable[[Confirmation], None]


class _Store:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.path: Optional[str] = None
        self.retired: Dict[str, Dict[str, dict]] = {}                 # provider -> {model: record}
        self.suspects: Dict[Tuple[str, str], Dict[str, Suspicion]] = {}  # (key digest, provider) -> {model: ...}
        self.listeners: List[Listener] = []
        self.clock = time.monotonic


_store = _Store()


def gone_reason(error: BaseException, model: str = '') -> Optional[str]:
    """'retired' or 'not_found' when `error` is the provider saying `model` is gone, else None."""
    if getattr(error, 'code', None) not in GONE_STATUSES:
        return None
    text = str(getattr(error, 'detail', None) or error or '').strip()
    if 'model' not in text.lower():
        return None
    # The model's own name may contain "vision" or "audio" (llama-3.2-11b-vision-preview): judge the rest.
    rest = text.replace(model, ' ') if model else text
    if _NOT_ABOUT_THE_MODEL.search(rest):
        return None
    if _RETIRED.search(text):
        return 'retired'
    if _NOT_FOUND.search(text) or _ANTHROPIC_NOT_FOUND.fullmatch(text):
        return 'not_found'
    return None


def enable(path: Optional[str] = None) -> None:
    """Start learning and filtering; the app calls this once at start. `path` defaults to the cache folder."""
    if path is None:
        from src.core.remote_config import CACHE_DIR
        path = os.path.join(CACHE_DIR, STORE_NAME)
    with _store.lock:
        _store.path = path
        _store.retired = _load(path)
        _store.suspects.clear()


def disable() -> None:
    """Stop learning and filtering, and forget what was loaded and who listened (the file stays)."""
    with _store.lock:
        _store.path = None
        _store.retired = {}
        _store.suspects.clear()
        _store.listeners.clear()


def is_enabled() -> bool:
    return _store.path is not None


def subscribe(listener: Listener) -> Callable[[], None]:
    """Call `listener(confirmation)` for every confirmation, from the thread that made the call: a listener that
    touches the UI must only queue (Decision 43). Returns the function that unsubscribes it."""
    with _store.lock:
        _store.listeners.append(listener)

    def unsubscribe() -> None:
        with _store.lock:
            if listener in _store.listeners:
                _store.listeners.remove(listener)
    return unsubscribe


def retired() -> Dict[str, Dict[str, dict]]:
    """A copy of what is retired: provider -> {model: {'since', 'status', 'reason'}}."""
    with _store.lock:
        return {provider: {model: dict(record) for model, record in models.items()}
                for provider, models in _store.retired.items()}


def is_retired(provider: str, model: str) -> bool:
    with _store.lock:
        return model in _store.retired.get(provider, {})


def offered(provider: str, models: Sequence[str]) -> List[str]:
    """`models` without the ids retired for `provider`, in order; all of them when every one is retired, so a
    list is never emptied (the same rule as the registry's filter, Decision 115)."""
    models = list(models or [])
    with _store.lock:
        gone = set(_store.retired.get(provider, ()))
    if not gone:
        return models
    kept = [model for model in models if model not in gone]
    return kept or models


def without_retired(table: Mapping[str, Sequence[str]]) -> Dict[str, List[str]]:
    """`offered` for every provider of a provider -> models table."""
    return {provider: offered(provider, models) for provider, models in (table or {}).items()}


def note_failure(provider: str, api_key: str, model: str, error: BaseException) -> None:
    """Hold `model` as suspected gone when `error` says so; a later answer from another model confirms it."""
    if _store.path is None or not provider or not model or not api_key:
        return
    reason = gone_reason(error, model)
    if reason is None:
        return
    with _store.lock:
        pending = _store.suspects.setdefault((key_digest(api_key), provider), {})
        pending[model] = (_store.clock(), getattr(error, 'code', None), reason)


def note_success(provider: str, api_key: str, model: str) -> None:
    """`model` answered with this key: restore it if it was retired, retire the models this key was just told are
    gone when this provider's lists offer them, and report every such confirmation to the listeners."""
    if _store.path is None or not provider or not model or not api_key:
        return
    slot = (key_digest(api_key), provider)
    # The served lists are read before taking the store's lock, never under it: the configuration has a lock of
    # its own. A suspicion that arrives in between is dropped, which only retires less.
    lists = _offered_ids(provider) if slot in _store.suspects else set()
    confirmations: List[Confirmation] = []
    with _store.lock:
        changed = False
        if model in _store.retired.get(provider, {}):
            del _store.retired[provider][model]
            if not _store.retired[provider]:
                del _store.retired[provider]
            changed = True
            log_event('API', 'model.unretired', level=logging.WARNING, provider=provider, model=model)
        pending = _store.suspects.pop(slot, {})
        pending.pop(model, None)
        now = _store.clock()
        for gone, (seen, status, reason) in pending.items():
            if now - seen > CONFIRM_WINDOW:
                continue
            listed = gone in lists
            confirmations.append(Confirmation(provider, gone, slot[0], listed))
            if not listed or gone in _store.retired.get(provider, {}):
                continue
            _store.retired.setdefault(provider, {})[gone] = {
                'since': datetime.now(timezone.utc).strftime('%Y-%m-%d'), 'status': status, 'reason': reason}
            changed = True
            log_event('API', 'model.retired', level=logging.WARNING, provider=provider, model=gone,
                      status=status, reason=reason, answered=model)
        if changed:
            _save()
        listeners = list(_store.listeners)
    for confirmation in confirmations:            # outside the lock: a listener may read the store
        for listener in listeners:
            try:
                listener(confirmation)
            except Exception:
                logger.exception('[RetiredModels] a listener failed')


def key_digest(api_key: str) -> str:
    """Tells keys apart in memory; never written anywhere."""
    return hashlib.sha256(api_key.strip().encode('utf-8')).hexdigest()


def _current_lists() -> Tuple[Mapping[str, Sequence[str]], Mapping[str, Sequence[str]]]:
    """The served table's defaults and model lists, unfiltered."""
    from src.core.remote_config import get_config
    config = get_config()
    return config.default_models_by_provider, config.model_provider_map


def _offered_ids(provider: str) -> Set[str]:
    defaults, model_map = _current_lists()
    return set(defaults.get(provider) or ()) | set(model_map.get(provider) or ())


def _load(path: str) -> Dict[str, Dict[str, dict]]:
    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        logger.warning('[RetiredModels] %s unreadable, starting empty: %s', STORE_NAME, type(error).__name__)
        return {}
    table = data.get('retired') if isinstance(data, dict) else None
    if not isinstance(table, dict):
        logger.warning('[RetiredModels] %s has no retired table, starting empty', STORE_NAME)
        return {}
    result: Dict[str, Dict[str, dict]] = {}
    for provider, models in table.items():
        if not isinstance(provider, str) or not isinstance(models, dict):
            continue
        kept = {model: dict(record) for model, record in models.items()
                if isinstance(model, str) and model and isinstance(record, dict)}
        if kept:
            result[provider] = kept
    return result


def _save() -> None:
    """Write the table atomically; a failure is logged and the table stays in memory for this run."""
    path = _store.path
    if path is None:
        return
    temp = path + '.tmp'
    try:
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
        with open(temp, 'w', encoding='utf-8') as handle:
            json.dump({'version': STORE_VERSION, 'retired': _store.retired}, handle, ensure_ascii=False,
                      indent=1, sort_keys=True)
        os.replace(temp, path)
    except OSError as error:
        logger.warning('[RetiredModels] could not save %s: %s', STORE_NAME, type(error).__name__)

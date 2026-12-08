"""
Which saved key cards switch to Model = Auto after a provider answered that their model is not available
(Decision 116, step b; TODO Task 44).

`retired_models` reports a `Confirmation` when a key was told a model does not exist, was decommissioned or is no
longer available, and the same key then got an answer from another model of that provider. A card that names that
model with that key would fail the same way on every call, so it switches to Auto:

- only the cards of that key (OpenAI, Groq, xAI and Cerebras say "does not exist or you do not have access" for
  both cases, so another key may still use the model), naming exactly that model, for that provider;
- Provider stays Auto when the key's prefix names the provider (the row keeps its identity: `key_identity`
  fingerprints key and provider), and becomes the provider's name otherwise, since Auto + Auto refuses a key without
  a distinctive prefix (Decision 106);
- the Test results about the old model (`MODEL_FLAGS`) are dropped; Auto then judges each model it tries on its own.
  Everything else of the row (its id, the audio results) is kept.

Pure functions: no I/O, no Tk. The application applies the plan on the UI thread.
"""
from typing import Callable, Iterable, List, NamedTuple, Sequence, Tuple

from src.core.retired_models import Confirmation, key_digest

AUTO = 'Auto'
MODEL_FLAGS = ('vision_capable', 'file_capable', 'vision_probe_version')

Identify = Callable[[str, str], str]        # (model, key) -> provider, as AIAPIManager._identify_provider
Detect = Callable[[str], str]               # key -> provider or '', as AIAPIManager._detect_provider_from_key


class Reset(NamedTuple):
    index: int                  # the row's place in the saved list (0 is the primary key)
    before: dict
    after: dict
    confirmation: Confirmation


def _text(entry: dict, field: str) -> str:
    return str(entry.get(field) or '').strip()


def provider_of(entry: dict, identify: Identify) -> str:
    """The provider a row's calls go to: its Provider, or for Auto the one its model and key identify."""
    provider = _text(entry, 'provider') or AUTO
    if provider != AUTO:
        return provider
    return identify(_text(entry, 'model_name'), _text(entry, 'api_key')) or ''


def matches(entry: dict, confirmation: Confirmation, identify: Identify) -> bool:
    key, model = _text(entry, 'api_key'), _text(entry, 'model_name')
    if not key or not model or model != confirmation.model:
        return False
    return key_digest(key) == confirmation.key_digest and provider_of(entry, identify) == confirmation.provider


def provider_after(entry: dict, confirmation: Confirmation, detect: Detect) -> str:
    current = _text(entry, 'provider') or AUTO
    if current != AUTO:
        return current
    return AUTO if detect(_text(entry, 'api_key')) == confirmation.provider else confirmation.provider


def reset_entry(entry: dict, confirmation: Confirmation, detect: Detect) -> dict:
    """A copy of `entry` on Model = Auto, without the Test results about its old model."""
    after = dict(entry, model_name='', provider=provider_after(entry, confirmation, detect))
    for flag in MODEL_FLAGS:
        after.pop(flag, None)
    return after


def plan_resets(entries: Sequence[dict], confirmations: Iterable[Confirmation], identify: Identify,
                detect: Detect) -> Tuple[List[dict], List[Reset]]:
    """The saved list after switching every matching row to Auto, and what was switched. A confirmation repeated
    before the first one was applied finds nothing left to switch."""
    updated = [dict(entry) for entry in entries]
    resets: List[Reset] = []
    for confirmation in confirmations:
        for index, entry in enumerate(updated):
            if matches(entry, confirmation, identify):
                after = reset_entry(entry, confirmation, detect)
                resets.append(Reset(index, entry, after, confirmation))
                updated[index] = after
    return updated, resets

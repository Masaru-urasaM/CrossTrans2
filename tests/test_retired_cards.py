"""
Which key cards switch to Model = Auto after a provider answered that their model is not available
(Decision 116 step b, TODO Task 44): the plan (`retired_cards`, pure) and how the application applies it on the
UI thread (`TranslatorApp._apply_retirements` on a stand-in app, with the in-memory `SettingsConfig`). No Tk, no
disk, no network.
"""
import logging
import queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import retired_cards as rc
from src.core.key_identity import normalize
from src.core.retired_models import Confirmation, key_digest
from src.ui import i18n

GROQ_KEY = 'gsk_fixture-card-key-0001'
OTHER_GROQ_KEY = 'gsk_fixture-card-key-0002'
DEEPSEEK_KEY = 'sk-fixture-deepseek-0003'          # no distinctive prefix: Auto + Auto cannot place it
PATTERNS = {'gsk_': 'Groq', 'AIza': 'Google'}
MAP = {'Groq': ['groq-gone', 'groq-b'], 'DeepSeek': ['deepseek-gone', 'deepseek-b'], 'Together': ['groq-gone']}


def detect(key):
    return next((provider for prefix, provider in PATTERNS.items() if key.startswith(prefix)), '')


def identify(model, key):
    """Like `_identify_provider`: the map first (the key decides between claimants), then the key's prefix."""
    claimants = [provider for provider, models in MAP.items() if model in models]
    if len(claimants) > 1 and detect(key) in claimants:
        return detect(key)
    return claimants[0] if claimants else detect(key)


def confirmed(provider='Groq', model='groq-gone', key=GROQ_KEY, listed=True):
    return Confirmation(provider, model, key_digest(key), listed)


def row(key=GROQ_KEY, model='groq-gone', provider='Groq', **extra):
    return {'api_key': key, 'model_name': model, 'provider': provider, **extra}


@pytest.mark.parametrize('entry', [row(), row(provider='Auto'), row(model=' groq-gone ')],
                         ids=['named-provider', 'auto-provider', 'padded-model'])
def test_the_card_of_that_key_and_model_matches(entry):
    assert rc.matches(entry, confirmed(), identify)


@pytest.mark.parametrize('entry', [row(key=OTHER_GROQ_KEY), row(model='groq-b'), row(model=''),
                                   row(provider='Together'), row(key='')],
                         ids=['other-key', 'other-model', 'auto-model', 'other-provider', 'no-key'])
def test_other_cards_do_not(entry):
    assert not rc.matches(entry, confirmed(), identify)


def test_an_auto_provider_card_matches_through_the_provider_its_model_and_key_identify():
    # groq-gone is listed by Groq and Together; a gsk_ key makes it Groq's
    assert rc.provider_of(row(provider='Auto'), identify) == 'Groq'
    assert not rc.matches(row(provider='Auto'), confirmed(provider='Together'), identify)


def test_reset_puts_the_model_on_auto_and_drops_the_old_models_test_results():
    entry = row(id='4f1d6a62-6bd5-4b3c-9d1e-2f7a3b5c8d90', vision_capable=True, file_capable=True,
                vision_probe_version=3, audio_capable=True, audio_model='whisper-x')
    after = rc.reset_entry(entry, confirmed(), detect)
    assert after == {'api_key': GROQ_KEY, 'model_name': '', 'provider': 'Groq',
                     'id': '4f1d6a62-6bd5-4b3c-9d1e-2f7a3b5c8d90', 'audio_capable': True,
                     'audio_model': 'whisper-x'}
    assert entry['model_name'] == 'groq-gone' and entry['vision_capable'] is True       # a copy


def test_an_auto_provider_stays_auto_when_the_keys_prefix_names_the_provider():
    assert rc.reset_entry(row(provider='Auto'), confirmed(), detect)['provider'] == 'Auto'


def test_an_auto_provider_is_named_when_the_key_has_no_distinctive_prefix():
    entry = row(key=DEEPSEEK_KEY, model='deepseek-gone', provider='Auto')
    confirmation = confirmed('DeepSeek', 'deepseek-gone', DEEPSEEK_KEY)
    assert rc.matches(entry, confirmation, identify)
    assert rc.reset_entry(entry, confirmation, detect)['provider'] == 'DeepSeek'     # Auto + Auto would refuse it


def test_plan_switches_every_matching_row_and_leaves_the_others():
    entries = [row(), row(key=OTHER_GROQ_KEY), row(model='groq-b'), row(provider='Auto')]
    updated, resets = rc.plan_resets(entries, [confirmed()], identify, detect)
    assert [reset.index for reset in resets] == [0, 3]
    assert [entry['model_name'] for entry in updated] == ['', 'groq-gone', 'groq-b', '']
    assert entries[0]['model_name'] == 'groq-gone'                                   # the input is not changed
    assert resets[0].before == entries[0] and resets[0].after == updated[0]


def test_a_repeated_confirmation_finds_nothing_left_to_switch():
    updated, resets = rc.plan_resets([row()], [confirmed(), confirmed()], identify, detect)
    assert len(resets) == 1 and updated[0]['model_name'] == ''


def test_an_unlisted_model_still_switches_its_card():
    # claude-haiku-4-5 style: the lists no longer offer the id, so it is not retired, but the card is broken
    updated, resets = rc.plan_resets([row(model='groq-alias')], [confirmed(model='groq-alias', listed=False)],
                                     identify, detect)
    assert len(resets) == 1 and not resets[0].confirmation.listed


def test_nothing_to_switch_returns_the_list_unchanged():
    entries = [row(model='groq-b')]
    updated, resets = rc.plan_resets(entries, [confirmed()], identify, detect)
    assert updated == entries and resets == []


@pytest.mark.parametrize('provider', ['Auto', 'Groq'])
def test_the_rows_identity_survives_the_save(provider):
    saved = normalize([row(provider=provider)])
    updated, _ = rc.plan_resets(saved, [confirmed()], identify, detect)
    assert normalize(updated, saved)[0]['id'] == saved[0]['id']        # the usage numbers stay with the card


# --------------------------------------------------------------------------- #
# The application applies the plan on the UI thread (TranslatorApp._apply_retirements)
# --------------------------------------------------------------------------- #
ROW_ID = '4f1d6a62-6bd5-4b3c-9d1e-2f7a3b5c8d90'


def application(entries, page=None):
    from tests.settings_support import SettingsConfig
    config = SettingsConfig()
    config.set_api_keys(entries)
    config.saves = 0
    manager = SimpleNamespace(_identify_provider=identify, _detect_provider_from_key=detect)
    return SimpleNamespace(retirement_events=queue.SimpleQueue(), config=config, toast=Mock(),
                           translation_service=SimpleNamespace(api_manager=manager),
                           _api_keys_changed=Mock(), _open_providers_page=lambda: page)


def apply(app, *confirmations):
    from src.app import TranslatorApp
    for confirmation in confirmations:
        app.retirement_events.put(confirmation)
    TranslatorApp._apply_retirements(app)


def test_the_application_switches_the_card_saves_and_says_so_once(caplog):
    from src.app import RETIRED_TOAST_MS
    app = application([row(id=ROW_ID), row(key=OTHER_GROQ_KEY)])
    with caplog.at_level(logging.INFO):
        apply(app, confirmed())
    first, second = app.config.get_api_keys()
    assert (first['model_name'], first['provider'], first['id']) == ('', 'Groq', ROW_ID)
    assert second['model_name'] == 'groq-gone'                          # another key may still use it
    assert app.config.saves == 2                                        # the rows, then the toggles
    app._api_keys_changed.assert_called_once()
    app.toast.show_info.assert_called_once_with(
        'Groq answered that groq-gone is not available. Primary key now uses Auto.', duration=RETIRED_TOAST_MS)
    [event] = [r for r in caplog.records if getattr(r, 'event', None) == 'key.model_auto']
    assert event.data == {'key_slot': 1, 'provider': 'Groq', 'model': 'groq-gone', 'listed': True}
    assert GROQ_KEY not in caplog.text


def test_a_repeated_confirmation_switches_and_says_nothing_more():
    app = application([row()])
    apply(app, confirmed(), confirmed())
    apply(app, confirmed())
    apply(app)                                                          # nothing queued
    assert app.toast.show_info.call_count == 1 and app.config.saves == 2
    app._api_keys_changed.assert_called_once()


def test_image_and_file_reading_follow_the_flags_left_after_the_switch():
    app = application([row(vision_capable=True, file_capable=True),
                       row(key=OTHER_GROQ_KEY, model='groq-b', vision_capable=False, file_capable=True)])
    app.config._config.update(vision_enabled=True, file_processing_enabled=True)
    apply(app, confirmed())
    assert app.config.get('vision_enabled') is False                   # the only image-reading card was switched
    assert app.config.get('file_processing_enabled') is True           # the other card still reads files


def test_a_confirmation_no_card_matches_changes_nothing():
    app = application([row(key=OTHER_GROQ_KEY)])
    apply(app, confirmed())
    assert app.config.saves == 0 and app.config.get_api_keys()[0]['model_name'] == 'groq-gone'
    app._api_keys_changed.assert_not_called()
    app.toast.show_info.assert_not_called()


def test_an_open_settings_page_saves_what_was_typed_first_and_then_shows_the_switch():
    calls = []
    page = Mock()
    app = application([row(), row(key=OTHER_GROQ_KEY)], page=page)

    def typed_and_saved():
        calls.append('flush')
        entries = app.config.get_api_keys()
        entries[1]['model_name'] = 'groq-b'                             # an edit on another card
        app.config.set_api_keys(entries)
    page.flush_edits.side_effect = typed_and_saved
    page.show_auto_resets.side_effect = lambda resets: calls.append(
        ('show', [r.index for r in resets], [r.after == app.config.get_api_keys()[r.index] for r in resets]))
    apply(app, confirmed())
    assert calls == ['flush', ('show', [0], [True])]                    # the page gets the rows as saved
    assert [entry['model_name'] for entry in app.config.get_api_keys()] == ['', 'groq-b']   # the edit survived


def test_a_backup_card_is_named_by_its_place_and_the_message_is_translated(monkeypatch):
    monkeypatch.setattr(i18n, '_language', 'ja')
    app = application([row(key=OTHER_GROQ_KEY), row()])
    apply(app, confirmed())
    message = app.toast.show_info.call_args.args[0]
    assert message == 'Groqから「groq-goneは利用できない」との応答がありました。予備のキー 1のモデルを自動にしました。'


def test_the_cards_note_and_its_shortened_form_are_translated(monkeypatch):
    from src.ui.settings.page_providers import MODEL_SET_TO_AUTO
    monkeypatch.setattr(i18n, '_language', 'ja')
    assert i18n.tr(MODEL_SET_TO_AUTO.format(model='groq-gone')) == (
        'モデルを自動にしました：groq-goneは利用できません。テストを押すと、読み取れる内容を確認できます。')
    # a long model name makes the card show the first sentence only (KeyCard.set_status)
    assert i18n.tr('Model set to Auto: groq-gone is not available.') == 'モデルを自動にしました：groq-goneは利用できません。'

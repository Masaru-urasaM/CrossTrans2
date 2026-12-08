"""
Models a provider has retired, learned from its own answers (Decision 116, TODO Task 44).

A "model gone" answer is only a suspicion until the same key gets an answer from another model of the same
provider; then the id leaves the defaults and the picker for good, unless it answers again. Nothing here reaches
the network: the provider's answers are `ProviderRequestError`s built from recorded or documented bodies, the
store writes to `tmp_path`, and the served lists are fixed tables.
"""
import json
import logging
from types import SimpleNamespace

import pytest

from src.core import api_manager as module
from src.core import key_testing as kt
from src.core import retired_models as rm
from src.core.api_manager import AIAPIManager, ProviderRequestError
from src.core.translation_task import TranslationStopped

DEFAULTS = {'Groq': ['groq-a', 'groq-b'], 'Google': ['gem-a', 'gem-b', 'gem-c'],
            'Cerebras': ['shared', 'cer-b'], 'SambaNova': ['shared', 'sam-b']}
MAP = {'Groq': ['groq-a', 'groq-b', 'groq-c'], 'Google': ['gem-a', 'gem-b', 'gem-c'],
       'Cerebras': ['shared', 'cer-b'], 'SambaNova': ['shared', 'sam-b']}
KEY = 'gsk_fixture-secret-key-0001'
OTHER_KEY = 'gsk_fixture-secret-key-0002'


def gone(model, code=404):
    return ProviderRequestError(code, f'The model `{model}` does not exist or you do not have access to it.')


def decommissioned(model):
    return ProviderRequestError(400, f'The model `{model}` has been decommissioned and is no longer supported. '
                                     'Please refer to https://console.groq.com/docs/deprecations for a '
                                     'recommendation on which model to use instead.')


@pytest.fixture
def store(tmp_path, monkeypatch):
    """An enabled store in `tmp_path`, the fixed lists above, and a clock the test moves."""
    path = tmp_path / 'CrossTrans2' / rm.STORE_NAME
    clock = [1000.0]
    monkeypatch.setattr(rm, '_current_lists', lambda: (DEFAULTS, MAP))
    monkeypatch.setattr(rm._store, 'clock', lambda: clock[0])
    rm.enable(str(path))
    yield SimpleNamespace(path=path, clock=clock)
    rm.disable()


def events(caplog, name):
    return [record for record in caplog.records if getattr(record, 'event', None) == name]


# --------------------------------------------------------------------------- #
# What counts as "the model is gone"
# --------------------------------------------------------------------------- #
# Recorded on 2026-12-03 with the developer's Groq and Google keys (scratch config copy, Phase 69).
RECORDED = [
    ('groq-404', 404, 'llama-3.3-70b-versatile',
     'The model `llama-3.3-70b-versatile` does not exist or you do not have access to it.', 'not_found'),
    ('groq-decommissioned', 400, 'llama3-8b-8192',
     'The model `llama3-8b-8192` has been decommissioned and is no longer supported. Please refer to '
     'https://console.groq.com/docs/deprecations for a recommendation on which model to use instead.', 'retired'),
    ('groq-unknown', 404, 'no-such-model-ct2probe',
     'The model `no-such-model-ct2probe` does not exist or you do not have access to it. Please pass the full '
     'model_id including any prefixes.', 'not_found'),
    ('google-not-found', 404, 'gemini-1.5-flash',
     'models/gemini-1.5-flash is not found for API version v1beta, or is not supported for generateContent. '
     'Call ModelService.ListModels to see the list of available models and their supported methods.', 'not_found'),
    ('google-no-longer-available', 404, 'gemini-2.0-flash',
     'This model models/gemini-2.0-flash is no longer available. Please update your code to use '
     'models/gemini-3.8-flash for the latest features and improvements. We recommend you to use the '
     'Interactions API (https://aistudio.google.com/docs/get-started).', 'retired'),
]
# Each provider's documented error format, as `_provider_error` reduces it to the message.
DOCUMENTED = [
    ('anthropic', 404, 'claude-3-5-sonnet-20241022', 'model: claude-3-5-sonnet-20241022', 'not_found'),
    ('openai-deprecated', 404, 'text-davinci-003',
     'The model `text-davinci-003` has been deprecated, learn more here: '
     'https://platform.openai.com/docs/deprecations', 'retired'),
    ('mistral', 400, 'mistral-old', 'Invalid model: mistral-old', 'not_found'),
    ('deepseek', 400, 'deepseek-chat', 'Model Not Exist', 'not_found'),
    ('perplexity', 400, 'sonar-old', "Invalid model 'sonar-old'. Permitted models can be found in the "
                                     'documentation at https://docs.perplexity.ai/getting-started/models.',
     'not_found'),
    ('siliconflow', 400, 'Qwen/Old', 'Model does not exist. Please check it carefully.', 'not_found'),
    ('together', 404, 'meta-llama/Old', 'Unable to access model meta-llama/Old. Please visit '
                                        'https://api.together.ai/models to view the list of supported models.',
     'not_found'),
    ('openrouter-invalid', 400, 'vendor/old', 'vendor/old is not a valid model ID', 'not_found'),
    ('groq-vision-name', 400, 'llama-3.2-11b-vision-preview',
     'The model `llama-3.2-11b-vision-preview` has been decommissioned and is no longer supported.', 'retired'),
]
NOT_GONE = [
    ('rate-limit', 429, 'fixture-m', 'Rate limit reached for model `fixture-m` in organization on tokens per minute'),
    ('overloaded', 503, 'fixture-m', 'The model is overloaded. Please try again later.'),
    ('server', 500, 'fixture-m', 'The model `fixture-m` does not exist or you do not have access to it.'),
    ('forbidden', 403, 'fixture-m', 'The model `fixture-m` does not exist or you do not have access to it.'),
    ('bad-key', 401, 'fixture-m', 'Invalid API key'),
    ('billing', 402, 'fixture-m', 'Payment required to use model fixture-m'),
    ('openrouter-no-endpoints', 404, 'vendor/free:free', 'No endpoints found for vendor/free:free.'),
    ('openrouter-data-policy', 404, 'vendor/free:free',
     'No endpoints found matching your data policy (Free model publication). Configure: '
     'https://openrouter.ai/settings/privacy'),
    ('openrouter-image', 404, 'vendor/text', 'No endpoints found that support image input'),
    ('text-only-model', 400, 'fixture-m', 'The model `fixture-m` does not support image input.'),
    ('parameter', 400, 'gpt-x', "Unsupported parameter: 'max_tokens' is not supported with this model. "
                                "Use 'max_completion_tokens' instead."),
    ('parameter-deprecated', 400, 'fixture-m', 'The parameter `max_tokens` has been deprecated for model fixture-m.'),
    ('context', 400, 'fixture-m', "This model's maximum context length is 8192 tokens. However, you requested 9000."),
    ('huggingface-providers', 404, 'hf/x',
     "The requested model 'hf/x' is not supported by any provider you have enabled."),
    ('wrong-url', 404, 'fixture-m', 'Not Found'),
    ('no-detail', 400, 'fixture-m', 'Request rejected'),
    ('image-invalid-model', 400, 'fixture-m', 'Invalid model fixture-m for image input: send text only.'),
]


@pytest.mark.parametrize('name, code, model, detail, reason', RECORDED + DOCUMENTED,
                         ids=[case[0] for case in RECORDED + DOCUMENTED])
def test_a_provider_saying_the_model_is_gone_is_recognised(name, code, model, detail, reason):
    assert rm.gone_reason(ProviderRequestError(code, detail), model) == reason


@pytest.mark.parametrize('name, code, model, detail', NOT_GONE, ids=[case[0] for case in NOT_GONE])
def test_answers_that_are_not_about_the_model_existing_are_not(name, code, model, detail):
    assert rm.gone_reason(ProviderRequestError(code, detail), model) is None


@pytest.mark.parametrize('error', [RuntimeError('Network error after 3 retries: model does not exist'),
                                   TranslationStopped(), ValueError('')],
                         ids=['no-status', 'stopped', 'empty'])
def test_an_error_without_an_http_status_is_not(error):
    assert rm.gone_reason(error, 'm') is None


# --------------------------------------------------------------------------- #
# Suspicion, confirmation, restoration
# --------------------------------------------------------------------------- #
def test_a_gone_model_is_retired_once_another_model_of_the_same_key_answers(store, caplog):
    rm.note_failure('Groq', KEY, 'groq-a', gone('groq-a'))
    assert rm.retired() == {} and not store.path.exists()
    with caplog.at_level(logging.INFO):
        rm.note_success('Groq', KEY, 'groq-b')
    record = rm.retired()['Groq']['groq-a']
    assert (record['status'], record['reason']) == (404, 'not_found')
    assert len(record['since']) == 10                                  # YYYY-MM-DD
    assert json.loads(store.path.read_text(encoding='utf-8')) == {'version': 1, 'retired': rm.retired()}
    [event] = events(caplog, 'model.retired')
    assert event.levelno == logging.WARNING
    assert event.data == {'provider': 'Groq', 'model': 'groq-a', 'status': 404, 'reason': 'not_found',
                          'answered': 'groq-b'}


def test_a_decommissioned_model_is_retired_with_that_reason(store):
    rm.note_failure('Groq', KEY, 'groq-a', decommissioned('groq-a'))
    rm.note_success('Groq', KEY, 'groq-c')                              # any model the key reaches
    assert rm.retired()['Groq']['groq-a']['reason'] == 'retired'


def test_a_gone_answer_alone_retires_nothing(store):
    rm.note_failure('Groq', KEY, 'groq-a', gone('groq-a'))
    rm.note_failure('Groq', KEY, 'groq-b', gone('groq-b'))             # an outage, or a moved endpoint
    assert rm.retired() == {} and not store.path.exists()


def test_another_keys_answer_does_not_confirm(store):
    rm.note_failure('Groq', KEY, 'groq-a', gone('groq-a'))
    rm.note_success('Groq', OTHER_KEY, 'groq-b')
    assert rm.retired() == {}


def test_another_providers_answer_does_not_confirm(store):
    rm.note_failure('Google', KEY, 'gem-a', gone('gem-a'))
    rm.note_success('Groq', KEY, 'groq-b')
    assert rm.retired() == {}


def test_the_same_models_answer_clears_the_suspicion(store):
    rm.note_failure('Groq', KEY, 'groq-a', gone('groq-a'))
    rm.note_success('Groq', KEY, 'groq-a')                              # it answered after all
    rm.note_success('Groq', KEY, 'groq-b')
    assert rm.retired() == {}


def test_a_suspicion_older_than_the_window_is_dropped(store):
    rm.note_failure('Groq', KEY, 'groq-a', gone('groq-a'))
    store.clock[0] += rm.CONFIRM_WINDOW + 1
    rm.note_success('Groq', KEY, 'groq-b')
    assert rm.retired() == {}


def test_a_suspicion_inside_the_window_is_confirmed(store):
    rm.note_failure('Groq', KEY, 'groq-a', gone('groq-a'))
    store.clock[0] += rm.CONFIRM_WINDOW - 1
    rm.note_success('Groq', KEY, 'groq-b')
    assert 'groq-a' in rm.retired()['Groq']


def test_an_id_the_lists_do_not_offer_is_not_retired(store, caplog):
    rm.note_failure('Groq', KEY, 'groq-typo', gone('groq-typo'))
    with caplog.at_level(logging.INFO):
        rm.note_success('Groq', KEY, 'groq-b')
    assert rm.retired() == {} and not events(caplog, 'model.retired')


def test_a_shared_id_is_retired_only_for_the_provider_that_refused_it(store):
    rm.note_failure('Cerebras', KEY, 'shared', gone('shared'))
    rm.note_success('Cerebras', KEY, 'cer-b')
    assert rm.is_retired('Cerebras', 'shared') and not rm.is_retired('SambaNova', 'shared')
    assert rm.offered('SambaNova', DEFAULTS['SambaNova']) == ['shared', 'sam-b']


@pytest.mark.parametrize('name, code, model, detail', NOT_GONE, ids=[case[0] for case in NOT_GONE])
def test_errors_that_are_not_about_the_model_never_retire_it(store, name, code, model, detail):
    rm.note_failure('Groq', KEY, 'groq-a', ProviderRequestError(code, detail.replace(model, 'groq-a')))
    rm.note_success('Groq', KEY, 'groq-b')
    assert rm.retired() == {}


def test_two_gone_models_are_retired_by_one_answer(store, caplog):
    rm.note_failure('Google', KEY, 'gem-a', gone('gem-a'))
    rm.note_failure('Google', KEY, 'gem-b', gone('gem-b'))
    with caplog.at_level(logging.INFO):
        rm.note_success('Google', KEY, 'gem-c')
    assert sorted(rm.retired()['Google']) == ['gem-a', 'gem-b']
    assert len(events(caplog, 'model.retired')) == 2


def test_a_retired_model_that_answers_again_is_restored(store, caplog):
    rm.note_failure('Groq', KEY, 'groq-a', gone('groq-a'))
    rm.note_success('Groq', KEY, 'groq-b')
    with caplog.at_level(logging.INFO):
        rm.note_success('Groq', OTHER_KEY, 'groq-a')                    # any key: the provider serves it
    assert rm.retired() == {}
    assert json.loads(store.path.read_text(encoding='utf-8'))['retired'] == {}
    [event] = events(caplog, 'model.unretired')
    assert event.data == {'provider': 'Groq', 'model': 'groq-a'}


def test_a_second_confirmation_keeps_the_first_date(store):
    rm.note_failure('Groq', KEY, 'groq-a', gone('groq-a'))
    rm.note_success('Groq', KEY, 'groq-b')
    first = rm.retired()['Groq']['groq-a']
    rm.note_failure('Groq', KEY, 'groq-a', decommissioned('groq-a'))
    rm.note_success('Groq', KEY, 'groq-b')
    assert rm.retired()['Groq']['groq-a'] == first


# --------------------------------------------------------------------------- #
# Filtering
# --------------------------------------------------------------------------- #
def retire(provider, *models, answered):
    for model in models:
        rm.note_failure(provider, KEY, model, gone(model))
    rm.note_success(provider, KEY, answered)


def test_offered_leaves_out_retired_ids_in_order(store):
    retire('Google', 'gem-b', answered='gem-c')
    assert rm.offered('Google', ['gem-a', 'gem-b', 'gem-c']) == ['gem-a', 'gem-c']
    assert rm.offered('Groq', ['groq-a', 'groq-b']) == ['groq-a', 'groq-b']


def test_offered_never_empties_a_list(store):
    retire('Groq', 'groq-a', 'groq-b', answered='groq-c')
    assert rm.offered('Groq', ['groq-a', 'groq-b']) == ['groq-a', 'groq-b']
    assert rm.offered('Groq', []) == []


def test_without_retired_filters_every_provider_and_leaves_the_table_alone(store):
    retire('Groq', 'groq-a', answered='groq-b')
    table = {provider: list(models) for provider, models in MAP.items()}
    result = rm.without_retired(table)
    assert result['Groq'] == ['groq-b', 'groq-c'] and result['Google'] == MAP['Google']
    assert table == MAP                                                 # the served table is not changed


def test_a_disabled_store_learns_nothing_and_filters_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(rm, '_current_lists', lambda: (DEFAULTS, MAP))
    rm.disable()
    rm.note_failure('Groq', KEY, 'groq-a', gone('groq-a'))
    rm.note_success('Groq', KEY, 'groq-b')
    assert not rm.is_enabled() and rm.retired() == {}
    assert rm.offered('Groq', ['groq-a', 'groq-b']) == ['groq-a', 'groq-b']
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------- #
# The file
# --------------------------------------------------------------------------- #
def test_the_table_survives_a_restart(store):
    retire('Groq', 'groq-a', answered='groq-b')
    before = rm.retired()
    rm.disable()
    assert rm.retired() == {}
    rm.enable(str(store.path))
    assert rm.retired() == before and rm.offered('Groq', DEFAULTS['Groq']) == ['groq-b']


@pytest.mark.parametrize('content', ['{not json', '[]', '{"version": 1, "retired": []}',
                                     '{"version": 1, "retired": {"Groq": ["groq-a"], "": {"x": 1}}}'],
                         ids=['garbage', 'list', 'table-is-list', 'entries-malformed'])
def test_an_unreadable_file_starts_empty_and_is_replaced_by_the_next_retirement(store, content):
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text(content, encoding='utf-8')
    rm.enable(str(store.path))
    assert rm.retired() == {}
    retire('Groq', 'groq-a', answered='groq-b')
    assert json.loads(store.path.read_text(encoding='utf-8'))['retired']['Groq']['groq-a']['reason'] == 'not_found'


def test_a_well_formed_entry_beside_malformed_ones_is_kept(store):
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text(json.dumps({'version': 1, 'retired': {
        'Groq': {'groq-a': {'since': '2026-12-01', 'status': 400, 'reason': 'retired'}, 'groq-b': 'bad'},
        'Google': []}}), encoding='utf-8')
    rm.enable(str(store.path))
    assert rm.retired() == {'Groq': {'groq-a': {'since': '2026-12-01', 'status': 400, 'reason': 'retired'}}}


def test_a_failed_save_keeps_the_table_for_this_run(tmp_path, monkeypatch, caplog):
    blocker = tmp_path / 'not-a-folder'
    blocker.write_text('x', encoding='utf-8')
    monkeypatch.setattr(rm, '_current_lists', lambda: (DEFAULTS, MAP))
    rm.enable(str(blocker / rm.STORE_NAME))
    try:
        with caplog.at_level(logging.WARNING):
            retire('Groq', 'groq-a', answered='groq-b')
        assert rm.is_retired('Groq', 'groq-a')
        assert any('could not save' in record.getMessage() for record in caplog.records)
    finally:
        rm.disable()


def test_neither_the_file_nor_the_log_holds_the_key(store, caplog):
    with caplog.at_level(logging.DEBUG):
        retire('Groq', 'groq-a', answered='groq-b')
        rm.note_success('Groq', KEY, 'groq-a')
        retire('Groq', 'groq-a', answered='groq-b')
    written = store.path.read_text(encoding='utf-8') + caplog.text
    for secret in (KEY, KEY[:12], KEY[4:]):
        assert secret not in written


def test_enable_defaults_to_the_folder_of_the_model_cache(monkeypatch, tmp_path):
    from src.core import remote_config
    monkeypatch.setattr(remote_config, 'CACHE_DIR', str(tmp_path))
    rm.enable()
    try:
        assert rm._store.path == str(tmp_path / rm.STORE_NAME)
    finally:
        rm.disable()


# --------------------------------------------------------------------------- #
# Through AIAPIManager: Auto, rotation, multimodal and the Settings Test
# --------------------------------------------------------------------------- #
@pytest.fixture
def api(store, monkeypatch):
    """A manager whose provider answers come from `api.gone` (models that say they are gone) and `api.down`
    (models that fail for another reason); everything else answers."""
    served = SimpleNamespace(default_models_by_provider=DEFAULTS, model_provider_map=MAP, provider_api_urls={})
    monkeypatch.setattr(module, 'get_config', lambda: served)
    monkeypatch.setattr(AIAPIManager, '_working_models_cache', {})
    manager = AIAPIManager()
    manager.gone, manager.down, manager.calls = set(), set(), []

    def answer(provider, key, model, *args):
        manager.calls.append(model)
        if model in manager.gone:
            raise gone(model)
        if model in manager.down:
            raise ProviderRequestError(503, 'The service is overloaded')
        return 'Answer'
    manager._route_generate_content = answer
    manager._route_generate_multimodal = answer
    return manager


def keys(model=''):
    return [{'api_key': KEY, 'provider': 'Groq', 'model_name': model}]


def test_auto_retires_a_gone_default_and_skips_it_from_then_on(api):
    api.configure(keys())
    api.gone = {'groq-a'}
    assert api.translate('Prompt') == 'Answer'
    assert api.calls == ['groq-a', 'groq-b']
    assert rm.is_retired('Groq', 'groq-a')
    AIAPIManager._working_models_cache.clear()                          # as after a restart
    api.calls.clear()
    assert api.translate('Prompt') == 'Answer'
    assert api.calls == ['groq-b']


def test_rotation_retires_the_cards_gone_model(api):
    api.configure(keys('groq-a'), model_rotation_enabled=True)
    api.gone = {'groq-a'}
    assert api.translate('Prompt') == 'Answer'
    assert api.calls == ['groq-a', 'groq-b'] and rm.is_retired('Groq', 'groq-a')


def test_rotation_skips_a_retired_default(api):
    retire('Groq', 'groq-b', answered='groq-c')
    api.configure(keys('groq-c'), model_rotation_enabled=True)
    api.down = {'groq-c'}
    assert api.translate('Prompt') == 'Answer'
    assert api.calls == ['groq-c', 'groq-a']                            # groq-b is not tried


def test_when_every_model_fails_nothing_is_retired(api):
    api.configure(keys())
    api.gone = {'groq-a', 'groq-b'}
    with pytest.raises(Exception):
        api.translate('Prompt')
    assert rm.retired() == {}


def test_a_model_that_is_only_down_is_not_retired(api):
    api.configure(keys())
    api.down = {'groq-a'}
    assert api.translate('Prompt') == 'Answer'
    assert rm.retired() == {}


def test_a_multimodal_call_reports_too(api):
    api.configure(keys())
    api.gone = {'groq-a'}
    assert api.translate_multimodal('Prompt', file_contents={'notes.txt': 'text'}) == 'Answer'
    assert api.calls == ['groq-a', 'groq-b'] and rm.is_retired('Groq', 'groq-a')


def test_the_settings_test_retires_and_a_named_test_restores(api):
    api.gone = {'groq-a'}
    outcome = kt.run(api, [('Groq', 'groq-a'), ('Groq', 'groq-b')], KEY)
    assert outcome.ok and outcome.model == 'groq-b'
    assert rm.is_retired('Groq', 'groq-a')
    api.gone.clear()                                                    # the provider serves it again
    assert api.test_connection('groq-a', KEY, 'Groq') is True
    assert not rm.is_retired('Groq', 'groq-a')


def test_a_retired_model_still_routes_to_its_provider(api):
    retire('Groq', 'groq-c', answered='groq-b')
    assert api._identify_provider('groq-c', KEY) == 'Groq'              # model_provider_map is not filtered


# --------------------------------------------------------------------------- #
# Step (b): confirmations reach the listeners (the application switches cards)
# --------------------------------------------------------------------------- #
@pytest.fixture
def heard(store):
    received = []
    rm.subscribe(received.append)
    return received


def test_a_new_retirement_is_reported_with_the_keys_digest_only(store, heard):
    retire('Groq', 'groq-a', answered='groq-b')
    assert heard == [rm.Confirmation('Groq', 'groq-a', rm.key_digest(KEY), True)]
    assert KEY not in repr(heard)


def test_a_model_retired_earlier_is_reported_again_but_logged_once(store, heard, caplog):
    retire('Groq', 'groq-a', answered='groq-b')
    caplog.clear()
    with caplog.at_level(logging.INFO):
        retire('Groq', 'groq-a', answered='groq-b')
    assert len(heard) == 2 and not events(caplog, 'model.retired')


def test_an_unlisted_model_is_reported_but_not_retired(store, heard):
    rm.note_failure('Groq', KEY, 'groq-alias', gone('groq-alias'))
    rm.note_success('Groq', KEY, 'groq-b')
    assert heard == [rm.Confirmation('Groq', 'groq-alias', rm.key_digest(KEY), False)]
    assert rm.retired() == {} and not store.path.exists()


def test_nothing_is_reported_without_a_confirmation(store, heard):
    rm.note_failure('Groq', KEY, 'groq-a', gone('groq-a'))
    rm.note_failure('Groq', KEY, 'groq-b', gone('groq-b'))              # an outage: no answer at all
    rm.note_failure('Google', KEY, 'gem-a', gone('gem-a'))
    rm.note_success('Google', KEY, 'gem-a')                             # the same model answered after all
    rm.note_failure('Google', KEY, 'gem-b', gone('gem-b'))
    store.clock[0] += rm.CONFIRM_WINDOW + 1
    rm.note_success('Google', KEY, 'gem-c')                             # too late
    assert heard == []


def test_a_failing_listener_neither_breaks_the_call_nor_the_others(store, heard, caplog):
    def broken(confirmation):
        raise RuntimeError('listener fixture')
    rm.subscribe(broken)
    later = []
    rm.subscribe(later.append)
    with caplog.at_level(logging.ERROR):
        retire('Groq', 'groq-a', answered='groq-b')
    assert len(heard) == 1 and len(later) == 1 and rm.is_retired('Groq', 'groq-a')
    assert any('a listener failed' in record.getMessage() for record in caplog.records)


def test_listeners_are_called_outside_the_stores_lock(store):
    import threading
    other_thread_got_the_lock = []

    def listener(confirmation):
        def grab():
            if rm._store.lock.acquire(timeout=1):
                rm._store.lock.release()
                other_thread_got_the_lock.append(True)
        worker = threading.Thread(target=grab)
        worker.start()
        worker.join()
    rm.subscribe(listener)
    retire('Groq', 'groq-a', answered='groq-b')
    assert other_thread_got_the_lock == [True]


def test_unsubscribe_and_disable_stop_the_reports(store):
    received = []
    unsubscribe = rm.subscribe(received.append)
    unsubscribe()
    unsubscribe()                                                       # twice is harmless
    retire('Groq', 'groq-a', answered='groq-b')
    later = []
    rm.subscribe(later.append)
    rm.disable()
    rm.enable(str(store.path))
    retire('Groq', 'groq-b', answered='groq-c')
    assert received == [] and later == []


def test_the_digest_ignores_surrounding_spaces_and_tells_keys_apart():
    assert rm.key_digest(f'  {KEY} ') == rm.key_digest(KEY) != rm.key_digest(OTHER_KEY)
    assert KEY not in rm.key_digest(KEY)


# --------------------------------------------------------------------------- #
# Step (b): with rotation off, a card's "model gone" answer still tries the defaults
# --------------------------------------------------------------------------- #
def test_with_rotation_off_a_cards_gone_model_still_reaches_a_default(api, heard):
    api.configure(keys('groq-a'), model_rotation_enabled=False)
    api.gone = {'groq-a'}
    assert api.translate('Prompt') == 'Answer'
    assert api.calls == ['groq-a', 'groq-b'] and rm.is_retired('Groq', 'groq-a')
    assert heard == [rm.Confirmation('Groq', 'groq-a', rm.key_digest(KEY), True)]


def test_with_rotation_off_other_failures_still_move_to_the_next_key(api):
    api.configure(keys('groq-a') + [{'api_key': OTHER_KEY, 'provider': 'Groq', 'model_name': 'groq-c'}],
                  model_rotation_enabled=False)
    api.down = {'groq-a'}
    assert api.translate('Prompt') == 'Answer'
    assert api.calls == ['groq-a', 'groq-c']                            # no rotation on the first key


def test_with_rotation_off_a_gone_image_model_reaches_a_default(api, monkeypatch):
    from src.core.multimodal import MultimodalProcessor
    monkeypatch.setattr(MultimodalProcessor, 'is_vision_capable', staticmethod(lambda model, provider: True))
    api.configure([dict(keys('groq-a')[0], vision_capable=True)], model_rotation_enabled=False)
    api.gone = {'groq-a'}
    assert api.translate_image('Prompt', 'fixture.png') == 'Answer'
    assert api.calls == ['groq-a', 'groq-b'] and rm.is_retired('Groq', 'groq-a')


def test_with_rotation_off_a_gone_multimodal_model_reaches_a_default(api):
    api.configure(keys('groq-a'), model_rotation_enabled=False)
    api.gone = {'groq-a'}
    assert api.translate_multimodal('Prompt', file_contents={'notes.txt': 'text'}) == 'Answer'
    assert api.calls == ['groq-a', 'groq-b'] and rm.is_retired('Groq', 'groq-a')


def test_a_default_auto_tried_is_not_rotated_twice(api):
    api.configure(keys(), model_rotation_enabled=False)                 # Auto: the defaults are expanded
    api.gone, api.down = {'groq-a'}, {'groq-b'}
    with pytest.raises(Exception):
        api.translate_multimodal('Prompt', file_contents={'notes.txt': 'text'})
    assert api.calls == ['groq-a', 'groq-b']                            # groq-b once: no forced rotation

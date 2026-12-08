"""
Tests for the language-pack Python of the EXE (`src/core/pack_runtime.py`, Decision 113) and the parts of
`nlp_manager` that choose and use it. A computer without Python gets python.org's embeddable CPython of the
EXE's minor version plus pip, both pinned by SHA-256. Nothing here touches the network or the user's profile:
urlopen and the runtime's subprocesses are replaced and the profile is a tmp_path.
"""
import hashlib
import io
import os
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest
import truststore

from src.core import nlp_manager as nm
from src.core import pack_catalog, pack_runtime

REPO = Path(__file__).resolve().parents[1]
MINOR = sys.version_info[:2]
TAG = f'{MINOR[0]}{MINOR[1]}'
ORIGINAL_PTH = f'python{TAG}.zip\n.\n\n# Uncomment to run site.main() automatically\n#import site\n'


def embeddable_zip() -> bytes:
    """A stand-in for python.org's embeddable archive: the file names the setup relies on."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('python.exe', b'MZ fake interpreter')
        archive.writestr(f'python{TAG}.zip', b'PK fake stdlib')
        archive.writestr(f'python{TAG}._pth', ORIGINAL_PTH)
    return buffer.getvalue()


def pip_wheel() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('pip/__init__.py', '__version__ = "26.3"\n')
        archive.writestr('pip-26.3.dist-info/METADATA', 'Name: pip\nVersion: 26.3\n')
    return buffer.getvalue()


ZIP = embeddable_zip()
WHEEL = pip_wheel()


def item(name, payload, version='9.9'):
    return pack_runtime.Download(version, f'https://downloads.invalid/{name}',
                                 hashlib.sha256(payload).hexdigest(), len(payload))


class FakeResponse(io.BytesIO):
    """A urlopen() result: readable in chunks and usable as a context manager."""


@pytest.fixture
def rt(monkeypatch, tmp_path):
    """Profile in tmp_path, a fake pinned runtime and pip, recorded downloads and subprocesses."""
    monkeypatch.setattr(pack_runtime, 'profile_dir', lambda: str(tmp_path))
    monkeypatch.setattr(nm, 'profile_dir', lambda: str(tmp_path))
    runtime = item(f'python-{MINOR[0]}.{MINOR[1]}.99-embed-amd64.zip', ZIP, f'{MINOR[0]}.{MINOR[1]}.99')
    pip = item('pip-26.3-py3-none-any.whl', WHEEL, '26.3')
    monkeypatch.setattr(pack_runtime, 'RUNTIMES', {MINOR: runtime})
    monkeypatch.setattr(pack_runtime, 'PIP', pip)
    state = type('State', (), {})()
    state.runtime, state.pip, state.urls, state.calls, state.commands = runtime, pip, [], [], []
    state.payloads = {runtime.url: ZIP, pip.url: WHEEL}
    state.install_code, state.check_output = 0, 'OK\n'

    def fake_urlopen(url, *args, **kwargs):
        state.urls.append(url)
        state.calls.append((url, kwargs))
        payload = state.payloads[url]
        if isinstance(payload, BaseException):
            raise payload
        return FakeResponse(payload)

    def fake_run(command, timeout):
        state.commands.append(list(command))
        if command[1] == '-c':
            return subprocess.CompletedProcess(command, 0, state.check_output, '')
        return subprocess.CompletedProcess(command, state.install_code, '',
                                           'pip broke' if state.install_code else '')

    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    monkeypatch.setattr(pack_runtime, '_run', fake_run)
    state.home = tmp_path / 'nlp_runtime'
    state.folder = state.home / f'python-{runtime.version}'
    return state


def entries(path):
    return sorted(p.name for p in path.iterdir()) if path.exists() else []


class TestThePins:
    @pytest.mark.parametrize('workflow', ['installer.yml', 'tests.yml'])
    def test_the_build_python_has_a_pinned_runtime(self, workflow):
        text = (REPO / '.github' / 'workflows' / workflow).read_text(encoding='utf-8')
        major, minor = re.search(r"python-version:\s*'(\d+)\.(\d+)", text).groups()
        runtime = pack_runtime.RUNTIMES.get((int(major), int(minor)))
        assert runtime is not None, f'{workflow} builds with Python {major}.{minor}, which has no runtime pinned'
        assert runtime.version.startswith(f'{major}.{minor}.')

    @pytest.mark.parametrize('minor', sorted(pack_runtime.RUNTIMES))
    def test_each_runtime_is_python_orgs_embeddable_archive(self, minor):
        runtime = pack_runtime.RUNTIMES[minor]
        assert runtime.url == (f'https://www.python.org/ftp/python/{runtime.version}/'
                               f'python-{runtime.version}-embed-amd64.zip')
        assert re.fullmatch(r'[0-9a-f]{64}', runtime.sha256) and runtime.size > 1_000_000

    def test_pip_is_a_pinned_wheel_from_pypi(self):
        pip = pack_runtime.PIP
        assert pip.url.startswith('https://files.pythonhosted.org/')
        assert pip.url.endswith(f'/pip-{pip.version}-py3-none-any.whl')
        assert re.fullmatch(r'[0-9a-f]{64}', pip.sha256) and pip.size > 100_000

    def test_the_pth_keeps_isolation_and_adds_only_site_packages(self):
        runtime = pack_runtime.Download('3.14.10', '', '', 0)
        assert pack_runtime.pth_text(runtime) == 'python314.zip\n.\nLib\\site-packages\n'


class TestEnsure:
    def test_the_first_call_builds_the_runtime_without_leftovers(self, rt):
        python, error = pack_runtime.ensure()
        assert (python, error) == (str(rt.folder / 'python.exe'), '')
        assert entries(rt.home) == [rt.folder.name]
        assert entries(rt.folder) == ['Lib', 'crosstrans-ready.txt', 'python.exe', f'python{TAG}._pth',
                                      f'python{TAG}.zip']
        assert rt.urls == [rt.runtime.url, rt.pip.url]
        assert pack_runtime.ready_python() == python

    def test_the_pth_has_no_import_site_and_lists_site_packages(self, rt):
        pack_runtime.ensure()
        lines = (rt.folder / f'python{TAG}._pth').read_text(encoding='utf-8').splitlines()
        assert lines == [f'python{TAG}.zip', '.', 'Lib\\site-packages']

    def test_the_pip_wheel_is_unpacked_and_pip_installs_setuptools(self, rt):
        # pip run from its own wheel refuses to install pip on Windows, so the wheel is unpacked instead
        pack_runtime.ensure()
        site_packages = rt.folder / 'Lib' / 'site-packages'
        assert entries(site_packages) == ['pip', 'pip-26.3.dist-info']
        install, check = rt.commands
        assert install[1:5] == ['-m', 'pip', 'install', 'setuptools']
        assert install[install.index('--target') + 1].endswith(os.path.join('Lib', 'site-packages'))
        assert check[1] == '-c' and 'import pip, setuptools, ssl' in check[2]

    def test_a_ready_runtime_is_not_downloaded_again(self, rt):
        first = pack_runtime.ensure()
        rt.urls.clear()
        assert pack_runtime.ensure() == first
        assert rt.urls == []

    def test_progress_says_what_is_downloaded(self, rt):
        messages = []
        pack_runtime.ensure(lambda message, percent: messages.append(message))
        assert messages[0] == pack_runtime.PREPARING
        assert not pack_runtime.ensure(lambda message, percent: messages.append('again'))[1]
        assert 'again' not in messages

    def test_a_checksum_mismatch_leaves_nothing(self, rt):
        rt.payloads[rt.runtime.url] = ZIP[:-1] + b'!'
        python, error = pack_runtime.ensure()
        assert python is None and 'checksum' in error
        assert entries(rt.home) == []
        assert pack_runtime.ready_python() is None

    def test_a_bad_pip_wheel_leaves_nothing(self, rt):
        rt.payloads[rt.pip.url] = b'x' + WHEEL[1:]
        python, error = pack_runtime.ensure()
        assert python is None and 'checksum' in error and entries(rt.home) == []

    def test_an_oversized_download_is_stopped(self, rt):
        rt.payloads[rt.runtime.url] = ZIP + b'0' * 4096
        python, error = pack_runtime.ensure()
        assert python is None and 'larger than expected' in error and entries(rt.home) == []

    def test_downloads_use_fresh_truststore_contexts(self, rt):
        python, error = pack_runtime.ensure()
        assert python and error == ''
        assert len(rt.calls) == 2
        contexts = [kwargs.get('context') for _url, kwargs in rt.calls]
        for ctx in contexts:
            assert isinstance(ctx, truststore.SSLContext)
            assert ctx.verify_mode == ssl.CERT_REQUIRED
            assert ctx.check_hostname is True
            assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2
        assert contexts[0] is not contexts[1]

    @pytest.mark.parametrize('failure', [
        urllib.error.URLError(ssl.SSLCertVerificationError('CERTIFICATE_VERIFY_FAILED')),
        urllib.error.URLError(ssl.SSLCertVerificationError('証明書チェーンは処理されましたが、信頼されていないルート証明書で終了しました。')),
        ssl.SSLError('handshake failure'),
    ])
    def test_a_certificate_failure_leaves_nothing_and_is_explained_as_a_certificate_problem(self, rt, failure):
        rt.payloads[rt.runtime.url] = failure
        python, error = pack_runtime.ensure()
        assert python is None and entries(rt.home) == []
        explanation = pack_catalog.explain_failure(error)
        assert 'certificate' in explanation.lower()
        assert 'internet connection' not in explanation.lower()

    def test_a_network_failure_is_explained_as_a_download_problem(self, rt):
        rt.payloads[rt.runtime.url] = urllib.error.URLError('getaddrinfo failed')
        python, error = pack_runtime.ensure()
        assert python is None and entries(rt.home) == []
        assert 'could not download' in pack_catalog.explain_failure(error)

    def test_other_setup_failures_are_explained_as_such(self, rt):
        rt.payloads[rt.runtime.url] = ZIP[:-1] + b'!'
        error = pack_runtime.ensure()[1]
        assert 'could not set up Python for language packs' in pack_catalog.explain_failure(error)

    def test_a_failed_pip_setup_leaves_nothing(self, rt):
        rt.install_code = 1
        python, error = pack_runtime.ensure()
        assert python is None and 'pip broke' in error and entries(rt.home) == []

    def test_a_runtime_that_does_not_start_is_refused(self, rt):
        rt.check_output = ''
        python, error = pack_runtime.ensure()
        assert python is None and 'does not start' in error and entries(rt.home) == []

    def test_an_unfinished_folder_is_replaced(self, rt):
        rt.folder.mkdir(parents=True)
        (rt.folder / 'python.exe').write_bytes(b'left from an interrupted setup')
        assert pack_runtime.ready_python() is None
        python, _ = pack_runtime.ensure()
        assert python and (rt.folder / 'python.exe').read_bytes() == b'MZ fake interpreter'

    def test_a_runtime_of_an_older_pin_is_not_ready(self, rt):
        pack_runtime.ensure()
        (rt.folder / 'crosstrans-ready.txt').write_text('3.14.1 0000 pip 1.0\n', encoding='utf-8')
        assert pack_runtime.ready_python() is None

    def test_an_unpinned_python_downloads_nothing(self, rt, monkeypatch):
        monkeypatch.setattr(pack_runtime, 'RUNTIMES', {})
        python, error = pack_runtime.ensure()
        assert python is None and f'Python {MINOR[0]}.{MINOR[1]}' in error and rt.urls == []

    def test_is_runtime(self, rt):
        assert pack_runtime.is_runtime(str(rt.folder / 'python.exe'))
        assert not pack_runtime.is_runtime(r'C:\Python314\python.exe')
        assert not pack_runtime.is_runtime(None)


class FakeConfig:
    def __init__(self, working=None):
        self.values = {'nlp_installed': []}
        self.working = working
        self.basic = set()

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value

    def get_nlp_working_python(self):
        return self.working

    def set_nlp_working_python(self, path):
        self.working = path

    def is_nlp_basic_mode(self, language):
        return language in self.basic

    def add_nlp_basic_mode(self, language):
        self.basic.add(language)

    def remove_nlp_basic_mode(self, language):
        self.basic.discard(language)


@pytest.fixture
def frozen(monkeypatch, tmp_path):
    monkeypatch.setattr(nm, 'is_frozen', lambda: True)
    monkeypatch.setattr(nm, 'profile_dir', lambda: str(tmp_path))
    monkeypatch.setattr(pack_runtime, 'profile_dir', lambda: str(tmp_path))
    return tmp_path


class TestChoosingThePython:
    @pytest.fixture
    def world(self, frozen, monkeypatch):
        import config as config_module
        state = type('World', (), {'cached': None, 'system': None, 'runtime': None})()

        class Config:
            def get_nlp_working_python(self):
                return state.cached

        monkeypatch.setattr(config_module, 'Config', Config)
        monkeypatch.setattr(nm, '_system_python', lambda: state.system)
        monkeypatch.setattr(pack_runtime, 'ready_python', lambda runtime=None: state.runtime)
        monkeypatch.setattr(nm.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(
            a[0], 0, 'Python 3.14.10', ''))
        state.recorded = frozen / 'recorded' / 'python.exe'
        state.recorded.parent.mkdir()
        state.recorded.write_bytes(b'MZ')
        return state

    def test_a_python_on_the_computer_comes_before_the_runtime(self, world):
        world.system, world.runtime = r'C:\Python312\python.exe', r'D:\rt\python.exe'
        assert nm.get_python_executable() == r'C:\Python312\python.exe'

    def test_the_runtime_is_used_when_the_computer_has_no_python(self, world):
        world.runtime = r'D:\rt\python.exe'
        assert nm.get_python_executable() == r'D:\rt\python.exe'

    def test_the_recorded_working_python_comes_first(self, world):
        world.cached, world.system, world.runtime = str(world.recorded), r'C:\Python312\python.exe', r'D:\x'
        assert nm.get_python_executable() == str(world.recorded)

    def test_a_recorded_python_that_is_gone_is_skipped(self, world):
        world.cached, world.runtime = r'D:\gone\python.exe', r'D:\rt\python.exe'
        assert nm.get_python_executable() == r'D:\rt\python.exe'

    def test_nothing_found(self, world):
        assert nm.get_python_executable() is None

    def test_the_source_build_uses_its_own_interpreter(self, monkeypatch):
        monkeypatch.setattr(nm, 'is_frozen', lambda: False)
        assert nm.get_python_executable() == sys.executable


class TestPipCommand:
    def test_the_runtime_builds_without_isolation(self, frozen):
        runtime = str(frozen / 'nlp_runtime' / 'python-3.14.10' / 'python.exe')
        command = nm._pip_install_command(runtime, 'kiwipiepy', 'T')
        assert command[:5] == [runtime, '-m', 'pip', 'install', 'kiwipiepy']
        assert command[-3:] == ['--target', 'T', '--no-build-isolation']

    def test_an_installed_python_keeps_pips_build_isolation(self, frozen):
        assert '--no-build-isolation' not in nm._pip_install_command(r'C:\Python314\python.exe', 'jieba', 'T')

    @pytest.mark.parametrize('package,no_deps', [
        ('underthesea==9.1.5', True), ('underthesea', True), ('underthesea_core==1.0.7', False),
        ('scikit-learn', False),
    ])
    def test_only_underthesea_goes_in_without_dependencies(self, package, no_deps):
        assert ('--no-deps' in nm._pip_install_command('python', package, None)) is no_deps

    @pytest.mark.parametrize('package,name', [
        ('underthesea_core==1.0.7', 'underthesea-core'), ('underthesea==9.1.5', 'underthesea'),
        ('unidic-lite', 'unidic-lite'), ('PyYAML', 'pyyaml'), ('ufal.udpipe', 'ufal.udpipe'),
        ('pkg>=1.0; python_version>"3"', 'pkg'),
    ])
    def test_requirement_name(self, package, name):
        assert nm._requirement_name(package) == name


class TestVietnamesePins:
    def test_underthesea_is_pinned_to_the_last_release_for_core_1_0_7(self):
        packages = nm.LANGUAGE_PACKS['Vietnamese'].packages
        assert packages[0] == 'underthesea_core==1.0.7'
        assert packages[-1] == 'underthesea==9.1.5'

    def test_removing_the_pack_finds_the_folders_of_pinned_packages(self, frozen, monkeypatch):
        custom = Path(nm.get_custom_packages_dir())
        for name in ('underthesea_core', 'underthesea_core-1.0.7.dist-info', 'underthesea',
                     'underthesea-9.1.5.dist-info', 'jieba'):
            (custom / name).mkdir()
        monkeypatch.setattr(nm, 'get_python_executable', lambda: None)
        ok, error = nm.NLPManager(FakeConfig()).uninstall('Vietnamese')
        assert (ok, error) == (True, '')
        assert entries(custom) == ['jieba']


class TestRemovingABasicModePack:
    def test_a_pack_in_basic_mode_can_be_removed_and_installed_again(self, frozen, monkeypatch):
        # Vietnamese packs installed before the underthesea pin fell back to basic mode; removing one must
        # make it installable again, which the changelog tells those users to do
        config = FakeConfig()
        config.basic.add('Vietnamese')
        config.values['nlp_installed'] = ['Vietnamese']
        manager = nm.NLPManager(config)
        assert manager.is_installed('Vietnamese')
        monkeypatch.setattr(nm, 'get_python_executable', lambda: None)
        assert manager.uninstall('Vietnamese') == (True, '')
        assert not config.is_nlp_basic_mode('Vietnamese') and config.values['nlp_installed'] == []
        manager._installed_cache.clear()
        assert not manager.is_installed('Vietnamese')


class TestInstallWithTheRuntime:
    @pytest.fixture
    def setup(self, frozen, monkeypatch):
        state = type('Setup', (), {})()
        state.runtime = str(frozen / 'nlp_runtime' / 'python-3.14.10' / 'python.exe')
        state.ensure_result = (state.runtime, '')
        state.pip = []
        monkeypatch.setattr(nm, 'get_python_executable', lambda: None)

        def fake_ensure(progress=None):
            if progress:
                progress(pack_runtime.PREPARING, 2)
            return state.ensure_result

        def fake_run(command, **kwargs):
            state.pip.append(command)
            return subprocess.CompletedProcess(command, 0, '', '')

        monkeypatch.setattr(pack_runtime, 'ensure', fake_ensure)
        monkeypatch.setattr(nm.subprocess, 'run', fake_run)
        monkeypatch.setattr(nm.NLPManager, 'is_installed', lambda self, language: True)
        return state

    def test_a_computer_without_python_installs_with_the_runtime(self, setup):
        config = FakeConfig()
        progress = []
        ok, error = nm.NLPManager(config).install('Korean', lambda m, p: progress.append(m))
        assert (ok, error) == (True, '')
        assert progress[0] == pack_runtime.PREPARING
        assert [c[:5] for c in setup.pip] == [[setup.runtime, '-m', 'pip', 'install', 'kiwipiepy']]
        assert '--no-build-isolation' in setup.pip[0]
        assert config.working == setup.runtime
        assert config.values['nlp_installed'] == ['Korean']

    def test_the_vietnamese_pack_keeps_its_pins_on_the_runtime(self, setup):
        ok, _ = nm.NLPManager(FakeConfig()).install('Vietnamese')
        assert ok
        installed = [c[4] for c in setup.pip]
        assert installed[0] == 'underthesea_core==1.0.7' and installed[-1] == 'underthesea==9.1.5'
        assert '--no-deps' in setup.pip[-1] and '--no-deps' not in setup.pip[0]

    def test_a_runtime_that_cannot_be_prepared_is_reported(self, setup):
        setup.ensure_result = (None, 'Could not prepare Python for language packs: getaddrinfo failed')
        ok, error = nm.NLPManager(FakeConfig()).install('Chinese (Simplified)')
        assert not ok and setup.pip == []
        assert 'could not download' in pack_catalog.explain_failure(error)

    def test_an_installed_python_is_not_recorded_as_the_working_one(self, setup, monkeypatch):
        monkeypatch.setattr(nm, 'get_python_executable', lambda: r'C:\Python314\python.exe')
        config = FakeConfig()
        assert nm.NLPManager(config).install('Thai')[0]
        assert config.working is None and '--no-build-isolation' not in setup.pip[0]


class TestRetryEndsWithTheRuntime:
    def test_the_runtime_is_tried_after_the_installed_pythons(self, frozen, monkeypatch):
        runtime = str(frozen / 'nlp_runtime' / 'python-3.14.10' / 'python.exe')
        tried = []
        monkeypatch.setattr(nm, 'get_all_python_executables', lambda: [r'C:\Python312\python.exe'])
        monkeypatch.setattr(pack_runtime, 'ensure', lambda progress=None: (runtime, ''))

        def fake_run(command, **kwargs):
            if command[1:3] == ['-m', 'pip']:
                tried.append(command[0])
            return subprocess.CompletedProcess(command, 0, 'Python 3.x', '')

        monkeypatch.setattr(nm.subprocess, 'run', fake_run)
        monkeypatch.setattr(nm.NLPManager, 'is_installed', lambda self, language: tried[-1:] == [runtime])
        config = FakeConfig()
        manager = nm.NLPManager(config)
        assert manager._retry_install_with_other_pythons('Chinese (Simplified)', nm.LANGUAGE_PACKS[
            'Chinese (Simplified)'], r'C:\Python313\python.exe')
        assert tried == [r'C:\Python312\python.exe', runtime]
        assert config.working == runtime

    def test_a_runtime_that_failed_first_is_not_tried_again(self, frozen, monkeypatch):
        runtime = str(frozen / 'nlp_runtime' / 'python-3.14.10' / 'python.exe')
        monkeypatch.setattr(nm, 'get_all_python_executables', lambda: [])
        monkeypatch.setattr(pack_runtime, 'ensure', lambda progress=None: pytest.fail('ensure called'))
        manager = nm.NLPManager(FakeConfig())
        assert not manager._retry_install_with_other_pythons('Thai', nm.LANGUAGE_PACKS['Thai'], runtime)


class TestScriptsFindThePacks:
    def test_scripts_put_the_pack_folder_on_sys_path(self, frozen):
        custom = nm.get_custom_packages_dir()
        prelude = f'import sys\nsys.path.insert(0, {custom!r})\n'
        manager = nm.NLPManager()
        for language in ('Japanese', 'Korean', 'English'):
            assert manager._build_subprocess_tokenize_script(language).startswith(prelude)

    def test_the_import_check_and_vietnamese_scripts_do_too(self, frozen, monkeypatch):
        custom = nm.get_custom_packages_dir()
        scripts = []

        def fake_run(command, **kwargs):
            scripts.append(command[2])
            return subprocess.CompletedProcess(command, 0, 'OK\n["x"]', '')

        monkeypatch.setattr(nm, 'get_python_executable', lambda: 'python')
        monkeypatch.setattr(nm.subprocess, 'run', fake_run)
        manager = nm.NLPManager()
        manager._check_import_subprocess('fugashi')
        manager._safe_tokenize_vietnamese('xin chào')
        assert len(scripts) == 2
        assert all(f'sys.path.insert(0, {custom!r})' in script for script in scripts)

    def test_vietnamese_has_a_subprocess_script(self, frozen):
        # A pack the EXE cannot import runs through this script; Vietnamese had none and fell back to spaces
        script = nm.NLPManager()._build_subprocess_tokenize_script('Vietnamese')
        assert script and 'from underthesea import word_tokenize' in script

    def test_the_source_build_adds_nothing(self, monkeypatch):
        monkeypatch.setattr(nm, 'is_frozen', lambda: False)
        assert nm._sys_path_prelude() == ''
        assert nm.NLPManager()._build_subprocess_tokenize_script('Thai').startswith('import sys, json')

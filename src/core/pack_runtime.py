"""
The Python that installs and runs language packs in the EXE when the computer has none (Decision 113).

The EXE carries its own CPython but no pip, and PyInstaller bundles only the modules the app imports, so a
separate interpreter installs the packs into `nlp_packages` (`nlp_manager`). Until 2.0.1 that had to be a
Python the user installed. A Python already on the computer still comes first; one without gets python.org's
embeddable CPython of the EXE's own minor version, so the packs' compiled modules load in the EXE too. It and
pip are pinned by SHA-256, downloaded once and unpacked into `%APPDATA%\\CrossTrans2\\nlp_runtime`.

The runtime keeps python.org's `._pth` isolation: its `sys.path` is the standard library zip, its own folder
and `Lib\\site-packages` (pip and setuptools), never the environment, the registry or the user's site
packages. It ignores PYTHONPATH, so a script run on it puts `nlp_packages` on `sys.path` itself, and packs are
installed with `--no-build-isolation`, because pip's isolated build environment relies on PYTHONPATH.
setuptools is there for the pack that builds from a source archive (kiwipiepy_model, data only). pip is the
pinned wheel unpacked into `Lib\\site-packages`; setuptools comes from PyPI, like the packs.
"""
import hashlib
import logging
import os
import shutil
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
import zipfile
from typing import Callable, NamedTuple, Optional, Tuple

from src.core.ssl_pinning import get_ssl_context_for_url
from src.product import profile_dir
from src.utils.log_events import log_event


class Download(NamedTuple):
    version: str
    url: str
    sha256: str
    size: int


# python.org's embeddable CPython for each minor version the EXE is built with (`python-version` in
# installer.yml; tests/test_pack_runtime.py keeps the two in step). The same minor takes the same `cp3xx`
# wheels, so what this Python installs, the EXE imports.
RUNTIMES = {
    (3, 14): Download('3.14.10',
                      'https://www.python.org/ftp/python/3.14.10/python-3.14.10-embed-amd64.zip',
                      '90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159', 12619664),
}
PIP = Download('26.3',
               'https://files.pythonhosted.org/packages/07/25/ee8c38ae72d66b844ce8eb9711ba905dba21ca1a8a0c960057c41cd23337/'
               'pip-26.3-py3-none-any.whl',
               'f3b60b20ffaadd4415ed7957212a38ac63fa4c5fa375bd0f4a797777940fad13', 1950951)

DOWNLOAD_TIMEOUT = 120      # seconds per request
SETUP_TIMEOUT = 300         # seconds for installing pip and setuptools into the runtime
READY_FILE = 'crosstrans-ready.txt'
PREPARING = "Downloading Python for language packs (once, about 15 MB)..."

Progress = Optional[Callable[[str, int], None]]


def pinned(version_info=None) -> Optional[Download]:
    """The runtime pinned for this interpreter's minor version, or None."""
    major, minor = (version_info or sys.version_info)[:2]
    return RUNTIMES.get((major, minor))


def home() -> str:
    return os.path.join(profile_dir(), 'nlp_runtime')


def _folder(runtime: Download) -> str:
    return os.path.join(home(), f'python-{runtime.version}')


def _marker(runtime: Download) -> str:
    return f'{runtime.version} {runtime.sha256} pip {PIP.version}\n'


def _pth_name(runtime: Download) -> Tuple[str, str]:
    """(`python3XX._pth`, `python3XX.zip`) of an embeddable `runtime`."""
    major, minor = runtime.version.split('.')[:2]
    return f'python{major}{minor}._pth', f'python{major}{minor}.zip'


def pth_text(runtime: Download) -> str:
    """The `._pth` the runtime runs with: python.org's isolation, plus `Lib\\site-packages`, without `site`."""
    return f'{_pth_name(runtime)[1]}\n.\nLib\\site-packages\n'


def ready_python(runtime: Optional[Download] = None) -> Optional[str]:
    """`python.exe` of a finished runtime, without downloading anything; None when there is none."""
    runtime = runtime or pinned()
    if runtime is None:
        return None
    folder = _folder(runtime)
    python = os.path.join(folder, 'python.exe')
    try:
        with open(os.path.join(folder, READY_FILE), encoding='utf-8') as file:
            if file.read() == _marker(runtime) and os.path.isfile(python):
                return python
    except OSError:
        pass
    return None


def is_runtime(path: Optional[str]) -> bool:
    """Whether `path` is an interpreter of this module's runtime (whichever version)."""
    if not path:
        return False
    root = os.path.normcase(os.path.abspath(home())) + os.sep
    return os.path.normcase(os.path.abspath(path)).startswith(root)


def _download(item: Download, path: str) -> None:
    """Fetch `item` to `path` over verified OS-store TLS, checking size and SHA-256."""
    digest = hashlib.sha256()
    received = 0
    try:
        ssl_context = get_ssl_context_for_url(item.url)
        with urllib.request.urlopen(item.url, timeout=DOWNLOAD_TIMEOUT, context=ssl_context) as response, \
                open(path, 'wb') as out:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                received += len(chunk)
                if received > item.size:
                    raise RuntimeError(f'{os.path.basename(item.url)} is larger than expected; stopped.')
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != item.sha256:
            raise RuntimeError(f'{os.path.basename(item.url)} did not match its checksum, so it was discarded.')
    except (ssl.SSLError, urllib.error.URLError) as error:
        if os.path.exists(path):
            os.remove(path)
        reason = error.reason if isinstance(error, urllib.error.URLError) else error
        if isinstance(reason, ssl.SSLError):
            raise RuntimeError(f"Could not verify the certificate of the download server ({reason})") from error
        raise
    except BaseException:
        if os.path.exists(path):
            os.remove(path)
        raise


def _run(command, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def _build(runtime: Download, staging: str, progress: Progress) -> str:
    """Download and set up `runtime` inside `staging`; return the finished folder (still in `staging`)."""
    archive = os.path.join(staging, os.path.basename(runtime.url))
    _download(runtime, archive)
    folder = os.path.join(staging, 'python')
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(folder)
    os.remove(archive)
    python = os.path.join(folder, 'python.exe')
    if not os.path.isfile(python):
        raise RuntimeError('The downloaded Python has no python.exe.')
    with open(os.path.join(folder, _pth_name(runtime)[0]), 'w', encoding='utf-8', newline='\r\n') as file:
        file.write(pth_text(runtime))

    if progress:
        progress("Setting up pip for language packs...", 6)
    wheel = os.path.join(staging, os.path.basename(PIP.url))
    _download(PIP, wheel)
    site_packages = os.path.join(folder, 'Lib', 'site-packages')
    # A wheel is a zip of the installed files. pip run from its wheel refuses to install pip on Windows
    # ("To modify pip, please run ... -m pip"), so the verified wheel is unpacked instead.
    with zipfile.ZipFile(wheel) as bundle:
        bundle.extractall(site_packages)
    os.remove(wheel)
    result = _run([python, '-m', 'pip', 'install', 'setuptools', '--target', site_packages,
                   '--quiet', '--disable-pip-version-check', '--no-warn-script-location'], SETUP_TIMEOUT)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or 'pip could not be set up for language packs.')
    check = _run([python, '-c', 'import pip, setuptools, ssl; print("OK")'], 60)
    if check.returncode != 0 or 'OK' not in check.stdout:
        raise RuntimeError('The Python for language packs does not start: ' + (check.stderr.strip() or 'no output'))
    with open(os.path.join(folder, READY_FILE), 'w', encoding='utf-8') as file:
        file.write(_marker(runtime))
    return folder


def ensure(progress: Progress = None) -> Tuple[Optional[str], str]:
    """`(python.exe, '')` of the runtime, downloading and setting it up the first time, or `(None, error)`.

    The work happens in a scratch folder next to the runtime and is moved into place only once pip and
    setuptools import, so an interrupted or failed setup leaves nothing that `ready_python` accepts.
    """
    runtime = pinned()
    if runtime is None:
        major, minor = sys.version_info[:2]
        return None, f"No Python for language packs is available for Python {major}.{minor}."
    python = ready_python(runtime)
    if python:
        return python, ''
    if progress:
        progress(PREPARING, 2)
    staging = os.path.join(home(), f'.setup-{uuid.uuid4().hex[:8]}')
    try:
        os.makedirs(staging)
        built = _build(runtime, staging, progress)
        final = _folder(runtime)
        if os.path.isdir(final):
            shutil.rmtree(final)                # an older, unfinished copy: ready_python() refused it
        os.replace(built, final)
        log_event('NLP', 'runtime.ready', version=runtime.version, pip=PIP.version)
        return os.path.join(final, 'python.exe'), ''
    except Exception as error:
        log_event('NLP', 'runtime.failed', level=logging.WARNING, version=runtime.version,
                  error=type(error).__name__)
        logging.warning('[NLP] Could not prepare the language-pack Python: %s', error)
        return None, f"Could not prepare Python for language packs: {error}"
    finally:
        shutil.rmtree(staging, ignore_errors=True)

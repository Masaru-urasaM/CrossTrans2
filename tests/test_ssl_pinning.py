"""Tests for src/core/ssl_pinning.py (Decision 117): OS-backed truststore SSL contexts and repo-wide urlopen hygiene."""
import ast
import inspect
from pathlib import Path
import ssl
import urllib.request

import truststore

from src.core import ssl_pinning

REPO = Path(__file__).resolve().parents[1]


class TestSslContextFactory:
    def test_create_pinned_ssl_context_uses_truststore(self):
        ctx = ssl_pinning.create_pinned_ssl_context("lindat.mff.cuni.cz")
        assert isinstance(ctx, truststore.SSLContext)
        assert isinstance(ctx, ssl.SSLContext)

    def test_create_pinned_ssl_context_enforces_verification_hostname_and_tls12(self):
        ctx = ssl_pinning.create_pinned_ssl_context()
        assert ctx.verify_mode == ssl.CERT_REQUIRED
        assert ctx.check_hostname is True
        assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2
        assert ctx.maximum_version == ssl.TLSVersion.TLSv1_3

    def test_every_call_returns_a_fresh_context(self):
        first = ssl_pinning.create_pinned_ssl_context("lindat.mff.cuni.cz")
        second = ssl_pinning.create_pinned_ssl_context("lindat.mff.cuni.cz")
        assert first is not second

    def test_get_ssl_context_for_url_works_for_valid_and_malformed_urls(self):
        for url in (
            "https://lindat.mff.cuni.cz/repository/xmlui/bitstream/handle/11234/1-3131/english-ewt-ud-2.5-191206.udpipe",
            "https://api.openai.com/v1/chat/completions",
            "",
            None,
        ):
            ctx = ssl_pinning.get_ssl_context_for_url(url)
            assert isinstance(ctx, truststore.SSLContext)
            assert ctx.verify_mode == ssl.CERT_REQUIRED
            assert ctx.check_hostname is True

    def test_context_plugs_into_urllib_https_handler(self):
        ctx = ssl_pinning.get_ssl_context_for_url("https://lindat.mff.cuni.cz/")
        handler = urllib.request.HTTPSHandler(context=ctx)
        assert handler._context is ctx

    def test_no_unsafe_ssl_patterns_in_ssl_pinning(self):
        source = inspect.getsource(ssl_pinning)
        assert "CERT_NONE" not in source
        assert "check_hostname = False" not in source
        assert "_create_unverified_context" not in source
        assert "create_default_context" not in source


def test_every_app_urlopen_passes_an_explicit_ssl_context():
    """Guard against bare urllib.request.urlopen() calls that fall back to urllib's stale global opener.

    `src/core/model_registry_client.py` is vendored verbatim from the model-registry repository and is
    always called by `src/core/registry_source.py` with `_verified_transport`, which passes `context=`.
    """
    vendored = {"src/core/model_registry_client.py"}
    bare_calls = []
    for path in sorted((REPO / "src").rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        if rel in vendored:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            is_urlopen = (
                (isinstance(func, ast.Attribute) and func.attr == "urlopen")
                or (isinstance(func, ast.Name) and func.id == "urlopen")
            )
            if not is_urlopen:
                continue
            has_context = any(kw.arg == "context" for kw in node.keywords)
            if not has_context:
                bare_calls.append(f"{rel}:{node.lineno}")
    assert bare_calls == [], f"urlopen() without explicit context=: {bare_calls}"

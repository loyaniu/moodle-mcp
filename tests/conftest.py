import pytest

from moodle_mcp import files, moodle


@pytest.fixture(autouse=True)
def clear_caches(monkeypatch):
    """Start every test with empty caches. The file byte cache is off by default, so tests that
    read the same file twice still see each fetch; test_cache.py turns it back on."""
    monkeypatch.setenv(files.FILE_CACHE_MB_ENV, "0")
    moodle.clear_cache()
    files.clear_cache()
    yield
    moodle.clear_cache()
    files.clear_cache()

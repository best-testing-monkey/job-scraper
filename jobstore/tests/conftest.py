import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import backends  # noqa: E402
import jobstore  # noqa: E402


@pytest.fixture(params=["sqlite", "postgres", "libsql"])
def url(request, tmp_path, monkeypatch):
    found = backends.urls(tmp_path)
    if request.param not in found:
        pytest.skip(f"TEST_{request.param.upper()}_URL not set")
    url = found[request.param]
    monkeypatch.setenv(jobstore.ENV_URL, url)
    backends.wipe(url)
    yield url
    backends.wipe(url)

import pytest

from tests.fakes import standard_site


@pytest.fixture
def site():
    return standard_site()


@pytest.fixture
def fake_humble(site, monkeypatch):
    """Route every HumbleClient (and DownloadLibrary) to the synthetic site."""
    from humble_bundler.client import HumbleClient
    from tests import fakes

    original = HumbleClient.__init__

    def init(self, *args, **kwargs):
        kwargs["retry_backoff"] = 0
        original(self, *args, **kwargs)
        fakes.attach(self, site)

    monkeypatch.setattr(HumbleClient, "__init__", init)
    return site

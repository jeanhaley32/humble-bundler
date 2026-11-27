import pytest

from tests.fakes import standard_site


@pytest.fixture
def site():
    return standard_site()

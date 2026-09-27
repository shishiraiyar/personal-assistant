import pytest

from assistant import db
from tests.fakes import FakeClock, FakeEmbedder


@pytest.fixture
def conn():
    connection = db.connect(":memory:")
    yield connection
    connection.close()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def embedder():
    return FakeEmbedder()

import pytest
from sqlalchemy.orm import sessionmaker

from salesagent.core.db import make_engine
from salesagent.core.models import Base


@pytest.fixture
def session():
    engine = make_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.close()
    engine.dispose()

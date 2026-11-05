import pytest

from careerpilot.config import Settings, ensure_directories
from careerpilot.database import connect, init_db


@pytest.fixture
def settings(tmp_path) -> Settings:
    """Isolated settings in a temp folder - tests never touch your real data."""
    s = Settings(project_root=tmp_path, private_dir=tmp_path / "private", data_dir=tmp_path / "data")
    ensure_directories(s)
    return s


@pytest.fixture
def conn(settings):
    init_db(settings.db_path)
    c = connect(settings.db_path)
    yield c
    c.close()

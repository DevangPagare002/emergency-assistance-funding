from pathlib import Path
from tempfile import NamedTemporaryFile

import pytest

from assistance_funding.seed import reset_database


@pytest.fixture
def database_path():
    with NamedTemporaryFile(suffix=".sqlite3", delete=False) as file:
        path = Path(file.name)
    try:
        reset_database(path)
        yield path
    finally:
        path.unlink()

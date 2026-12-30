import pytest

from app.models import Branch


def test_requires_full_commit():
    with pytest.raises(ValueError):
        Branch(name="main", sha="HEAD")

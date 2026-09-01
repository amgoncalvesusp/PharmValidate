import pharmvalidate


def test_package_exposes_semantic_version() -> None:
    parts = pharmvalidate.__version__.split(".")
    assert len(parts) == 3
    assert all(part.isdigit() for part in parts)

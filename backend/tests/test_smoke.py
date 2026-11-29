import voicelab


def test_package_importable() -> None:
    assert voicelab.__doc__ is not None

import pytest
from messages import safe_name


@pytest.mark.parametrize(
    "name, expected",
    [
        ("Оля", "Оля"),
        ("Пиши @spammer", "Пиши @⁠spammer"),
        ("site.com", "site.⁠com"),
        ("<b>Bold</b> & Co", "&lt;b&gt;Bold&lt;/b&gt; &amp; Co"),
        ("看莪", "看莪"),
    ],
)
def test_safe_name(name, expected):
    assert safe_name(name) == expected

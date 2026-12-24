import pytest
from filters import chinese_count


@pytest.mark.parametrize(
    "text, expected",
    [
        ("拍收款码80元/单 @xxx888", 6),
        ("看莪", 2),
        ("签到！！！", 2),
        ("эти предложения真的 помогут", 2),
        ("Ого, ну终于-то", 2),
        ("Привіт, як справи?", 0),
        ("Hello world 123", 0),
        ("Слава Україні 🇺🇦", 0),
        ("", 0),
    ],
)
def test_chinese_count(text, expected):
    assert chinese_count(text) == expected

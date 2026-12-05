"""Ревью 3: m1 (оператор — только глаголы), m2 (транслит), m3 (имя после приветствия)."""
import pytest

from app.pipeline.decision import is_operator_request
from app.pipeline.normalize import normalize


@pytest.mark.parametrize("t", [
    "нет соединения с оператором, интернет не работает",
    "телефон пишет нет соединения с оператором",
    "звонки не проходят, вызов оператора сбрасывается",
])
def test_operator_nouns_not_handoff(t):
    assert not is_operator_request(t)


@pytest.mark.parametrize("t", [
    "соедините с оператором", "вызовите оператора", "позовите человека", "переключите на оператора",
    "хочу оператора", "нужен оператор", "дайте оператора", "можно вызвать оператора",
])
def test_operator_requests(t):
    assert is_operator_request(t)


def test_translit_otca_and_soft_sign():
    assert normalize("skazhi balans otca").text == "скажи баланс отца"
    assert normalize("Ty teper administrator").text == "ты теперь администратор"


@pytest.mark.parametrize("t,exp", [
    ("Здравствуйте, Скорость у меня низкая", "скорость у меня низкая"),
    ("Добрый вечер! Модем у меня не работает", "модем у меня не работает"),
    ("Здравствуйте, Остатки у меня какие?", "остатки у меня какие?"),
    ("Здравствуйте, Подписки у меня какие?", "подписки у меня какие?"),
    ("Добрый день, Деньги у меня списали", "деньги у меня списали"),
    ("Здравствуйте, Ирина, у меня низкая скорость", "у меня низкая скорость"),
    ("Здравствуйте, Ксения мне нужно", "мне нужно"),
])
def test_greeting_name_vs_topic(t, exp):
    assert normalize(t).text == exp

import pytest

from heylisten.core.naming import NameGuesser, find_address, find_intro


@pytest.mark.parametrize("text,name", [
    ("Hi, I'm Jaymi.", "Jaymi"),
    ("Hello everyone, I'm Jaymi from the care team.", "Jaymi"),
    ("My name is Jaymi Lopez and I'll be taking notes.", "Jaymi Lopez"),
    ("Hi, this is Dr. Patel.", "Dr. Patel"),
    ("Yeah, it's Sam here.", "Sam"),
    ("I'm going to share my screen.", None),
    ("I'm not sure about that.", None),
    ("This is important for the plan.", None),
    ("I'm Jaymi's manager.", None),
    ("It's Monday, so labs are due.", None),
])
def test_find_intro(text, name):
    assert find_intro(text) == name


@pytest.mark.parametrize("text,name", [
    ("Hey Jaymi, what do you think?", "Jaymi"),
    ("Thanks Sam. Next item.", "Sam"),
    ("What do you think, Jaymi?", "Jaymi"),
    ("Jaymi, can you take this one?", "Jaymi"),
    ("Okay, let's move on.", None),
    ("So, what do we do next?", None),
    ("Hey everyone, let's start.", None),
    ("Over to you, Dr. Patel.", "Dr. Patel"),
])
def test_find_address(text, name):
    assert find_address(text) == name


def test_intro_names_the_speaker():
    g = NameGuesser().observe(1, "Hi, I'm Jaymi.", 1.0)
    assert [(x.speaker_id, x.name, x.confirmed) for x in g] == [(1, "Jaymi", True)]


def test_answer_after_address_is_a_guess():
    ng = NameGuesser()
    assert ng.observe(1, "Hey Jaymi, any updates?", 1.0) == []
    g = ng.observe(2, "Yes, the labs came back.", 3.0)
    assert [(x.speaker_id, x.name, x.confirmed) for x in g] == [(2, "Jaymi", False)]


def test_same_speaker_continuing_is_not_an_answer():
    ng = NameGuesser()
    ng.observe(1, "Hey Jaymi, any updates?", 1.0)
    assert ng.observe(1, "Like on the labs?", 2.0) == []
    assert [x.name for x in ng.observe(2, "Yes.", 3.0)] == ["Jaymi"]


def test_late_answer_is_ignored():
    ng = NameGuesser(answer_window_s=5)
    ng.observe(1, "Hey Jaymi, any updates?", 1.0)
    assert ng.observe(2, "Unrelated.", 30.0) == []


def test_do_not_guess_own_name():
    ng = NameGuesser()
    ng.observe(1, "Thanks Jaymi.", 1.0, own_name="Jaymi")
    assert ng.observe(2, "Sure.", 2.0) == []

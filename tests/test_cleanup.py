"""Cases taken from a real call (2026-12-04 daily huddle)."""

from heylisten.core.cleanup import (
    fix_name_spelling, is_echo, is_name_salad, name_tokens, plausible_name, remove_name_runs, strip_repeat, words,
)

PEOPLE = ["Alex Kim", "Josh Rivera", "Matt Novak", "Mike Doyle", "Nolan Price", "Justin Hale",
          "Molly Hart", "Jordyn Tate"]


def test_mic_piece_of_a_longer_call_line_is_echo():
    call = words("So very exciting. I love it when they my parents don't love the cities they only come down "
                 "for Vikings games in the state fair.")
    mic = words("They only come down for Vikings games in the same pair.")
    assert is_echo(mic, [call])


def test_mic_line_spanning_two_call_lines_is_echo():
    a = words("Yeah, I started collecting stuff yesterday and I thought they meant the Watchmen section")
    b = words("and then I reread the email and they meant more than that which is fine")
    mic = words("I thought they were meaning the Watchmen section and then I rewrite the email and they meant")
    assert is_echo(mic, [a, b])


def test_my_own_words_are_not_echo():
    call = words("Do we need to put bumpers on that for approval?")
    assert not is_echo(words("No, that's just the internal cut, we can send it as is."), [call])
    assert not is_echo(words("Yeah."), [words("Okay, so Alex I think we can send it today.")])


def test_repeat_after_split_is_removed():
    assert strip_repeat("We can send that.", "We can send that do we need to put bumpers on that") == \
        "Do we need to put bumpers on that"
    assert strip_repeat("So I was", "So I was really like excited that they're coming") == \
        "Really like excited that they're coming"
    assert strip_repeat("I know I love it and my dad.", "Something else entirely") == "Something else entirely"


def test_name_salad_dropped():
    toks = name_tokens(PEOPLE)
    assert is_name_salad("Josh Matt Novak Mike Doyle Nolan Price", toks)
    assert is_name_salad("Justin Hale", toks)
    assert not is_name_salad("Josh, do you want to send it with the bumpers?", toks)


def test_name_runs_cut_from_real_speech():
    text = "There's never a time I don't look forward to a Friday. Josh Rivera Matt Novak Mike Doyle. It's like I hate it."
    assert remove_name_runs(text, PEOPLE) == "There's never a time I don't look forward to a Friday. It's like I hate it."


def test_name_spelling():
    firsts = [p.split()[0] for p in PEOPLE]
    assert fix_name_spelling("Jordan in the chat said it's ready", firsts) == "Jordyn in the chat said it's ready"
    assert fix_name_spelling("Priyanka sent it", firsts) == "Priyanka sent it"


def test_plausible_names():
    assert not plausible_name("Cool", PEOPLE)
    assert not plausible_name("Robert", PEOPLE)        # not in this meeting
    assert plausible_name("Josh Rivera", PEOPLE)
    assert not plausible_name("Cool", [])              # everyday word
    assert plausible_name("Priya", [])

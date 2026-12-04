import time

from heylisten.config import SuggestConfig
from heylisten.core.redact import Redactor
from heylisten.core.suggest import Suggester, is_question_for_me


def test_redacts_ids_dates_contacts():
    r = Redactor().redact("Her MRN is 4471829, DOB 03/14/1952, call 555-201-3344 or mail jo@example.com")
    assert "4471829" not in r.text and "1952" not in r.text and "555" not in r.text and "example" not in r.text
    assert "[ID]" in r.text and "[DATE]" in r.text and "[PHONE]" in r.text and "[EMAIL]" in r.text


def test_known_names_become_people_and_restore():
    red = Redactor()
    r = red.redact("Jaymi asked if Sam's labs are back.", names=["Jaymi", "Sam"])
    assert "Jaymi" not in r.text and "Sam" not in r.text
    assert "Person A's labs" in r.text or "Person B's labs" in r.text
    reply = r.restore("Thanks Person A, I will check with Person B.")
    assert "Jaymi" in reply and "Sam" in reply


def test_unknown_names_and_titles():
    r = Redactor().redact("We spoke with Dr. Patel and then Mrs. Okonkwo called Bartholomew.")
    assert "Patel" not in r.text and "Okonkwo" not in r.text and "Bartholomew" not in r.text


def test_common_words_and_terms_are_kept():
    r = Redactor(keep_terms=["metformin"]).redact("Pharmacy said Metformin is fine on Monday.")
    assert "Pharmacy" in r.text and "Metformin" in r.text and "Monday" in r.text


def test_me_is_me():
    r = Redactor().redact("Alex, any objection?", names=["Alex"], me="Alex")
    assert r.text.startswith("Me,")


def test_full_and_first_name_are_one_person_and_me_by_first_name():
    red = Redactor()
    r = red.redact("Jaymi Lopez said Jaymi will ask Alex Kim.", names=["Jaymi Lopez", "Jaymi", "Alex Kim"], me="Alex")
    assert r.text == "Person A said Person A will ask Me."
    assert r.restore("Thanks Person A") == "Thanks Jaymi"


def test_question_detection():
    assert is_question_for_me("Alex, any objection?", False, "Alex", "addressed")
    assert is_question_for_me("What do you think, Alex?", False, "Alex Kim", "addressed")
    assert not is_question_for_me("Any objection?", False, "Alex", "addressed")
    assert is_question_for_me("Any objection?", False, "Alex", "any_question")
    assert not is_question_for_me("Alex, any objection?", True, "Alex", "addressed")   # I asked it
    assert not is_question_for_me("Alex, let's go.", False, "Alex", "addressed")       # not a question
    assert not is_question_for_me("Alex, any objection?", False, "Alex", "off")


class FakeClaude:
    def __init__(self):
        self.prompts = []

    def available(self):
        return True, "fake"

    def complete(self, system, user, max_tokens=0, **kw):
        self.prompts.append(user)
        return "Sure, Person A, let's repeat it."


def wait_for(events, status, timeout=3):
    end = time.time() + timeout
    while time.time() < end:
        if any(e.status == status for e in events):
            return
        time.sleep(0.02)
    raise AssertionError(f"no {status} event: {events}")


def test_auto_suggestion_redacts_and_restores():
    claude, events = FakeClaude(), []
    s = Suggester(SuggestConfig(my_name="Alex"), claude, events.append)
    s.names = {"Jaymi"}
    s.on_final("Jaymi", "Her MRN is 4471829 and the eGFR dropped.", False)
    s.on_final("Jaymi", "Alex, can we repeat the labs?", False)
    wait_for(events, "ready")
    prompt = claude.prompts[-1]
    assert "Jaymi" not in prompt and "4471829" not in prompt and "Alex" not in prompt
    assert "Person A: Me, can we repeat the labs?" in prompt
    ready = [e for e in events if e.status == "ready"][-1]
    assert ready.text == "Sure, Jaymi, let's repeat it."


def test_auto_suggestion_rate_limited():
    claude, events = FakeClaude(), []
    s = Suggester(SuggestConfig(my_name="Alex", min_gap_s=60), claude, events.append)
    s.on_final("Sam", "Alex, ready?", False)
    wait_for(events, "ready")
    s.on_final("Sam", "Alex, still there?", False)
    time.sleep(0.2)
    assert len(claude.prompts) == 1


def test_off_when_not_signed_in():
    class Off:
        def available(self):
            return False, "Not signed in"
    events = []
    Suggester(SuggestConfig(), Off(), events.append).request()
    assert events[-1].status == "off" and "Not signed in" in events[-1].error

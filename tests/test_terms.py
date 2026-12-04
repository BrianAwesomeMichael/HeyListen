import pytest

from heylisten.config import TermsConfig
from heylisten.core.terms import Glossary, TermsService, norm_key, rare_candidates


@pytest.fixture
def glossary(tmp_path):
    return Glossary(tmp_path / "glossary.json")


def keys(g, text):
    return [k for _, _, k in g.find(text)]


def test_seed_glossary_loads(glossary):
    assert glossary.get("egfr").definition.startswith("Estimated glomerular")
    assert len(glossary.entries) > 150


@pytest.mark.parametrize("text,key", [
    ("Her EGFR dropped again", "egfr"),
    ("her eGFR is 40", "egfr"),
    ("we should titrate slowly", "titrate"),
    ("we are titrating slowly", "titrate"),
    ("she titrated it", "titrate"),
    ("a repeat A1C before the visit", "hba1c"),
    ("repeat hemoglobin A1c next week", "hba1c"),
    ("start a beta blocker", "betablocker"),
    ("two beta-blockers", "betablocker"),
    ("hold the ACE inhibitor", "aceinhibitor"),
    ("taken PRN for pain", "prn"),
])
def test_glossary_matches(glossary, text, key):
    assert key in keys(glossary, text)


@pytest.mark.parametrize("text", [
    "pe class is at noon",      # "PE" only in capitals
    "er, I am not sure",        # "ER" only in capitals
    "Ed will join later",       # a name, not ED
])
def test_all_caps_acronyms_need_capitals(glossary, text):
    assert keys(glossary, text) == []


def test_longest_match_wins(glossary):
    assert keys(glossary, "start an SGLT2 inhibitor") == ["sglt2inhibitor"]


def test_rare_words_and_acronyms():
    cfg = TermsConfig()
    found = rare_candidates("The nephrologist mentioned FSGS and a renal biopsy for Jaymi today",
                            [], cfg, ignore={"jaymi"})
    assert "FSGS" in found
    assert "nephrologist" in found
    assert "today" not in found and "Jaymi" not in found and "The" not in found


def test_common_acronyms_ignored():
    assert rare_candidates("Send the PDF ASAP, OK?", [], TermsConfig(), set()) == []


class NoLookup:
    def providers(self):
        return []


def test_service_scan_and_known(tmp_path):
    events = []
    g = Glossary(tmp_path / "glossary.json")
    svc = TermsService(TermsConfig(), g, NoLookup(), events.append)
    spans = svc.scan("Her EGFR dropped, so titrate the insulin.")
    assert ("EGFR", "egfr") in spans and ("titrate", "titrate") in spans
    assert {e.key for e in events} >= {"egfr", "titrate", "insulin"}

    svc.set_known("insulin", True)
    assert events[-1].known
    g2 = Glossary(tmp_path / "glossary.json")       # persisted
    assert g2.get("insulin").known
    assert g2.get("egfr").seen == 1


def test_manual_lookup_adds_term(tmp_path):
    events = []
    svc = TermsService(TermsConfig(), Glossary(tmp_path / "g.json"), NoLookup(), events.append)
    svc.look_up("empagliflozin")
    assert events[-1].term == "empagliflozin"
    assert norm_key("empagliflozin") in svc.session_keys

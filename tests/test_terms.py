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

    def llm_providers(self):
        return []


class FakeLLM:
    """Gives meanings in order, skipping the ones marked wrong."""

    def __init__(self, meanings):
        self.meanings = meanings
        self.calls = []

    def providers(self):
        return ["claude"]

    def llm_providers(self):
        return ["claude"]

    def define(self, term, context="", rejected=None):
        self.calls.append((term, context, list(rejected or [])))
        for m in self.meanings.get(term, []):
            if m not in (rejected or []):
                return (None, "common") if m == "COMMON" else (m, "claude")
        return None, ""


def _wait(svc):
    import time
    for _ in range(100):
        if not svc._pending:
            return
        time.sleep(0.02)


def test_studio_meanings_win(tmp_path):
    g = Glossary(tmp_path / "g.json")
    assert "After Effects" in g.get("ae").definition
    assert "Purchase order" in g.get("po").definition
    assert "Statement of work" in g.get("sow").definition
    assert [k for _, _, k in g.find("can you render it")] == []      # everyday studio word: not flagged
    assert [k for _, _, k in g.find("send the SOW and PO")] == ["sow", "po"]


def test_old_lookup_does_not_override_studio_meaning(tmp_path):
    import json
    (tmp_path / "g.json").write_text(json.dumps({"terms": {"sow": {
        "term": "SOW", "definition": "Sips of water", "source": "claude"}}}), encoding="utf-8")
    assert "Statement of work" in Glossary(tmp_path / "g.json").get("sow").definition


def test_hide_wrong_and_type_meaning(tmp_path):
    events = []
    llm = FakeLLM({"QBR": ["Quantitative blood report.", "Quarterly business review."]})
    svc = TermsService(TermsConfig(), Glossary(tmp_path / "g.json"), llm, events.append,
                       redact=lambda t: t.replace("Jaymi", "[NAME]"))
    svc.scan("Jaymi wants the QBR deck by Friday")
    _wait(svc)
    e = svc.glossary.get("qbr")
    assert e.definition == "Quantitative blood report."
    assert llm.calls[0][1] == "[NAME] wants the QBR deck by Friday"     # context, redacted
    assert svc.wrong("qbr")
    _wait(svc)
    assert e.definition == "Quarterly business review." and e.rejected == ["Quantitative blood report."]
    svc.set_definition("qbr", "Quarterly business review with the client")
    assert e.source == "yours"
    svc.hide("qbr", days=1)
    assert events[-1].hidden
    assert svc.scan("the QBR again") == ()                              # hidden for today
    again = Glossary(tmp_path / "g.json").get("qbr")                    # all of it is saved
    assert again.hidden() and again.definition.startswith("Quarterly business review with")


def test_everyday_words_get_ignored(tmp_path):
    svc = TermsService(TermsConfig(), Glossary(tmp_path / "g.json"), FakeLLM({"nitpicky": ["COMMON"]}),
                       lambda ev: None)
    svc.scan("they were super nitpicky about it")
    _wait(svc)
    assert svc.glossary.get("nitpicky").ignored
    assert svc.scan("very nitpicky again") == ()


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

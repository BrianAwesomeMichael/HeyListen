from heylisten.core.transcriber import Word, last_sentence_end


def words(*texts):
    return [Word(t, i * 0.5, i * 0.5 + 0.4) for i, t in enumerate(texts)]


def test_no_sentence_end():
    assert last_sentence_end(words("we", "should", "titrate")) is None


def test_sentence_end_needs_a_following_word():
    # The speaker may still continue the sentence; wait for the next word.
    assert last_sentence_end(words("hold", "the", "metformin.")) is None


def test_finds_last_finished_sentence():
    ws = words("Labs", "dropped.", "Any", "objection?", "I", "think")
    assert last_sentence_end(ws) == 3


def test_abbreviation_is_not_a_sentence_end():
    assert last_sentence_end(words("ask", "Dr.", "Patel", "about")) is None


def test_quote_after_period():
    assert last_sentence_end(words("she", 'said "stop."', "Then")) == 1

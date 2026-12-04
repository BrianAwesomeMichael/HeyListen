from heylisten.core.transcriber import TAIL_PAD_S, find_endpoint

SR = 16_000


def test_no_speech_keeps_listening():
    assert find_endpoint(SR * 2, [], 0.6, 15) is None


def test_speech_still_going_keeps_listening():
    speech = [{"start": 0, "end": int(1.9 * SR)}]
    assert find_endpoint(2 * SR, speech, 0.6, 15) is None


def test_silence_after_speech_finalizes_with_tail_pad():
    speech = [{"start": 0, "end": SR}]
    cut = find_endpoint(2 * SR, speech, 0.6, 15)
    assert cut == SR + int(TAIL_PAD_S * SR)


def test_long_utterance_cuts_in_biggest_gap():
    speech = [
        {"start": 0, "end": 5 * SR},
        {"start": int(5.1 * SR), "end": 9 * SR},
        {"start": 10 * SR, "end": 16 * SR},  # 1 s gap before this one
    ]
    cut = find_endpoint(16 * SR, speech, 0.6, 15)
    assert cut == int(9.5 * SR)


def test_long_utterance_without_gap_cuts_at_end():
    speech = [{"start": 0, "end": 16 * SR}]
    assert find_endpoint(16 * SR, speech, 0.6, 15) == 16 * SR

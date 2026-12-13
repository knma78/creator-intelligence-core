from processor.subtitle import parse_vtt


def test_adjacent_vtt_cues_keep_both_timestamps():
    cues = parse_vtt('WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n第一句\n00:00:02.000 --> 00:00:03.000\n第二句\n')
    assert [cue.text for cue in cues] == ['第一句', '第二句']
    assert [cue.start for cue in cues] == [1.0, 2.0]

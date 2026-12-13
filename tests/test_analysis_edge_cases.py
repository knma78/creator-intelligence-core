from analyzer.comments import analyze_comments
from analyzer.hook import _opening_text
from models import Transcript, TranscriptSegment


def test_likes_with_units_are_sorted_without_losing_magnitude():
    result = analyze_comments({'comments': [{'message': 'a', 'like': '3.4k'}, {'message': 'b', 'like': '1.2万'}, {'message': 'c', 'like': 'unknown'}]})
    assert [item['message'] for item in result['hot_comments']] == ['b', 'a', 'c']


def test_short_first_segments_do_not_include_late_video():
    segments = [TranscriptSegment(start=i * 100, end=i * 100 + 1, text=str(i)) for i in range(5)]
    transcript = Transcript(video_id='fixture', text=' '.join(s.text for s in segments), source='local', text_path=None, segments=segments)
    assert _opening_text(transcript) == '0 1 2'

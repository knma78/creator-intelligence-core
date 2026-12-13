from __future__ import annotations

from typing import Any
import re

from analyzer.keywords import extract_keywords

POSITIVE_WORDS = ["好看", "喜欢", "支持", "厉害", "优秀", "学到了", "牛", "赞", "舒服"]
NEGATIVE_WORDS = ["不好", "垃圾", "失望", "难受", "错误", "离谱", "尴尬", "反感"]


def _like_count(value: Any) -> float:
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*([kKwW万]?)\s*', str(value or ''))
    if not match:
        return 0.0
    factor = {'k': 1000, 'w': 10000, '万': 10000}.get(match.group(2).lower(), 1)
    return float(match.group(1)) * factor


def analyze_comments(comments_payload: dict[str, Any]) -> dict[str, Any]:
    comments = comments_payload.get("comments") or []
    messages = [str(item.get("message", "")) for item in comments if item.get("message")]
    text = "\n".join(messages)
    positive = sum(text.count(word) for word in POSITIVE_WORDS)
    negative = sum(text.count(word) for word in NEGATIVE_WORDS)
    return {
        "status": comments_payload.get("status"),
        "comment_count": len(messages),
        "keywords": extract_keywords(text, top_n=20) if text else [],
        "sentiment": _sentiment_label(positive, negative),
        "signals": {
            "positive_words": positive,
            "negative_words": negative,
            "question_marks": text.count("?") + text.count("？"),
            "exclamation_marks": text.count("!") + text.count("！"),
        },
        "hot_comments": sorted(
            comments,
            key=lambda item: _like_count(item.get("like")),
            reverse=True,
        )[:10],
        "reason": comments_payload.get("reason"),
    }


def _sentiment_label(positive: int, negative: int) -> str:
    if positive > negative:
        return "偏正向"
    if negative > positive:
        return "偏负向"
    return "中性/混合"

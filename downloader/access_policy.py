"""Classify observed access failures, never infer a login requirement from a URL."""
from __future__ import annotations

import re

LABELS = {"bilibili": "B站", "youtube": "YouTube", "douyin": "抖音", "xiaohongshu": "小红书"}


def access_issue(exc: Exception, platform: str | None) -> dict | None:
    if platform not in LABELS:
        return None
    messages, seen = [], set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        messages.append(str(current).lower())
        current = current.__cause__ or current.__context__
    # Humanized wrappers may suggest login as one possible remedy. Only the
    # underlying failure is evidence of an actual access requirement.
    text = messages[-1]
    if any(term in text for term in ("http error 429", "http 429", "429 client error", "too many requests", "请求太频繁", "请求频繁", "rate limit")):
        category = "rate_limited"
        message = "平台限制了请求频率，请稍后重试；这不等于必须登录。"
    elif any(term in text for term in ("captcha", "not a bot", "unusual traffic", "人机验证", "安全验证", "fresh cookies", "s_v_web_id")):
        category = "verification_required"
        message = "平台要求人工验证或新的访问会话；请在官方页面完成验证，必要时登录后带会话重试。"
    elif any(term in text for term in ("sign in", "log in to", "login required", "not logged in", "authentication required", "请先登录", "用户未登录", "要求登录", "需要登录", "大会员专享", "premium member", "members-only", "private video", "age-restricted")) or re.search(r"(?:http(?: error)?\s*401\b|\b401\s+client error|(?:code[\s:=]*|\[)-101\b)", text):
        category = "login_required"
        message = "平台返回登录或账号权限限制。请使用有权访问该内容的账号登录，再勾选“本次使用已保存登录”重新提交；登录不保证具备会员或购买权限。"
    elif platform == "douyin" and "empty 200 response" in text:
        category = "access_blocked"
        message = "主页接口返回空响应，当前未取得作品列表；这可能是访问风控，不能据此断定必须登录，也不代表该作者已学习完毕。请先在官方页面检查能否访问；如需使用账号验证，可登录后勾选“本次使用已保存登录”重试，或改用公开单视频链接。"
    elif re.search(r"(?:http(?: error)?\s*(?:403|412)\b|\b(?:403|412)\s+(?:forbidden|client error)|(?:code[\s:=]*|\[)-(?:352|412|799)\b)", text):
        category = "access_blocked"
        message = "平台拒绝了当前请求，可能是风控、网络或访问权限问题，不能仅凭此判定必须登录。可先在官方页面检查，必要时登录验证后重试。"
    else:
        return None
    return {"platform": platform, "category": category, "login_required": category == "login_required",
            "message": f"{LABELS[platform]}：{message}"}

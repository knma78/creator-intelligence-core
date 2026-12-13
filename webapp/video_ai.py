"""Credentials go to private local config, never to queued jobs."""
from http import HTTPStatus
from urllib.parse import urlsplit

from features.api import validate_brief, script_video_runtime_status, production_profile, script_delivery_ready
from infrastructure.jobs import JobQueueFullError


def handle_video_ai_request(handler, state, parsed, method):
    if not parsed.path.startswith("/api/production/ai/"):
        return False
    try:
        if method == "GET" and parsed.path == "/api/production/ai/settings":
            handler._send_json(state.video_ai.status())
            return True
        if method != "POST":
            handler._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return True
        origin = handler.headers.get("Origin")
        if origin and urlsplit(origin).netloc != handler.headers.get("Host"):
            handler._send_json({"error": "仅接受同源请求。"}, HTTPStatus.FORBIDDEN)
            return True
        if not handler.headers.get("Content-Type", "").startswith("application/json"):
            raise ValueError("请求需要 application/json。")
        payload = handler._read_json_object(max_bytes=64 * 1024)
        if payload is None:
            return True
        if parsed.path == "/api/production/ai/settings":
            handler._send_json(state.video_ai.save(payload))
            return True
        if parsed.path not in {"/api/production/ai/test", "/api/production/ai/generate"}:
            handler._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return True
        if not state.video_ai.status()["configured"]:
            raise ValueError("请先保存可用的 API 地址、模型和 Key。")
        if parsed.path.endswith("/test"):
            job_payload = {"mode": "ai_video", "operation": "test", "source": "AI 连接测试"}
        else:
            brief = validate_brief(payload)
            platform = str(payload.get("platform") or "douyin")
            fps = int(payload.get("fps") or 30)
            production_profile(platform, fps).validate()
            voice = str(payload.get("voice") or "zh-CN-XiaoxiaoNeural")
            rate = str(payload.get("tts_rate") or "+5%")
            if fps not in {24, 25, 30, 50, 60} or voice not in {
                "zh-CN-XiaoxiaoNeural", "zh-CN-YunxiNeural", "zh-CN-YunjianNeural"
            } or rate not in {"+0%", "+5%", "+10%"}:
                raise ValueError("帧率、旁白或语速不受支持。")
            render_after = payload.get("render_after") is True
            output_mode = str(payload.get("output_mode") or "mp4")
            if output_mode not in {"mp4", "capcut"}:
                raise ValueError("不支持的交付方式。")
            if render_after and not script_delivery_ready(
                script_video_runtime_status(state.settings, include_capcut=output_mode == "capcut"),
                output_mode,
            ):
                handler._send_json({"error": "制作环境尚未就绪，可先选择仅生成文稿与分镜。"},
                                   HTTPStatus.SERVICE_UNAVAILABLE)
                return True
            job_payload = {"mode": "ai_video", "source": brief["brief"][:120], **brief,
                           "platform": platform, "fps": fps, "voice": voice, "tts_rate": rate,
                           "render_after": render_after}
            job_payload["output_mode"] = output_mode
            job_payload["title"] = str(payload.get("title") or "")[:100]
        handler._send_json(state.submit(job_payload), HTTPStatus.CREATED)
    except JobQueueFullError as exc:
        handler._send_json({"error": str(exc)}, HTTPStatus.TOO_MANY_REQUESTS)
    except (ValueError, TypeError) as exc:
        handler._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
    except Exception:
        handler._send_json({"error": "视频 AI 配置或任务提交失败，请检查本地配置。"},
                           HTTPStatus.INTERNAL_SERVER_ERROR)
    return True

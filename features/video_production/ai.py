from __future__ import annotations

import hashlib
import json
from infrastructure.atomic_io import atomic_write_json, atomic_write_text
from infrastructure.cancellation import raise_if_cancelled
from production.ai_settings import VideoAIConfigStore
from production.ai_video import generate_ai_draft, validate_ai_draft, validate_brief
from production.script_video import preview_script_video_plan


def build_ai_video_job_handler(services):
    def handler(state, job_id, payload, _check_cancelled):
        if payload.get("content_mode") == "novel":
            raise ValueError("旧版小说写作任务已停用，请导入或粘贴正文制作口播。")
        cancelled = lambda: state.jobs.is_cancel_requested(job_id)
        state.jobs.update(job_id, stage="连接 AI", progress=5,
                          log="正在调用已保存的模型接口；API Key 不进入任务记录。")
        settings = state.video_ai.resolve()
        root = state.settings.video_production_dir / "ai_jobs" / job_id
        fingerprint = hashlib.sha256(json.dumps(
            {"brief": payload.get("brief"), "notes": payload.get("notes"),
             "seconds": payload.get("target_seconds"), "knowledge": payload.get("use_knowledge"),
             "model": settings.llm_model, "base_url": settings.llm_base_url},
            ensure_ascii=False, sort_keys=True,
        ).encode()).hexdigest()
        result = None
        try:
            cached = json.loads((root / "ai_draft.json").read_text(encoding="utf-8"))
            if cached.get("request_fingerprint") == fingerprint and payload.get("operation") != "test":
                result = {**cached, **validate_ai_draft(cached)}
                state.jobs.update(job_id, log="已复用本任务保存的 AI 文稿，跳过重复 API 调用。")
        except (OSError, ValueError, AttributeError):
            pass
        if result is None:
            progress = lambda stage, percent, message: state.jobs.update(job_id, stage=stage, progress=min(10, max(5, int(percent))), log=message)
            result = generate_ai_draft(payload, settings, cancel_requested=cancelled,
                                       test_connection=payload.get("operation") == "test",
                                       progress_callback=progress)
        raise_if_cancelled(cancelled)
        if payload.get("operation") == "test":
            state.jobs.update(job_id, status="done", stage="AI 连接成功", progress=100,
                              result={**result, "files": []}, log="模型已返回文本，连接测试通过。")
            return
        result["request_fingerprint"] = fingerprint
        draft_path = atomic_write_json(root / "ai_draft.json", result)
        script_path = atomic_write_text(root / "script.txt", result["script"])
        files = [services.file_item("AI 文稿与分镜 ai_draft.json", draft_path),
                 services.file_item("AI 旁白文稿 script.txt", script_path)]
        plan = preview_script_video_plan(result["script"], title=result["title"],
                                         settings=state.settings, ai_storyboard=result,
                                         content_mode=str(payload.get("content_mode") or "general"))
        draft_result = {"ai_draft": result, "plan": plan, "files": files, "agent_required": False}
        # Preserve the authored document if subsequent rendering fails/cancels.
        state.jobs.update(job_id, result=draft_result, progress=10, stage="AI 文稿校验通过",
                          log="文稿与分镜已保存；模型事实与示意画面仍需人工复核。")
        if payload.get("render_after"):
            from features.video_production.jobs import run_script_video_job
            run_script_video_job(state, job_id, {**payload, "script": result["script"],
                                                "title": result["title"], "ai_storyboard": result},
                                 services=services, finalize=False)
            completed = state.jobs.get(job_id)
            state.jobs.update(job_id, status="done", result={**completed["result"], "ai_draft": result,
                                               "plan": plan,
                                               "files": completed["result"].get("files", []) + files})
        else:
            state.jobs.update(job_id, status="done", progress=100, stage="AI 文稿与分镜就绪",
                              result=draft_result, log="已回填文稿并生成分镜预览，可修改后继续制作。")
    return handler

"""Private production API configuration; public status never contains credentials."""
from __future__ import annotations

import base64
import ctypes
import json
import os
import threading
from dataclasses import replace
from urllib.parse import urlsplit

from config import Settings
from infrastructure.atomic_io import atomic_write_json


def _protect(data: bytes, *, decrypt: bool = False) -> bytes:
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = Blob()
    function = ctypes.windll.crypt32.CryptUnprotectData if decrypt else ctypes.windll.crypt32.CryptProtectData
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ValueError("无法读取或保存本机加密密钥，请重新填写 API Key。")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(result.data)


class VideoAIConfigStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.path = settings.base_dir / ".local" / "video-ai.json"
        self._lock = threading.RLock()
        self._session_key = ""

    def _read(self) -> dict:
        if not self.path.is_file():
            return {"use_default": True}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except (OSError, ValueError) as exc:
            raise ValueError("视频 AI 配置文件损坏，请重新保存配置。") from exc

    def resolve(self) -> Settings:
        with self._lock:
            data = self._read()
            if data.get("use_default", True):
                return self.settings
            key = self._session_key
            if not key and data.get("encrypted_key") and os.name == "nt":
                key = _protect(base64.b64decode(data["encrypted_key"]), decrypt=True).decode("utf-8")
            return replace(self.settings, llm_api_key=key or None,
                           llm_base_url=data.get("base_url") or None,
                           llm_model=data.get("model") or "",
                           llm_timeout=120)

    def status(self) -> dict:
        with self._lock:
            settings = self.resolve()
            return {"use_default": bool(self._read().get("use_default", True)),
                    "configured": bool(settings.llm_api_key and settings.llm_model),
                    "base_url": settings.llm_base_url or "https://api.openai.com/v1",
                    "model": settings.llm_model,
                    "key_saved": bool(settings.llm_api_key),
                    "key_storage": "windows_dpapi" if os.name == "nt" else "session_only"}

    def save(self, payload: dict) -> dict:
        with self._lock:
            if payload.get("use_default") is True:
                atomic_write_json(self.path, {"use_default": True})
                self._session_key = ""
                return self.status()
            base_url = str(payload.get("base_url") or "").strip().rstrip("/")
            parsed = urlsplit(base_url)
            if (parsed.scheme not in {"https", "http"} or not parsed.hostname
                    or parsed.username or parsed.password or parsed.query or parsed.fragment):
                raise ValueError("API 地址须为不含账号、密码或查询参数的 http(s) 地址。")
            model = str(payload.get("model") or "").strip()
            if not model or len(model) > 200 or any(c in model for c in "\r\n"):
                raise ValueError("请填写有效的模型名称。")
            old = self._read()
            key = str(payload.get("api_key") or "").strip()
            if len(key) > 8192 or any(c in key for c in "\r\n"):
                raise ValueError("API Key 格式无效。")
            # Blank means keep the custom key, never copy the shared .env key.
            encoded = old.get("encrypted_key") if not old.get("use_default", True) else None
            if payload.get("clear_key") is True:
                key, encoded, self._session_key = "", None, ""
            elif key:
                encoded = base64.b64encode(_protect(key.encode())).decode() if os.name == "nt" else None
                self._session_key = key
            data = {"use_default": False, "base_url": base_url, "model": model}
            if encoded:
                data["encrypted_key"] = encoded
            atomic_write_json(self.path, data)
            return self.status()

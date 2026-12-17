from typing import Any

import requests

try:
    from .base import ProviderAdapter
except ImportError:  # Support legacy api/ working-directory imports.
    from providers.base import ProviderAdapter


class OpenAIProviderAdapter(ProviderAdapter):
    def name(self) -> str:
        return "openai"

    def chat(self, request: dict[str, Any]) -> dict[str, Any]:
        # Banana Pulse: GPT-6 routed-chat compatibility
        if str(request.get("payload", {}).get("model", "")).startswith("gpt-6"):
            return self._gpt6_chat(request)
        base = str(request["base"]).rstrip("/")
        payload = dict(request["payload"])
        timeout = int(request.get("timeout", 60))
        api_key = str(request.get("api_key") or "")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not configured")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        r = requests.post(f"{base}/chat/completions", json=payload, headers=headers, timeout=timeout)
        r.raise_for_status()
        return r.json()


    def _gpt6_chat(self, request: dict[str, Any]) -> dict[str, Any]:
        payload = dict(request["payload"])
        if payload.get("tools") or payload.get("stop"):
            raise ValueError("GPT-6 routed chat currently supports text/schema output, not tools or stop sequences")
        if payload.get("temperature") is not None or payload.get("top_p") is not None:
            raise ValueError("GPT-6 routed chat uses model-default sampling; omit temperature and top_p")
        response_payload = {
            "model": payload["model"],
            "input": payload.get("messages", []),
            "store": False,
            "reasoning": {"effort": "low"},
            "max_output_tokens": int(payload.get("max_tokens", 3000)),
        }
        response_format = payload.get("response_format", {})
        if response_format:
            if response_format.get("type") != "json_schema":
                raise ValueError("GPT-6 routed chat requires strict json_schema for structured output")
            schema = response_format["json_schema"]
            response_payload["text"] = {"format": {"type": "json_schema", **schema}}
        raw = self.responses({**request, "payload": response_payload})
        content = "".join(
            str(part.get("text", ""))
            for item in raw.get("output", []) if item.get("type") == "message"
            for part in item.get("content", []) if part.get("type") == "output_text"
        )
        usage = raw.get("usage", {})
        return {
            "id": raw.get("id", ""), "object": "chat.completion",
            "created": int(raw.get("created_at", 0)), "model": raw.get("model", payload["model"]),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                         "finish_reason": "stop" if raw.get("status") == "completed" else "length"}],
            "usage": {"prompt_tokens": usage.get("input_tokens", 0),
                      "completion_tokens": usage.get("output_tokens", 0),
                      "total_tokens": usage.get("total_tokens", 0)},
        }

    def completions(self, request: dict[str, Any]) -> dict[str, Any]:
        # Keep completions support by mapping prompt to chat completion.
        payload = dict(request["payload"])
        prompt = str(payload.get("prompt", ""))
        model = str(payload.get("model"))
        chat_payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
        }
        if "max_tokens" in payload:
            chat_payload["max_tokens"] = payload["max_tokens"]
        if "temperature" in payload:
            chat_payload["temperature"] = payload["temperature"]
        if "top_p" in payload:
            chat_payload["top_p"] = payload["top_p"]
        if "stop" in payload:
            chat_payload["stop"] = payload["stop"]

        raw = self.chat({**request, "payload": chat_payload})
        text = ""
        choices = raw.get("choices", []) if isinstance(raw, dict) else []
        if choices:
            text = str(choices[0].get("message", {}).get("content", ""))
        return {
            "id": raw.get("id", ""),
            "object": "text_completion",
            "created": raw.get("created", 0),
            "model": model,
            "choices": [{"index": 0, "text": text, "finish_reason": choices[0].get("finish_reason", "stop") if choices else "stop"}],
            "usage": raw.get("usage", {}),
        }

    def embeddings(self, request: dict[str, Any]) -> dict[str, Any]:
        base = str(request["base"]).rstrip("/")
        payload = dict(request["payload"])
        timeout = int(request.get("timeout", 60))
        api_key = str(request.get("api_key") or "")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not configured")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        r = requests.post(f"{base}/embeddings", json=payload, headers=headers, timeout=timeout)
        r.raise_for_status()
        return r.json()

    def responses(self, request: dict[str, Any]) -> dict[str, Any]:
        base = str(request["base"]).rstrip("/")
        payload = dict(request["payload"])
        timeout = int(request.get("timeout", 180))
        api_key = str(request.get("api_key") or "")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not configured")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        response = requests.post(
            f"{base}/responses",
            json=payload,
            headers=headers,
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json()

    def normalize_error(self, error: Exception) -> dict[str, Any]:
        msg = str(error)
        lower = msg.lower()
        if "429" in lower or "rate" in lower:
            return {"type": "rate_limited", "message": msg, "retryable": True}
        if "401" in lower or "403" in lower:
            return {"type": "auth_error", "message": msg, "retryable": False}
        if "404" in lower:
            return {"type": "model_unavailable", "message": msg, "retryable": False}
        return {"type": "provider_error", "message": msg, "retryable": "5" in lower}

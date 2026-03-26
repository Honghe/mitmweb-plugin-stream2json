"""
mitmproxy addon: OpenAI SSE → Comment JSON viewer
将 OpenAI SSE 流解析合并后，写入 flow 的 Comment 字段，
在 mitmweb 的 Comment tab 中查看，原始响应数据完全不变。

用法:
  mitmweb --scripts openai_sse_to_json_comment.py
  mitmdump --scripts openai_sse_to_json_comment.py
"""

import json
import re
from mitmproxy import http


def _parse_sse_chunks(raw: bytes) -> list[dict]:
    """将原始 SSE 字节流解析为 delta chunk 列表。"""
    chunks = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            chunks.append(json.loads(payload))
        except json.JSONDecodeError:
            pass
    return chunks


def _merge_chunks(chunks: list[dict]) -> dict:
    """
    将多个 delta chunk 合并，返回类似非流式响应的结构。
    兼容 reasoning 字段（Qwen3 思考链等扩展字段）。
    """
    if not chunks:
        return {}

    # 从第一个 chunk 取 meta 信息
    first = chunks[0]
    result = {
        "id": first.get("id"),
        "object": "chat.completion",  # 非流式对象类型
        "created": first.get("created"),
        "model": first.get("model"),
        "choices": [],
    }

    choices: dict[int, dict] = {}

    for chunk in chunks:
        for choice in chunk.get("choices", []):
            idx = choice.get("index", 0)
            if idx not in choices:
                choices[idx] = {
                    "index": idx,
                    "role": None,
                    "reasoning": "",
                    "content": "",
                    "finish_reason": None,
                }
            delta = choice.get("delta", {})
            if delta.get("role"):
                choices[idx]["role"] = delta["role"]
            if delta.get("reasoning"):
                choices[idx]["reasoning"] += delta["reasoning"]
            if delta.get("content"):
                choices[idx]["content"] += delta["content"]
            if choice.get("finish_reason"):
                choices[idx]["finish_reason"] = choice["finish_reason"]

    for idx in sorted(choices):
        c = choices[idx]
        item = {
            "index": c["index"],
            "message": {
                "role": c["role"] or "assistant",
                "content": c["content"],
            },
            "finish_reason": c["finish_reason"],
        }
        if c["reasoning"]:
            item["message"]["reasoning"] = c["reasoning"]
        result["choices"].append(item)

    return result


class SseCommentViewer:
    """
    解析 SSE 流后将合并 JSON 写入 flow.comment，
    在 mitmweb Comment tab 中展示，原始流不受影响。
    """

    PATH_PATTERN = re.compile(r"/v1/chat/completions")

    def response(self, flow: http.HTTPFlow) -> None:
        req = flow.request
        res = flow.response

        if not self.PATH_PATTERN.search(req.path):
            return

        content_type = res.headers.get("content-type", "")
        if "text/event-stream" not in content_type:
            return

        raw = res.content
        if not raw:
            return

        chunks = _parse_sse_chunks(raw)
        if not chunks:
            return

        merged = _merge_chunks(chunks)
        pretty = json.dumps(merged, ensure_ascii=False, indent=2)

        # 写入 Comment，mitmweb 右侧 Comment tab 可直接查看
        flow.comment = f"{pretty}"


addons = [SseCommentViewer()]

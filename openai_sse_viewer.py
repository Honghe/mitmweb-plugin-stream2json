"""
mitmproxy addon: OpenAI SSE → 内置 HTTP JSON 查看器
- 原始响应完全不变，不修改 mitmweb Comment
- 内置 HTTP 服务（默认 :8099）提供格式化查看页面
- URL 格式: /ids/<flow_id>
- 侧边栏每10秒通过 /api/flows 局部刷新，不影响当前 tab

用法:
  mitmweb --scripts openai_sse_viewer.py
"""

import json
import re
import threading
from collections import OrderedDict
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

from mitmproxy import http

# ── 配置 ──────────────────────────────────────────────
VIEWER_PORT = 8099
MAX_FLOWS = 200
PATH_PATTERN = re.compile(r"/v1/chat/completions")
# ──────────────────────────────────────────────────────

_store: OrderedDict[str, dict] = OrderedDict()
_lock = threading.Lock()


# ── SSE 解析 ──────────────────────────────────────────

def _parse_sse_chunks(raw: bytes) -> list[dict]:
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
    if not chunks:
        return {}
    first = chunks[0]
    result = {
        "id": first.get("id"),
        "object": "chat.completion",
        "created": first.get("created"),
        "model": first.get("model"),
        "choices": [],
    }
    choices: dict[int, dict] = {}
    for chunk in chunks:
        for choice in chunk.get("choices", []):
            idx = choice.get("index", 0)
            if idx not in choices:
                choices[idx] = {"index": idx, "role": None,
                                "reasoning": "", "content": "",
                                "finish_reason": None}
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
        msg = {"role": c["role"] or "assistant", "content": c["content"]}
        if c["reasoning"]:
            msg["reasoning"] = c["reasoning"]
        result["choices"].append({
            "index": c["index"],
            "message": msg,
            "finish_reason": c["finish_reason"],
        })
    return result


# ── HTML ──────────────────────────────────────────────

def _e(s: str) -> str:
    """HTML escape"""
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


PAGE_HTML = """\
<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>SSE Viewer</title>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: 'Segoe UI', system-ui, sans-serif;
  background: #f6f8fa; color: #1f2328;
  display: flex; height: 100vh; overflow: hidden;
}

/* ── Sidebar ── */
#sidebar {
  width: 300px; min-width: 180px; flex-shrink: 0;
  background: #fff; border-right: 1px solid #d0d7de;
  display: flex; flex-direction: column; overflow: hidden;
}
#sidebar-header {
  padding: 10px 12px; border-bottom: 1px solid #d0d7de;
  display: flex; align-items: center; gap: 6px; flex-shrink: 0;
}
#sidebar-header h2 { font-size: 12px; font-weight: 600; color: #57606a; flex: 1; }
#flow-count { font-size: 11px; color: #8c959f; }
#sidebar-list { overflow-y: auto; flex: 1; }

.flow-item {
  padding: 9px 12px; cursor: pointer;
  border-left: 3px solid transparent;
  border-bottom: 1px solid #f3f4f6;
  transition: background .12s;
}
.flow-item:hover  { background: #f3f4f6; }
.flow-item.active { background: #dbeafe; border-left-color: #2563eb; }
.flow-model {
  font-size: 12px; font-weight: 600; color: #1d4ed8;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.flow-meta { font-size: 11px; color: #57606a; margin-top: 2px; }
.flow-fid  { font-size: 10px; color: #8c959f; font-family: monospace; margin-top: 1px; }

/* ── Main ── */
#main {
  flex: 1; display: flex; flex-direction: column; overflow: hidden;
  background: #f6f8fa;
}
#toolbar {
  padding: 10px 16px; border-bottom: 1px solid #d0d7de;
  background: #fff; display: flex; align-items: center; gap: 8px; flex-shrink: 0;
}
#toolbar-title { font-size: 13px; color: #57606a; flex: 1; }
.tag {
  display: inline-block; padding: 1px 8px; border-radius: 99px;
  font-size: 11px; font-weight: 600;
  background: #dbeafe; color: #1d4ed8; border: 1px solid #bfdbfe;
}
.btn {
  background: #fff; border: 1px solid #d0d7de; color: #1f2328;
  padding: 4px 12px; border-radius: 6px; cursor: pointer; font-size: 12px;
}
.btn:hover { background: #f3f4f6; }

/* ── Tabs ── */
#tabs {
  display: flex; border-bottom: 1px solid #d0d7de;
  padding: 0 16px; background: #fff; flex-shrink: 0;
}
.tab {
  padding: 8px 14px; cursor: pointer; font-size: 13px; color: #57606a;
  border-bottom: 2px solid transparent; margin-bottom: -1px;
  user-select: none;
}
.tab:hover  { color: #1f2328; }
.tab.active { color: #1d4ed8; border-bottom-color: #2563eb; font-weight: 600; }

/* ── Content ── */
#content { flex: 1; overflow-y: auto; padding: 16px; }
.tab-panel { display: none; }
.tab-panel.active { display: block; }

pre {
  background: #fff; border: 1px solid #d0d7de; border-radius: 8px;
  padding: 16px; font-size: 12.5px; line-height: 1.65;
  white-space: pre-wrap; word-break: break-word;
  font-family: 'Cascadia Code', 'Fira Code', monospace;
}
.msg-box {
  background: #fff; border: 1px solid #d0d7de; border-radius: 8px;
  padding: 14px 16px; margin-bottom: 12px;
}
.msg-role {
  font-size: 11px; font-weight: 700; color: #2563eb;
  text-transform: uppercase; letter-spacing: .05em; margin-bottom: 8px;
}
.msg-content { font-size: 14px; line-height: 1.75; white-space: pre-wrap; }
.msg-reasoning {
  font-size: 12px; color: #57606a; margin-top: 10px;
  padding-top: 10px; border-top: 1px solid #d0d7de; white-space: pre-wrap;
}
#empty {
  display: flex; align-items: center; justify-content: center;
  height: 100%; color: #57606a; font-size: 14px;
}
</style>
</head>
<body>

<div id="sidebar">
  <div id="sidebar-header">
    <h2>📡 SSE Flows</h2>
    <span id="flow-count"></span>
  </div>
  <div id="sidebar-list">%%SIDEBAR%%</div>
</div>

<div id="main">
  %%MAIN%%
</div>

<script>
// 当前选中的 flow id（从 URL 路径 /ids/<id> 读取）
const pathParts = window.location.pathname.split('/');
const currentId = (pathParts[1] === 'ids' && pathParts[2]) ? pathParts[2] : null;

function selectFlow(id) {
  window.location.href = '/ids/' + id;
}

// Tab 切换：纯前端，不刷新页面
function showTab(name) {
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  const panel = document.getElementById('panel-' + name);
  const tab   = document.querySelector('.tab[data-tab="' + name + '"]');
  if (panel) panel.classList.add('active');
  if (tab)   tab.classList.add('active');
}

function copyJson() {
  const pre = document.querySelector('#panel-json pre');
  if (pre) navigator.clipboard.writeText(pre.textContent);
}

// 只刷新左侧列表，不影响右侧内容和当前 tab
function refreshSidebar() {
  fetch('/api/flows')
    .then(r => r.json())
    .then(flows => {
      document.getElementById('flow-count').textContent = flows.length + ' 条';
      const list = document.getElementById('sidebar-list');
      if (!flows.length) {
        list.innerHTML = '<div style="padding:16px;font-size:12px;color:#8c959f">暂无数据</div>';
        return;
      }
      let html = '';
      for (const f of flows) {
        const active = (f.id === currentId) ? 'active' : '';
        html += `<div class="flow-item ${active}" onclick="selectFlow('${f.id}')">
  <div class="flow-model">${f.model}</div>
  <div class="flow-meta">${f.time} &nbsp;·&nbsp; ${f.finish}</div>
  <div class="flow-fid">${f.id_short}</div>
</div>`;
      }
      list.innerHTML = html;
    })
    .catch(() => {});
}

refreshSidebar();
setInterval(refreshSidebar, 10000);
</script>
</body>
</html>
"""


def _render_sidebar_items() -> str:
    with _lock:
        flows = list(_store.items())
    if not flows:
        return '<div style="padding:16px;font-size:12px;color:#8c959f">暂无数据</div>'
    html = ""
    for fid, data in reversed(flows):
        model = data.get("model", "unknown").split("/")[-1]
        t = data.get("time", "")
        choices = data.get("merged", {}).get("choices", [])
        finish = choices[0].get("finish_reason", "") if choices else ""
        html += (
            f'<div class="flow-item" onclick="selectFlow(\'{fid}\')">'
            f'<div class="flow-model">{_e(model)}</div>'
            f'<div class="flow-meta">{t} &nbsp;·&nbsp; {finish}</div>'
            f'<div class="flow-fid">{fid[:8]}</div>'
            f'</div>'
        )
    return html


def _render_main(selected_id: str | None) -> str:
    if not selected_id:
        with _lock:
            has_any = bool(_store)
        if has_any:
            return '<div id="empty">← 从左侧选择一条 Flow</div>'
        return '<div id="empty">等待 SSE 请求...</div>'

    with _lock:
        data = _store.get(selected_id)
    if not data:
        return '<div id="empty">Flow 不存在或已过期</div>'

    merged = data.get("merged", {})
    choices = merged.get("choices", [])
    model = merged.get("model", "unknown")
    finish = choices[0].get("finish_reason", "") if choices else ""

    # 消息 tab
    pretty_html = ""
    for c in choices:
        msg = c.get("message", {})
        content = _e(msg.get("content", ""))
        pretty_html += (
            f'<div class="msg-box">'
            f'<div class="msg-role">{msg.get("role","assistant")} · choice {c["index"]}</div>'
            f'<div class="msg-content">{content}</div>'
            f'</div>'
        )

    # 思考链 tab
    reasoning_texts = [
        c.get("message", {}).get("reasoning", "")
        for c in choices if c.get("message", {}).get("reasoning")
    ]
    if reasoning_texts:
        r_tab_btn = '<div class="tab" data-tab="reasoning" onclick="showTab(\'reasoning\')">思考链</div>'
        r_html = "".join(
            f'<div class="msg-box">'
            f'<div class="msg-role">Reasoning · choice {i}</div>'
            f'<div class="msg-reasoning">{_e(t)}</div>'
            f'</div>'
            for i, t in enumerate(reasoning_texts)
        )
        r_panel = f'<div id="panel-reasoning" class="tab-panel">{r_html}</div>'
    else:
        r_tab_btn = ""
        r_panel = ""

    json_str = json.dumps(merged, ensure_ascii=False, indent=2)

    return (
        f'<div id="toolbar">'
        f'<span id="toolbar-title">{_e(model)} &nbsp;<span class="tag">{finish}</span></span>'
        f'<button class="btn" onclick="copyJson()">复制 JSON</button>'
        f'</div>'
        f'<div id="tabs">'
        f'<div class="tab active" data-tab="pretty" onclick="showTab(\'pretty\')">消息</div>'
        f'<div class="tab" data-tab="json" onclick="showTab(\'json\')">Raw JSON</div>'
        f'{r_tab_btn}'
        f'</div>'
        f'<div id="content">'
        f'<div id="panel-pretty" class="tab-panel active">{pretty_html}</div>'
        f'<div id="panel-json"   class="tab-panel"><pre>{_e(json_str)}</pre></div>'
        f'{r_panel}'
        f'</div>'
    )


def _build_page(selected_id: str | None) -> str:
    sidebar = _render_sidebar_items()
    main = _render_main(selected_id)
    return PAGE_HTML.replace("%%SIDEBAR%%", sidebar).replace("%%MAIN%%", main)


# ── HTTP Handler ───────────────────────────────────────

class _Handler(BaseHTTPRequestHandler):

    def do_GET(self):
        path = urlparse(self.path).path.rstrip("/") or "/"

        # GET /api/flows  — JSON，供侧边栏局部刷新
        if path == "/api/flows":
            with _lock:
                flows = list(_store.items())
            result = []
            for fid, data in reversed(flows):
                model = data.get("model", "unknown").split("/")[-1]
                t = data.get("time", "")
                choices = data.get("merged", {}).get("choices", [])
                finish = choices[0].get("finish_reason", "") if choices else ""
                result.append({
                    "id": fid,
                    "id_short": fid[:8],
                    "model": model,
                    "time": t,
                    "finish": finish,
                })
            self._send_json(result)
            return

        # GET /ids/<flow_id>
        if path.startswith("/ids/"):
            fid = path[5:]
            self._send_html(_build_page(fid))
            return

        # GET /  — 首页
        if path == "/":
            self._send_html(_build_page(None))
            return

        self.send_response(404)
        self.end_headers()

    def _send_html(self, html: str):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def _start_viewer_server():
    server = HTTPServer(("0.0.0.0", VIEWER_PORT), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


# ── mitmproxy addon ───────────────────────────────────

class SseJsonViewer:

    def __init__(self):
        _start_viewer_server()

    def response(self, flow: http.HTTPFlow) -> None:
        if not PATH_PATTERN.search(flow.request.path):
            return
        if "text/event-stream" not in flow.response.headers.get("content-type", ""):
            return
        raw = flow.response.content
        if not raw:
            return

        chunks = _parse_sse_chunks(raw)
        if not chunks:
            return

        merged = _merge_chunks(chunks)
        fid = flow.id
        now = datetime.now().strftime("%H:%M:%S")

        with _lock:
            _store[fid] = {
                "time": now,
                "model": merged.get("model", "unknown"),
                "merged": merged,
            }
            while len(_store) > MAX_FLOWS:
                _store.popitem(last=False)

        # 不修改 mitmweb 的 comment，保持原始


addons = [SseJsonViewer()]

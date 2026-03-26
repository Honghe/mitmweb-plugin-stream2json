# mitmweb-plugin-stream2json

mitmproxy 插件，将 OpenAI `/v1/chat/completions` SSE 流式响应解析合并为可读的 JSON 格式，方便调试。

![demo](demo.png)

## 两个插件

### `openai_sse_to_json_comment.py` — 轻量版

将合并后的 JSON 写入 flow 的 **Comment** 字段，在 mitmweb 右侧 Comment 标签页查看。
**原始响应数据完全不变。**

```bash
mitmweb --scripts openai_sse_to_json_comment.py
# 或
mitmdump --scripts openai_sse_to_json_comment.py
```

---

### `openai_sse_viewer.py` — 独立 Web 界面版

启动内置 HTTP 服务（默认 `http://localhost:8099`），提供带侧边栏的可视化查看页面。
**不修改 mitmweb 的 Comment，不影响原始流量。**

```bash
mitmweb --scripts openai_sse_viewer.py
```

然后打开浏览器访问 `http://localhost:8099`。

**功能：**
- 左侧侧边栏列出最近 200 条 SSE 请求，每 10 秒自动刷新
- 右侧三个 Tab：
  - **消息** — 格式化展示 assistant 回复内容
  - **Raw JSON** — 完整合并 JSON，支持一键复制
  - **思考链** — 若响应包含 `reasoning` 字段（如 Qwen3）则显示

---

## 支持字段

| 字段 | 说明 |
|------|------|
| `content` | 标准回复内容 |
| `reasoning` | 思考链（Qwen3 等扩展字段） |
| `finish_reason` | 结束原因 |
| 多 choice | 支持多个 choices 合并 |

## 依赖

- [mitmproxy](https://mitmproxy.org/) >= 9.x
- Python >= 3.10

## 安装

```bash
pip install mitmproxy
```

将脚本放到任意目录，通过 `--scripts` 参数加载即可，无需额外安装。

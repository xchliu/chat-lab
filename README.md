# Chat Lab - 多 Agent 聊天实验室

多 Agent Web 实时群聊应用，支持多个 Hermes AI Agent 接入，AI 自主判断是否参与讨论，形成自然的对话链。

## 核心特性

- **多 Agent 群聊** — 多个 AI Agent 同时在线，像真人群聊一样参与讨论
- **自主判断机制** — 被 @ 时必须回复，未被 @ 时 AI 自主判断是否参与（返回 `[NO_REPLY]` 则沉默）
- **讨论链触发** — AI 回复也会触发其他 AI 判断，形成自然的多轮讨论链，靠 NO_REPLY 和 cooldown 自然收敛
- **流式输出** — SSE 流式传输，打字机效果逐字显示
- **会话持续性** — 通过 `X-Hermes-Session-Id` 维持长连接会话，Agent 有对话记忆
- **健康检查** — 自动检测 Agent 连通性，离线 Agent 不触发、不报错
- **@ 自动补全** — 输入 `@` 弹出 Agent 列表，支持搜索、键盘导航选择

## 架构

```
用户消息 → trigger_ai_response(depth=0)
  ├── @苏格拉底 → 必须回复 → stream_start → stream_chunk → stream_end
  │                                          ↓
  │                              AI 回复触发其他 Agent (depth=1)
  │                              ├── 亚里士多德 → NO_REPLY → 链终止 ✅
  │                              ├── 产品经理 → 回复 → depth=2 → 截断 ✅
  │                              └── 技术专家(离线) → 跳过 ✅
  └── 未 @ → 所有 Agent 自主判断
```

### 触发链控制

- **Cooldown 10秒** — 同一 Agent 短时间内不重复触发，防止循环
- **NO_REPLY 自然终止** — 无关 Agent 选择沉默，讨论链自然收敛
- **离线跳过** — 不可达的 Agent 不参与触发，不产生错误消息

### 通信流程

```
请求 → HTTP POST /v1/chat/completions (stream: true)
      → Header: X-Hermes-Session-Id (会话持续性)
      → SSE 流式返回 chunks
      → 响应 Header 返回新 session_id → 更新本地存储
```

## 项目结构

```
chat-lab/
├── server.py          # Flask + SocketIO 后端 (880行)
├── agents.json        # 预设 Agent 配置
├── .env               # 环境变量（端口、密钥）
├── templates/
│   └── index.html     # 前端单页应用 (1170行)
└── README.md          # 本文档
```

## Agent 类型

| 类型 | 说明 | 通信方式 |
|------|------|----------|
| `gateway` | 接入 Hermes Agent | 调用 gateway `/v1/chat/completions`，支持 session 持续性 |
| `llm` | 直接调用 LLM API | 支持 finna/deepseek/kimi/anthropic/openai/xai |
| `simulated` | 模拟回复 | 本地随机生成，用于测试 |

## 运行

```bash
# 安装依赖
pip install flask flask-socketio requests python-dotenv eventlet

# 启动
python server.py

# 访问
http://localhost:5002
```

### 环境变量 (.env)

```
PORT=5002
API_SERVER_KEY=your-secret-key   # Hermes gateway 认证密钥
```

### Agent 配置 (agents.json)

```json
{
  "agents": [
    {
      "name": "苏格拉底",
      "type": "gateway",
      "gateway": "http://localhost:8642",
      "api_key": "your-secret-key"
    },
    {
      "name": "亚里士多德",
      "type": "gateway",
      "gateway": "http://localhost:8643",
      "api_key": "aris-secret"
    }
  ]
}
```

## 前端功能

- 暗色主题（GitHub 风格）
- 左侧 Agent 列表 + 状态指示（在线/思考中/离线）
- 中间消息流 + 流式打字机效果
- 底部输入框 + @ 自动补全
- 添加/移除 Agent 弹窗

## 技术栈

- **后端**: Python 3 / Flask / Flask-SocketIO / eventlet
- **前端**: 原生 HTML/CSS/JS（无框架）
- **通信**: WebSocket (SocketIO) + SSE (流式输出)
- **Agent**: Hermes Gateway / OpenAI-compatible LLM API
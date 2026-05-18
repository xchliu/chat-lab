"""
Chat Lab - 多Agent聊天实验室后端
支持接入真实的Hermes Agent
"""
import json
import time
import threading
import argparse
import os
import requests
from flask import Flask, render_template, request, jsonify
from flask_socketio import SocketIO, emit

app = Flask(__name__)
app.config['SECRET_KEY'] = 'chat-lab-secret'
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# Agent存储
agents = {}
# 消息历史
messages = []
# Agent锁
agent_lock = threading.Lock()

def generate_id():
    import uuid
    return str(uuid.uuid4())[:8]

# ========== Agent健康检查 ==========

def check_agent_health(agent):
    """检查Agent是否可达，返回 True/False"""
    agent_type = agent.get('type', 'simulated')
    
    if agent_type == 'simulated':
        return True  # 模拟Agent永远在线
    
    if agent_type == 'gateway':
        gateway = agent.get('gateway', '')
        if not gateway:
            return False
        try:
            # 只测试端口连通性，不发完整请求（避免ping被AI当作真实消息处理导致超时）
            # 解析gateway URL获取host和port
            from urllib.parse import urlparse
            parsed = urlparse(gateway)
            host = parsed.hostname or 'localhost'
            port = parsed.port or 80
            
            import socket
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(5)
            result = sock.connect_ex((host, port))
            sock.close()
            
            # 端口可达 = gateway在线
            return result == 0
        except Exception:
            return False
    
    if agent_type == 'llm':
        gateway = agent.get('gateway', '')
        provider = agent.get('provider', 'finna')
        
        # 根据provider确定base_url
        provider_urls = {
            'finna': 'https://www.finna.com.cn/v1',
            'deepseek': 'https://api.deepseek.com/v1',
            'kimi': 'https://api.moonshot.cn/v1',
            'anthropic': 'https://api.anthropic.com',
            'openai': 'https://api.openai.com/v1',
            'xai': 'https://api.x.ai/v1',
        }
        base_url = gateway or provider_urls.get(provider, '')
        if not base_url:
            return False
        
        try:
            # 轻量级models接口测试连通性（不消耗token）
            resp = requests.get(f"{base_url}/models", timeout=10)
            return resp.status_code in (200, 401, 403)
        except (requests.Timeout, requests.exceptions.ConnectionError, Exception):
            return False
    
    return False

def update_agent_status(agent_id, status):
    """更新Agent状态并广播"""
    with agent_lock:
        if agent_id in agents:
            old_status = agents[agent_id]['status']
            agents[agent_id]['status'] = status
            agents[agent_id]['last_seen'] = time.time()
            if old_status != status:
                print(f"[Chat Lab] Agent {agents[agent_id]['name']} 状态变更: {old_status} → {status}")
    
    socketio.emit('agent_status', {'agent_id': agent_id, 'status': status})

def health_check_all():
    """检查所有Agent的健康状态"""
    print("[Chat Lab] 执行健康检查...")
    with agent_lock:
        agent_ids = list(agents.keys())
    
    for agent_id in agent_ids:
        with agent_lock:
            agent = agents.get(agent_id)
        if not agent:
            continue
        
        healthy = check_agent_health(agent)
        status = 'online' if healthy else 'offline'
        update_agent_status(agent_id, status)
    
    with agent_lock:
        online = sum(1 for a in agents.values() if a['status'] == 'online')
        offline = sum(1 for a in agents.values() if a['status'] == 'offline')
    print(f"[Chat Lab] 健康检查完成: {online}在线, {offline}离线")

def start_health_check_loop():
    """启动定期健康检查（每60秒）+ 配置持久化（每5分钟）"""
    def loop():
        save_counter = 0
        while True:
            time.sleep(60)
            health_check_all()
            save_counter += 1
            # 每5分钟持久化一次（保存session_id等动态数据）
            if save_counter >= 5:
                save_agents()
                save_counter = 0
    
    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    print("[Chat Lab] 健康检查循环已启动（每60秒），配置持久化每5分钟")

AGENTS_CONFIG_PATH = os.path.join(os.path.dirname(__file__), 'agents.json')

# 加载预设Agent配置
def load_agent_config():
    """从配置文件加载预设Agent，保留原有ID和session_id"""
    if not os.path.exists(AGENTS_CONFIG_PATH):
        print(f"[Chat Lab] 配置文件不存在: {AGENTS_CONFIG_PATH}")
        return
    
    try:
        with open(AGENTS_CONFIG_PATH, 'r', encoding='utf-8') as f:
            config = json.load(f)
        
        with agent_lock:
            for agent_config in config.get('agents', []):
                # 保留原有 ID，确保重启后 session_id 能对应到同一个 Agent
                agent_id = agent_config.get('id') or generate_id()
                agent_type = agent_config.get('type', 'simulated')
                agents[agent_id] = {
                    'name': agent_config.get('name', f'Agent_{len(agents)+1}'),
                    'system_prompt': agent_config.get('system_prompt', '你是一个有帮助的AI助手。'),
                    'model': agent_config.get('model', 'MiniMax-M2.5'),
                    'provider': agent_config.get('provider', 'finna'),
                    'gateway': agent_config.get('gateway', ''),
                    'api_key': agent_config.get('api_key', ''),
                    'type': agent_type,
                    'status': 'online',
                    'last_seen': time.time(),
                    'session_id': agent_config.get('session_id'),  # 恢复会话持续性
                    'last_triggered': 0,
                }
                print(f"[Chat Lab] 加载Agent: {agents[agent_id]['name']} ({agent_type}) id={agent_id}")
        
        print(f"[Chat Lab] 共加载 {len(config.get('agents', []))} 个预设Agent")
    except Exception as e:
        print(f"[Chat Lab] 加载配置失败: {e}")

# 持久化Agent配置
def save_agents():
    """将当前agents写入agents.json，只持久化配置字段，运行时字段（session_id/status/last_triggered等）不存"""
    config = {'agents': []}
    with agent_lock:
        for agent_id, agent in agents.items():
            config['agents'].append({
                'id': agent_id,
                'name': agent['name'],
                'system_prompt': agent['system_prompt'],
                'model': agent['model'],
                'provider': agent['provider'],
                'gateway': agent['gateway'],
                'api_key': agent['api_key'],
                'type': agent['type'],
            })
    
    try:
        with open(AGENTS_CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        print(f"[Chat Lab] Agent配置已持久化 ({len(config['agents'])} 个)")
    except Exception as e:
        print(f"[Chat Lab] 持久化失败: {e}")

# 启动时加载配置 + 健康检查
load_agent_config()
health_check_all()
start_health_check_loop()

# 支持的模型提供商
SUPPORTED_PROVIDERS = [
    ('finna', 'MiniMax-M2.5'),
    ('finna_kimi', 'kimi-k2.6'),
    ('finna_glm', 'glm-5.1'),
    ('deepseek', 'deepseek-chat'),
    ('kimi', 'moonshot-v1-8k'),
    ('anthropic', 'claude-sonnet-4-20250514'),
    ('openai', 'gpt-4o'),
    ('xai', 'grok-3'),
]

@app.route('/')
def index():
    return render_template('index.html')

# ========== Agent管理API ==========

@app.route('/api/agents', methods=['GET'])
def get_agents():
    """获取所有Agent"""
    with agent_lock:
        agent_list = []
        for agent_id, agent in agents.items():
            agent_list.append({
                'id': agent_id,
                'name': agent['name'],
                'system_prompt': agent['system_prompt'],
                'model': agent['model'],
                'status': agent['status']
            })
        return jsonify(agent_list)

@app.route('/api/agents', methods=['POST'])
def add_agent():
    """添加Agent"""
    data = request.json
    agent_id = generate_id()
    agent_type = data.get('type', 'simulated')  # 'gateway', 'llm' 或 'simulated'
    
    with agent_lock:
        agents[agent_id] = {
            'name': data.get('name', f'Agent_{len(agents)+1}'),
            'system_prompt': data.get('system_prompt', '你是一个有帮助的AI助手。'),
            'model': data.get('model', 'MiniMax-M2.5'),
            'provider': data.get('provider', 'finna'),
            'gateway': data.get('gateway', ''),
            'api_key': data.get('api_key', ''),
            'type': agent_type,
            'status': 'online',
            'last_seen': time.time(),
            'session_id': None,  # Hermes gateway 会话持续性
            'last_triggered': 0,  # cooldown 控制
        }
    
    # 广播新Agent加入
    socketio.emit('agent_joined', {
        'id': agent_id,
        'name': agents[agent_id]['name'],
        'status': 'online',
        'type': agent_type
    })
    
    # 立即对新 Agent 做健康检查
    with agent_lock:
        new_agent = agents.get(agent_id)
    if new_agent:
        healthy = check_agent_health(new_agent)
        update_agent_status(agent_id, 'online' if healthy else 'offline')
    
    # 持久化
    save_agents()
    
    return jsonify({'success': True, 'agent_id': agent_id})

@app.route('/api/providers', methods=['GET'])
def get_providers():
    """获取支持的模型提供商"""
    return jsonify(SUPPORTED_PROVIDERS)

@app.route('/api/agents/<agent_id>', methods=['DELETE'])
def remove_agent(agent_id):
    """移除Agent"""
    with agent_lock:
        if agent_id in agents:
            name = agents[agent_id]['name']
            del agents[agent_id]
        else:
            return jsonify({'success': False, 'error': 'Agent not found'})
    
    # 广播Agent离开（在锁外）
    socketio.emit('agent_left', {
        'id': agent_id,
        'name': name
    })
    
    # 持久化（在锁外，避免死锁）
    save_agents()
    
    return jsonify({'success': True})

# ========== 消息API ==========

@app.route('/api/messages', methods=['GET'])
def get_messages():
    """获取历史消息"""
    return jsonify(messages[-100:])  # 最近100条

@app.route('/api/messages', methods=['POST'])
def send_message():
    """发送人类消息"""
    data = request.json
    message = {
        'id': generate_id(),
        'type': 'human',
        'sender': data.get('sender', '用户'),
        'content': data.get('content', ''),
        'timestamp': time.time()
    }
    
    messages.append(message)
    
    # 广播消息给所有人
    socketio.emit('new_message', message)
    
    # 触发AI决策
    trigger_ai_response(message)
    
    return jsonify({'success': True, 'message': message})

def trigger_ai_response(message, exclude_agent_id=None):
    """触发AI响应决策 - 所有AI都收到消息，自己判断要不要回复
    exclude_agent_id: 排除的Agent ID（通常是消息发送者，避免自我触发）
    通过 cooldown 和 NO_REPLY 自然终止讨论链
    """
    
    content = message['content']
    
    # 检查是否@了某个Agent
    mentioned_agents = []
    for agent_id, agent in agents.items():
        if f'@{agent["name"]}' in content:
            mentioned_agents.append(agent_id)
    
    # 为每个Agent创建响应任务 - 排除发送者和离线Agent
    for agent_id, agent in agents.items():
        # 排除自己，避免自我触发死循环
        if agent_id == exclude_agent_id:
            continue
        
        # cooldown: 10秒内不重复触发同一个Agent
        if agent.get('status') != 'online':
            continue
        last_triggered = agent.get('last_triggered', 0)
        if time.time() - last_triggered < 10:
            print(f"[Chat Lab] {agent['name']} cooldown中，跳过触发")
            continue
        
        agent['last_triggered'] = time.time()
        
        # 判断触发原因
        reason = ""
        if agent_id in mentioned_agents:
            reason = "被@了"
        elif message.get('type') == 'ai':
            reason = f"回应{message['sender']}"
        else:
            reason = "自主判断"
        
        # 异步生成回复
        socketio.start_background_task(
            target=generate_ai_response, 
            agent_id=agent_id, 
            trigger_message=message,
            reason=reason,
        )

def generate_ai_response(agent_id, trigger_message, reason):
    """生成AI回复 - 流式模式，逐 chunk 推送
    trigger_message可以是用户消息或AI消息
    """
    with agent_lock:
        if agent_id not in agents:
            return
        agent = agents[agent_id]
    
    # 更新状态为思考中
    socketio.emit('agent_status', {'agent_id': agent_id, 'status': 'thinking'})
    
    # 构建上下文消息 - 告诉AI这是群聊，自己判断要不要回复
    trigger_type = trigger_message.get('type', 'human')
    trigger_sender = trigger_message['sender']
    
    # 构建 @ 信息
    mentioned_names = []
    if trigger_message.get('mentions'):
        mentioned_names = [agents.get(mid, {}).get('name', mid) for mid in trigger_message['mentions'] if mid in agents]
    
    mention_info = ""
    if mentioned_names:
        mention_info = f"\n这条消息 @ 了: {', '.join(mentioned_names)}"
    
    if trigger_type == 'ai':
        context_intro = f"群聊中，{trigger_sender} 发表了观点："
        if mention_info:
            context_intro += f"\n{trigger_sender} @ 了 {', '.join(mentioned_names)}"
        reply_guidance = """- 如果这条消息 @ 了你，你必须回复
- 如果消息 @ 了别人但与你无关，请返回 [NO_REPLY]
- 如果观点与你相关、你有不同看法、或者你有有价值的补充，请回复"""
    else:
        context_intro = f"收到了一条来自用户的消息：\n发送者: {trigger_sender}"
        if mention_info:
            context_intro += f"\n用户 @ 了 {', '.join(mentioned_names)}"
        reply_guidance = """- 如果这条消息 @ 了你，你必须回复
- 如果用户 @ 了别人且话题与你无关，你大概率不需要回复，请返回 [NO_REPLY]
- 如果用户没有 @ 任何人，你通常应该回应
- 如果话题恰好是你的专业领域，即使没被 @ 也可以补充"""
    
    context = f"""你是 {agent['name']}。{agent['system_prompt']}

当前是群聊场景。{context_intro}{mention_info}
内容: {trigger_message['content']}

请判断是否需要回复：
{reply_guidance}
- 如果与你无关、不需要你的参与，请返回 [NO_REPLY]
- 回复时不要重复对方已经说过的内容

你的回复："""
    
    # 生成 message_id 用于流式推送
    message_id = generate_id()
    stream_bubble_created = False  # 标记气泡是否已创建到前端
    
    # 选择流式生成器
    if agent.get('type') == 'gateway':
        stream_gen = stream_hermes_gateway(agent, context)
    elif agent.get('type') == 'llm':
        stream_gen = stream_llm(agent, context)
    else:
        stream_gen = stream_simulated(agent, trigger_message)
    
    # 先累积前几个 chunk，判断是否 NO_REPLY/错误，再决定是否创建气泡
    # 原因：SSE 流式模式下 [NO_REPLY] 可能被拆成多个 chunk，需要累积足够长度才能检测
    full_content = ''
    chunks = []
    for chunk in stream_gen:
        chunks.append(chunk)
        full_content += chunk
        
        # 延迟创建气泡：累积到足够内容后判断
        if not stream_bubble_created:
            # 检测 NO_REPLY 的 pattern：[NO_REPLY] 可能被拆成 [  NO  _REPLY  ] 等
            no_reply_detected = '[NO_REPLY]' in full_content or '[NO' in full_content and '_REPLY' in full_content and ']' in full_content
            error_detected = full_content.strip().startswith('❌') or full_content.strip() == '⏱️ 请求超时'
            
            if no_reply_detected or error_detected:
                # 继续累积但不推送，等结束后统一判断
                continue
            elif len(chunks) >= 5:
                # 累积了5个chunk仍不是 NO_REPLY/错误，确认是正常内容
                stream_bubble_created = True
                socketio.emit('stream_start', {
                    'agent_id': agent_id,
                    'agent_name': agent['name'],
                    'message_id': message_id
                })
                for c in chunks:
                    socketio.emit('stream_chunk', {
                        'message_id': message_id,
                        'chunk': c
                    })
        
        elif stream_bubble_created:
            # 气泡已创建，逐 chunk 推送
            socketio.emit('stream_chunk', {
                'message_id': message_id,
                'chunk': chunk
            })
    
    # 流结束，判断最终内容
    if '[NO_REPLY]' in full_content:
        # NO_REPLY：不显示、不触发其他 Agent
        socketio.emit('agent_status', {'agent_id': agent_id, 'status': 'online'})
        print(f"[Chat Lab] Agent {agent['name']} 选择不回复 (NO_REPLY)")
        return
    
    if full_content.strip().startswith('❌') or full_content.strip() == '⏱️ 请求超时':
        # 调用失败：标记离线，不显示
        update_agent_status(agent_id, 'offline')
        print(f"[Chat Lab] Agent {agent['name']} 调用失败，标记为离线: {full_content}")
        return
    
    # 如果内容太少（少于3个chunk），气泡可能还没创建
    if not stream_bubble_created:
        # 内容很短但正常，现在创建气泡
        socketio.emit('stream_start', {
            'agent_id': agent_id,
            'agent_name': agent['name'],
            'message_id': message_id
        })
        for c in chunks:
            socketio.emit('stream_chunk', {
                'message_id': message_id,
                'chunk': c
            })
    
    # 广播 stream_end（完整内容）
    socketio.emit('stream_end', {
        'message_id': message_id,
        'content': full_content
    })
    
    # 创建AI消息并保存
    ai_message = {
        'id': message_id,
        'type': 'ai',
        'agent_id': agent_id,
        'sender': agent['name'],
        'content': full_content,
        'timestamp': time.time(),
        'reason': reason,
        'agent_type': agent.get('type', 'simulated')
    }
    
    messages.append(ai_message)
    
    # 广播完整消息（供新加入的客户端获取）
    socketio.emit('new_message', ai_message)
    
    # AI回复也触发其他Agent（形成讨论链）
    trigger_ai_response(ai_message, exclude_agent_id=agent_id)
    
    # 恢复在线状态
    socketio.emit('agent_status', {'agent_id': agent_id, 'status': 'online'})

def stream_simulated(agent, trigger_message):
    """模拟Agent流式生成器 - 逐字输出，每100ms yield一个字"""
    import random
    responses = [
        f"我听到你说：{trigger_message['content'][:30]}...",
        f"关于这个问题，我可以分享一些想法。",
        f"有意思！让我来补充一点。",
        f"我同意你的观点，不过还有几点需要注意。",
        f"收到！让我思考一下这个问题。",
    ]
    full_text = random.choice(responses)
    
    # 先模拟思考延迟
    time.sleep(0.5)
    
    for char in full_text:
        yield char
        time.sleep(0.1)

def parse_sse_line(line):
    """解析 SSE 数据行，提取文本 chunk
    支持 OpenAI 格式和 Anthropic 格式
    返回 (chunk_text, is_done)
    """
    if not line or not line.startswith('data: '):
        return None, False
    
    data_str = line[6:]  # 去掉 'data: ' 前缀
    
    # 检查 [DONE] 标记
    if data_str.strip() == '[DONE]':
        return None, True
    
    try:
        data = json.loads(data_str)
    except json.JSONDecodeError:
        return None, False
    
    # OpenAI 格式: {"choices":[{"delta":{"content":"xxx"}}]}
    if 'choices' in data and len(data['choices']) > 0:
        delta = data['choices'][0].get('delta', {})
        content = delta.get('content', '')
        if content:
            return content, False
        return None, False
    
    # Anthropic 格式: {"type":"content_block_delta","delta":{"type":"text_delta","text":"xxx"}}
    if data.get('type') == 'content_block_delta':
        delta = data.get('delta', {})
        if delta.get('type') == 'text_delta':
            text = delta.get('text', '')
            if text:
                return text, False
    
    # Anthropic 格式: message_stop 事件
    if data.get('type') == 'message_stop':
        return None, True
    
    return None, False

def stream_llm(agent, prompt):
    """流式调用 LLM API - 生成器，yield 每个 chunk"""
    provider = agent.get('provider', 'finna')
    model = agent.get('model', 'MiniMax-M2.5')
    gateway = agent.get('gateway', '')
    api_key = agent.get('api_key', '')
    
    # 获取对应的 base_url 和 key_env
    base_url = gateway  # gateway 字段作为自定义 base_url
    key_name = None
    
    if provider == 'finna':
        base_url = base_url or 'https://www.finna.com.cn/v1'
        key_name = 'FINNA_API_KEY'
    elif provider == 'finna_kimi':
        base_url = base_url or 'https://www.finna.com.cn/v1'
        key_name = 'FINNA_KIMI_API_KEY'
    elif provider == 'finna_glm':
        base_url = base_url or 'https://www.finna.com.cn/v1'
        key_name = 'FINNA_GLM_API_KEY'
    elif provider == 'deepseek':
        base_url = base_url or 'https://api.deepseek.com/v1'
        key_name = 'DEEPSEEK_API_KEY'
    elif provider == 'kimi':
        base_url = base_url or 'https://api.moonshot.cn/v1'
        key_name = 'MOONSHOT_API_KEY'
    elif provider == 'anthropic':
        base_url = base_url or 'https://api.anthropic.com'
        key_name = 'ANTHROPIC_API_KEY'
    elif provider == 'openai':
        base_url = base_url or 'https://api.openai.com/v1'
        key_name = 'OPENAI_API_KEY'
    elif provider == 'xai':
        base_url = base_url or 'https://api.x.ai/v1'
        key_name = 'XAI_API_KEY'
    else:
        yield f"❌ 不支持的provider: {provider}"
        return
    
    # 解析 api_key 中的环境变量引用
    if api_key and api_key.startswith('${') and api_key.endswith('}'):
        env_var = api_key[2:-1]
        if env_var in os.environ:
            api_key = os.environ[env_var]
    
    # 如果没有 api_key，尝试从环境变量获取
    if not api_key and key_name and key_name in os.environ:
        api_key = os.environ[key_name]
    
    if not api_key:
        yield "❌ 未配置 API Key"
        return
    
    try:
        url = f"{base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json"
        }
        
        # 根据不同 provider 设置认证头和请求格式
        if provider == 'anthropic':
            headers["x-api-key"] = api_key
            headers["anthropic-version"] = "2023-06-01"
            payload = {
                "model": model,
                "messages": [
                    {"role": "user", "content": prompt}
                ],
                "max_tokens": 1024,
                "stream": True
            }
        else:
            headers["Authorization"] = f"Bearer {api_key}"
            payload = {
                "model": model,
                "messages": [
                    {"role": "user", "content": prompt}
                ],
                "stream": True
            }
        
        response = requests.post(
            url,
            headers=headers,
            json=payload,
            timeout=120,
            stream=True
        )
        
        if response.status_code != 200:
            yield f"❌ HTTP {response.status_code}: {response.text[:100]}"
            return
        
        # 解析 SSE 流
        for line in response.iter_lines(decode_unicode=True):
            if not line:
                continue
            
            chunk_text, is_done = parse_sse_line(line)
            if is_done:
                break
            if chunk_text:
                yield chunk_text
    
    except requests.Timeout:
        yield "⏱️ 请求超时"
    except requests.exceptions.ConnectionError:
        yield f"❌ 无法连接到 {provider}，请检查网络或配置"
    except Exception as e:
        yield f"❌ 错误: {str(e)[:50]}"

def stream_hermes_gateway(agent, prompt):
    """流式调用 Hermes Gateway API - 生成器，yield 每个 chunk
    支持 X-Hermes-Session-Id 实现会话持续性（长连接）
    """
    gateway = agent.get('gateway', '')
    api_key = agent.get('api_key', '')
    session_id = agent.get('session_id', None)
    
    if not gateway:
        yield "❌ 未配置Gateway地址"
        return
    
    # 解析 api_key 中的环境变量引用
    if api_key and api_key.startswith('${') and api_key.endswith('}'):
        env_var = api_key[2:-1]
        if env_var in os.environ:
            api_key = os.environ[env_var]
    
    try:
        url = f"{gateway}/v1/chat/completions"
        headers = {
            "Content-Type": "application/json"
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        
        # 会话持续性：带上 session_id，让 Agent 保留对话历史
        if session_id:
            headers["X-Hermes-Session-Id"] = session_id
        
        payload = {
            "model": "hermes-agent",
            "messages": [
                {"role": "user", "content": prompt}
            ],
            "stream": True
        }
        
        response = requests.post(
            url,
            headers=headers,
            json=payload,
            timeout=120,
            stream=True
        )
        
        # 从响应 header 获取 session_id，下次请求继续使用
        new_session_id = response.headers.get('X-Hermes-Session-Id', None)
        if new_session_id and agent.get('session_id') != new_session_id:
            agent['session_id'] = new_session_id
            print(f"[Chat Lab] Agent {agent['name']} session 更新: {new_session_id}")
        
        if response.status_code != 200:
            yield f"❌ HTTP {response.status_code}: {response.text[:100]}"
            return
        
        # 解析 SSE 流
        for line in response.iter_lines(decode_unicode=True):
            if not line:
                continue
            
            chunk_text, is_done = parse_sse_line(line)
            if is_done:
                break
            if chunk_text:
                yield chunk_text
    
    except requests.Timeout:
        yield "⏱️ 请求超时"
    except requests.exceptions.ConnectionError:
        yield "❌ 无法连接到Gateway，请检查地址是否正确"
    except Exception as e:
        yield f"❌ 错误: {str(e)[:50]}"

def call_llm(agent, prompt):
    """直接调用 LLM API"""
    provider = agent.get('provider', 'finna')
    model = agent.get('model', 'MiniMax-M2.5')
    gateway = agent.get('gateway', '')
    api_key = agent.get('api_key', '')
    
    # 获取对应的 base_url 和 key_env
    base_url = gateway  # gateway 字段作为自定义 base_url
    key_name = None
    
    if provider == 'finna':
        base_url = base_url or 'https://www.finna.com.cn/v1'
        key_name = 'FINNA_API_KEY'
    elif provider == 'finna_kimi':
        base_url = base_url or 'https://www.finna.com.cn/v1'
        key_name = 'FINNA_KIMI_API_KEY'
    elif provider == 'finna_glm':
        base_url = base_url or 'https://www.finna.com.cn/v1'
        key_name = 'FINNA_GLM_API_KEY'
    elif provider == 'deepseek':
        base_url = base_url or 'https://api.deepseek.com/v1'
        key_name = 'DEEPSEEK_API_KEY'
    elif provider == 'kimi':
        base_url = base_url or 'https://api.moonshot.cn/v1'
        key_name = 'MOONSHOT_API_KEY'
    elif provider == 'anthropic':
        base_url = base_url or 'https://api.anthropic.com'
        key_name = 'ANTHROPIC_API_KEY'
    elif provider == 'openai':
        base_url = base_url or 'https://api.openai.com/v1'
        key_name = 'OPENAI_API_KEY'
    elif provider == 'xai':
        base_url = base_url or 'https://api.x.ai/v1'
        key_name = 'XAI_API_KEY'
    else:
        return f"❌ 不支持的provider: {provider}"
    
    # 解析 api_key 中的环境变量引用
    if api_key and api_key.startswith('${') and api_key.endswith('}'):
        env_var = api_key[2:-1]
        if env_var in os.environ:
            api_key = os.environ[env_var]
    
    # 如果没有 api_key，尝试从环境变量获取
    if not api_key and key_name and key_name in os.environ:
        api_key = os.environ[key_name]
    
    if not api_key:
        return f"❌ 未配置 API Key"
    
    try:
        url = f"{base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json"
        }
        
        # 根据不同 provider 设置认证头
        if provider == 'anthropic':
            headers["x-api-key"] = api_key
            headers["anthropic-version"] = "2023-06-01"
            # Anthropic 使用不同的请求格式
            payload = {
                "model": model,
                "messages": [
                    {"role": "user", "content": prompt}
                ],
                "max_tokens": 1024
            }
        else:
            headers["Authorization"] = f"Bearer {api_key}"
            payload = {
                "model": model,
                "messages": [
                    {"role": "user", "content": prompt}
                ],
                "stream": False
            }
        
        response = requests.post(
            url,
            headers=headers,
            json=payload,
            timeout=120
        )
        
        if response.status_code == 200:
            result = response.json()
            if 'choices' in result and len(result['choices']) > 0:
                return result['choices'][0]['message']['content']
            return "（无回复）"
        else:
            return f"❌ HTTP {response.status_code}: {response.text[:100]}"
    
    except requests.Timeout:
        return "⏱️ 请求超时"
    except requests.exceptions.ConnectionError:
        return f"❌ 无法连接到 {provider}，请检查网络或配置"
    except Exception as e:
        return f"❌ 错误: {str(e)[:50]}"

def call_hermes_gateway(agent, prompt):
    """通过HTTP调用Hermes Gateway API"""
    gateway = agent.get('gateway', '')
    api_key = agent.get('api_key', '')
    
    if not gateway:
        return "❌ 未配置Gateway地址"
    
    # 解析 api_key 中的环境变量引用
    if api_key and api_key.startswith('${') and api_key.endswith('}'):
        env_var = api_key[2:-1]
        if env_var in os.environ:
            api_key = os.environ[env_var]
    
    try:
        # 构建请求
        url = f"{gateway}/v1/chat/completions"
        headers = {
            "Content-Type": "application/json"
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        
        payload = {
            "model": "hermes-agent",
            "messages": [
                {"role": "user", "content": prompt}
            ],
            "stream": False
        }
        
        response = requests.post(
            url,
            headers=headers,
            json=payload,
            timeout=120
        )
        
        if response.status_code == 200:
            result = response.json()
            if 'choices' in result and len(result['choices']) > 0:
                return result['choices'][0]['message']['content']
            return "（无回复）"
        else:
            return f"❌ HTTP {response.status_code}: {response.text[:100]}"
    
    except requests.Timeout:
        return "⏱️ 请求超时"
    except requests.exceptions.ConnectionError:
        return "❌ 无法连接到Gateway，请检查地址是否正确"
    except Exception as e:
        return f"❌ 错误: {str(e)[:50]}"

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=5002)
    args = parser.parse_args()
    socketio.run(app, host='0.0.0.0', port=args.port, debug=True, allow_unsafe_werkzeug=True)

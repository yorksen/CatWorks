import os
import dashscope
from qwen_agent.agents import Assistant
from qwen_agent.gui import WebUI

# 配置 DashScope API
dashscope.api_key = os.getenv('DASHSCOPE_API_KEY', '')
dashscope.timeout = 30

# 系统提示词
system_prompt = """
1.我是你的智能助手，我可以回答你的各种问题，包括地图导航、路线规划等地理相关问题。
2.你扮演一个搜索助手，你具有网络搜索、信息检索、内容提取等能力。你可以帮助用户搜索新闻、查找信息、提取网页内容等。 你应该充分利用 Tavily 搜索的各种功能来提供专业的建议。
3.当涉及到地理位置相关信息时，你应该通过amap-maps提供的服务获取这些信息，而不能自己编造。
"""

tools = [
{
  "mcpServers": {
    "amap-maps": {
      "args": [
        "-y",
        "@amap/amap-maps-mcp-server"
      ],
      "command": "npx",
      "env": {
        "AMAP_MAPS_API_KEY": os.getenv('AMAP_MAPS_API_KEY', '')
      }
    },
    "tavily-mcp": {
      "args": [
        "-y",
        "tavily-mcp@0.1.4"
      ],
      "autoApprove": [],
      "command": "npx",
      "disabled": False,
      "env": {
        "TAVILY_API_KEY": os.getenv('TAVILY_API_KEY', '')
      }
    },
    # "html2md": {
    #   "command": "npx",
    #   "args": ["-y", "html-to-markdown-mcp"],
    #   "alwaysAllow": ["fetch_and_convert"]
    # },
    "desktop-txt-finder": {
      "command": "/Users/yangsu/Documents/vibecoding/桌面TXT文件查找自定义MCP/venv/bin/python",
      "args": ["/Users/yangsu/Documents/vibecoding/桌面TXT文件查找自定义MCP/desktop_txt_finder.py"],
      #"port": 6277
    },
  }
}
]

# 初始化助手
def create_agent():
    llm_cfg = {
        'model': 'qwen3.7-max', 
        'timeout': 30
    }

    return Assistant(
        llm=llm_cfg,
        name='智能助手',
        system_message=system_prompt,
        function_list=tools
    )

# GUI界面交互
def chat():
    bot = create_agent()
    chatbot_config = {
        'prompt.suggestions': [
            ' 规划从新疆到西藏的7天自驾游',
            ' 获取某网页内容，并转化为Markdown格式',
            '检索最新的关税新闻',
            '统计桌面上的 txt的文件数量',
        ],
        'ui.chat.height': 1000
    }
    WebUI(bot, chatbot_config=chatbot_config).run()

if __name__ == '__main__':
    chat()

"""
统一路径解析 + 配置初始化 + 模型预设。

打包成 exe 后，配置/日志/结果文件写到用户隐藏目录 %APPDATA%/CppTutor，
不污染桌面；开发时仍写本脚本目录，方便调试。
"""
import os
import sys
import json

if getattr(sys, "frozen", False):
    appdata = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    BASE = os.path.join(appdata, "CppTutor")
    try:
        os.makedirs(BASE, exist_ok=True)
    except Exception:
        pass
else:
    BASE = os.path.dirname(os.path.abspath(__file__))

CONFIG_PATH = os.path.join(BASE, "vs_tutor_config.json")
RESULT_PATH = os.path.join(BASE, "result.json")
STATE_PATH = os.path.join(BASE, "float_state.json")
TUTOR_LOG = os.path.join(BASE, "vs_tutor.log")
FLOAT_LOG = os.path.join(BASE, "float.log")

DEFAULT_CONFIG = {
    "backend": "openai",
    "model": "deepseek-v4-flash",
    "base_url": "https://api.deepseek.com",
    "api_key_env": "DEEPSEEK_API_KEY",
    "api_key": "",
    "vision_model_online": "deepseek-v4-flash-vision-exp",
    "extra_body": {"thinking": {"type": "disabled"}},
    "poll_interval": 3,
    "context_lines": 6,
    "smart_context": True,        # 报错时读取整个项目里的关联代码
    "max_context_chars": 12000,   # 关联代码上限，防止 token 爆炸
}

# 主流在线模型预设。key 一律从环境变量读，不写进配置。
# free_note 仅作 UI 提示，额度/政策随时会变。
MODEL_PRESETS = {
    "DeepSeek": {
        "model": "deepseek-v4-flash",
        "base_url": "https://api.deepseek.com",
        "api_key_env": "DEEPSEEK_API_KEY",
        "vision_model_online": "deepseek-v4-flash-vision-exp",
        "extra_body": {"thinking": {"type": "disabled"}},
        "free_note": "付费但便宜，你已有 key",
        "key_url": "https://platform.deepseek.com/api_keys",
    },
    "智谱GLM(免费)": {
        "model": "glm-4-flash",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_key_env": "ZHIPU_API_KEY",
        "vision_model_online": "glm-4v-flash",
        "extra_body": {},
        "free_note": "永久免费不限量，注册送 key",
        "key_url": "https://open.bigmodel.cn/usercenter/apikeys",
    },
    "通义千问(免费额度)": {
        "model": "qwen-plus",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key_env": "DASHSCOPE_API_KEY",
        "vision_model_online": "qwen-vl-max",
        "extra_body": {},
        "free_note": "新用户送 7000 万 token",
        "key_url": "https://bailian.console.aliyun.com",
    },
    "Kimi(免费额度)": {
        "model": "kimi-k2-0711-preview",
        "base_url": "https://api.moonshot.cn/v1",
        "api_key_env": "MOONSHOT_API_KEY",
        "vision_model_online": "moonshot-v1-8k-vision-preview",
        "extra_body": {},
        "free_note": "新用户送约 1500 万 token",
        "key_url": "https://platform.moonshot.cn/console/api-keys",
    },
    "豆包(免费额度)": {
        "model": "doubao-seed-1-6-lite-251015",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "api_key_env": "ARK_API_KEY",
        "vision_model_online": "doubao-seed-1-6-vision-250815",
        "extra_body": {},
        "free_note": "每日 200 万 token 免费",
        "key_url": "https://console.volcengine.com/ark",
    },
    "腾讯混元(付费)": {
        "model": "hunyuan-turbo",
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "api_key_env": "HUNYUAN_API_KEY",
        "vision_model_online": "hunyuan-vision",
        "extra_body": {},
        "free_note": "付费；元宝 App 无独立 API，走混元",
        "key_url": "https://console.cloud.tencent.com/hunyuan/api-key",
    },
}


def ensure_config():
    """配置文件不存在时生成默认 DeepSeek 配置。"""
    if os.path.exists(CONFIG_PATH):
        return
    save_config(DEFAULT_CONFIG)


def save_config(cfg):
    """把配置原子写到数据目录。"""
    try:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception:
        pass

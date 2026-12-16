"""只在加载插件入口时替换 AstrBot，存储、服务和文字渲染使用真实代码。"""
import logging
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch


class Star:
    def __init__(self, context):
        self.context = context


class Plain:
    def __init__(self, text):
        self.text = text


class At:
    def __init__(self, qq):
        self.qq = qq


def record_regex(pattern):
    def decorate(fn):
        fn.command_pattern = pattern
        return fn
    return decorate


def load_main():
    root = Path(__file__).resolve().parents[1]
    astrbot = ModuleType("astrbot")
    api = astrbot.api = ModuleType("astrbot.api")
    api.message_components = SimpleNamespace(Plain=Plain, At=At)
    api.AstrBotConfig = dict
    api.logger = logging.getLogger("astrbot.test")
    api.event = SimpleNamespace(AstrMessageEvent=object, MessageChain=SimpleNamespace,
                                filter=SimpleNamespace(regex=record_regex))
    api.star = SimpleNamespace(Context=object, Star=Star, StarTools=SimpleNamespace())
    modules = {
        "astrbot": astrbot, "astrbot.api": api, "astrbot.api.event": api.event,
        "astrbot.api.star": api.star, "astrbot.api.message_components": api.message_components,
    }
    with patch.dict(sys.modules, modules), patch.object(sys, "path", [str(root.parent), *sys.path]):
        return import_module(f"{root.name}.main")

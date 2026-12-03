# -*- coding: utf-8 -*-
# AI OCR API Implementation with Multi-Provider Support

import json
import base64
import time
import re
import threading
import concurrent.futures
from io import BytesIO
from PIL import Image
import urllib.request
import urllib.parse
import urllib.error
import os
import importlib.util
import sys
import types

def remove_image_tags(text):
    """移除文本中的所有HTML标签"""
    if not text:
        return text
    pattern = r'<[^>]+>'
    return re.sub(pattern, '', text)

def remove_hash_symbol(text):
    """移除文本中的#符号（用于统一清理OCR结果显示）"""
    if not isinstance(text, str):
        return text
    return text.replace("#", "")

def strip_thinking_content(content):
    """移除模型返回的思维链内容（如 </think>、<thought>...</thought> 等）。

    推理模型（如 MiniCPM-V 4.6、DeepSeek-R1、QwQ、Qwen3 等）会在最终回答前
    输出思维链，需去除以免污染 OCR 结果。

    支持处理以下情况：
    - 成对标签：<tag>...</tag>（删除整块）
    - 仅有闭标签：...</tag>（删除闭标签及之前内容，保留之后内容）
    - 仅有开标签：<tag>...（删除开标签及之后内容）
    """
    if not isinstance(content, str) or not content:
        return content

    # 处理常见思维链标签
    for tag in ("think", "reasoning", "thought", "reflection"):
        # 1. 成对标签：删除整块思维链内容 <tag>...</tag>
        content = re.sub(
            rf"<{tag}>.*?</{tag}>",
            "",
            content,
            flags=re.DOTALL | re.IGNORECASE
        )
        # 2. 处理未闭合情况
        open_match = re.search(rf"<{tag}>", content, re.IGNORECASE)
        close_match = re.search(rf"</{tag}>", content, re.IGNORECASE)
        if open_match and not close_match:
            # 仅有开标签：删除开标签及之后所有内容
            content = content[:open_match.start()]
        elif close_match and not open_match:
            # 仅有闭标签：删除闭标签及之前所有内容
            content = content[close_match.end():]

    return content.strip()

# 令牌桶速率限制器（线程安全）
class TokenBucket:
    """令牌桶限速器：按固定速率补充令牌，桶容量有上限。

    用于控制"单位时间内"的 API 请求总数，主动避免触发服务商 429 限流。
    支持短时突发（桶内积攒的令牌），同时严格保证长期平均速率不超过设定值。
    """

    def __init__(self, rate_per_minute, burst=None):
        """
        :param rate_per_minute: 每分钟令牌补充速率（即每分钟最大请求数）
        :param burst: 桶容量（允许的突发请求数），默认等于速率（约1秒的突发量）
        """
        self.rate_per_minute = max(1, int(rate_per_minute))
        self.capacity = max(1, int(burst)) if burst else self.rate_per_minute
        self.tokens = float(self.capacity)  # 初始满桶，允许开局快速识别
        self.rate_per_sec = self.rate_per_minute / 60.0
        self.last_refill = time.time()
        self.lock = threading.Lock()

    def _refill(self):
        """按经过的时间补充令牌"""
        now = time.time()
        elapsed = now - self.last_refill
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate_per_sec)
        self.last_refill = now

    def acquire(self, timeout=None):
        """获取一个令牌；桶空时阻塞等待，直至有令牌可用（或超时抛出异常）"""
        deadline = (time.time() + timeout) if timeout else None
        while True:
            with self.lock:
                self._refill()
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return True
                # 计算还需等待时间
                wait = (1.0 - self.tokens) / self.rate_per_sec
            if deadline is not None and time.time() + wait > deadline:
                raise Exception(f"速率限制等待超时（{timeout}s内未获得请求令牌）")
            time.sleep(min(wait, 0.1))


# Provider基类
class BaseProvider:
    """AI OCR服务提供商基类"""

    @staticmethod
    def _split_api_keys(api_key):
        """解析API密钥字段：支持用逗号/分号/换行分隔多个密钥（密钥池）。

        单个密钥时返回单元素列表；分隔符解析遵循"明文口令不允许独立成字段"原则，
        只按用户显式填入的分隔符切分。空字符串不参与轮询。
        """
        if not api_key:
            return []
        keys = re.split(r"[,;\n]", str(api_key))
        return [k.strip() for k in keys if k and k.strip()]

    def __init__(self, api_key, api_base=None, model=None, timeout=30, proxy_url=None):
        if api_key:
            self.api_keys = self._split_api_keys(api_key) or [api_key]
        else:
            self.api_keys = []
        self._key_index = 0
        self.api_key = self.api_keys[0] if self.api_keys else (api_key or "")
        self.api_base = api_base
        self.model = model
        self.timeout = timeout
        self.proxy_url = proxy_url

    def rotate_key(self):
        """轮询切换到下一个API密钥（多密钥池场景）。单密钥时无副作用。"""
        if len(self.api_keys) > 1:
            self._key_index = (self._key_index + 1) % len(self.api_keys)
            self.api_key = self.api_keys[self._key_index]
        return self.api_key

    def get_default_api_base(self):
        """获取默认API基础URL"""
        raise NotImplementedError
        
    def get_default_model(self):
        """获取默认模型"""
        raise NotImplementedError
        
    def build_headers(self):
        """构建请求头"""
        raise NotImplementedError
        
    def build_payload(self, image_base64, prompt):
        """构建请求载荷"""
        raise NotImplementedError
        
    def parse_response(self, response_text):
        """解析响应"""
        raise NotImplementedError

# OpenAI Provider
class OpenAIProvider(BaseProvider):
    """OpenAI服务提供商"""
    
    def get_default_api_base(self):
        return "https://api.openai.com/v1"
        
    def get_default_model(self):
        return "gpt-5-mini"
        
    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }
        
    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 4000
        }
        
    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except Exception as e:
            raise Exception(f"解析OpenAI响应失败: {str(e)}")

# Google Gemini Provider
class GeminiProvider(BaseProvider):
    def get_default_api_base(self):
        return "https://generativelanguage.googleapis.com/v1beta"
        
    def get_default_model(self):
        return ""
        
    def build_headers(self):
        return {
            "Content-Type": "application/json"
        }
        
    def build_payload(self, image_base64, prompt):
        return {
            "contents": [{
                "parts": [
                    {"text": prompt},
                    {
                        "inline_data": {
                            "mime_type": "image/jpeg",
                            "data": image_base64
                        }
                    }
                ]
            }]
        }
        
    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "candidates" in data and len(data["candidates"]) > 0:
                content = data["candidates"][0]["content"]["parts"][0]["text"]
                return content
            else:
                return None
        except Exception as e:
            raise Exception(f"解析Gemini响应失败: {str(e)}")

# 硅基流动 Provider
class SiliconFlowProvider(BaseProvider):
    """硅基流动服务提供商"""
    
    def get_default_api_base(self):
        return "https://api.siliconflow.cn/v1"
        
    def get_default_model(self):
        return ""
        
    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }
        
    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 4000,
        }
        
    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except Exception as e:
            raise Exception(f"解析硅基流动响应失败: {str(e)}")

# 阿里云百炼 Provider（使用 OpenAI 兼容模式，同步响应速度快）
class AlibabaProvider(BaseProvider):
    """阿里云百炼服务提供商 - 使用OpenAI兼容模式"""
    
    def get_default_api_base(self):
        return "https://dashscope.aliyuncs.com/compatible-mode/v1"
        
    def get_default_model(self):
        return "qwen-vl-plus"
        
    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }
        
    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 4000
        }
        
    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            return None
        except Exception as e:
            raise Exception(f"解析阿里云百炼响应失败: {str(e)}")

# 豆包 Provider
class DoubaoProvider(BaseProvider):
    """豆包服务提供商"""
    
    def get_default_api_base(self):
        return "https://ark.cn-beijing.volces.com/api/v3"
        
    def get_default_model(self):
        return ""
        
    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }
        
    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 6000,
            # 添加思考模式配置，默认禁用深度思考
            "thinking": {
                "type": "disabled"
            }
        }
        
    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except Exception as e:
            raise Exception(f"解析豆包响应失败: {str(e)}")

# OpenRouter Provider
class OpenRouterProvider(BaseProvider):
    def get_default_api_base(self):
        return "https://openrouter.ai/api/v1"
        
    def get_default_model(self):
        return ""
        
    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "HTTP-Referer": "https://github.com/hiroi-sora/Umi-OCR",
            "X-Title": "Umi-OCR AI Plugin"
        }
        
    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ]
        }
        
    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except Exception as e:
            raise Exception(f"解析OpenRouter响应失败: {str(e)}")

# xAI Grok Provider
class XAIProvider(BaseProvider):
    def get_default_api_base(self):
        return "https://api.x.ai/v1"
        
    def get_default_model(self):
        return ""
        
    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }
        
    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ]
        }
        
    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except Exception as e:
            raise Exception(f"解析xAI响应失败: {str(e)}")

# 智谱AI Provider
class ZhipuProvider(BaseProvider):
    """智谱AI服务提供商"""

    def get_default_api_base(self):
        return "https://open.bigmodel.cn/api/paas/v4"

    def get_default_model(self):
        return ""
        
    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }
        
    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 4000,
            "thinking": {
                "type": "disabled"
            }
        }
        
    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except Exception as e:
            raise Exception(f"解析智谱AI响应失败: {str(e)}")

class GLMOCRProvider(BaseProvider):
    """GLM-OCR服务提供商"""

    def get_default_api_base(self):
        return "https://open.bigmodel.cn/api/paas/v4"

    def get_default_model(self):
        return "glm-ocr"

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

    def build_payload(self, image_base64, prompt):
        mime = self._guess_mime_from_base64(image_base64)
        return {
            "model": self.model or self.get_default_model(),
            "file": f"data:{mime};base64,{image_base64}"
        }

    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
        except Exception as e:
            raise Exception(f"解析GLM-OCR响应失败: {str(e)}")

        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            msg = data["error"].get("message") or data["error"].get("msg") or data["error"]
            raise Exception(f"API返回错误: {msg}")

        mode = getattr(self, "_glm_ocr_output_format", "text_only")

        if isinstance(data, dict) and "layout_details" in data:
            if mode == "text_only":
                md = data.get("md_results")
                if isinstance(md, str) and md.strip():
                    return md
            texts = self._parse_layout_details(data)
            return json.dumps({"texts": texts}, ensure_ascii=False)

        if isinstance(data, dict) and "words_result" in data:
            words = data.get("words_result", [])
            if mode == "text_only":
                lines = [w.get("words", "") for w in words if isinstance(w, dict)]
                return "\n".join([l for l in lines if l])
            texts = []
            for w in words:
                if not isinstance(w, dict):
                    continue
                loc = w.get("location") or {}
                left = float(loc.get("left", 0))
                top = float(loc.get("top", 0))
                width = float(loc.get("width", 0))
                height = float(loc.get("height", 0))
                box = [
                    [left, top],
                    [left + width, top],
                    [left + width, top + height],
                    [left, top + height],
                ]
                prob = w.get("probability") if isinstance(w.get("probability"), dict) else {}
                score = float(prob.get("average", 1.0)) if isinstance(prob, dict) else 1.0
                texts.append({
                    "text": w.get("words", ""),
                    "box": box,
                    "score": score
                })
            return json.dumps({"texts": texts}, ensure_ascii=False)

        if isinstance(data, dict) and "md_results" in data:
            md = data.get("md_results")
            if isinstance(md, str):
                return md

        return response_text

    def _guess_mime_from_base64(self, image_base64):
        try:
            b = base64.b64decode(image_base64, validate=False)
            if b[:3] == b"\xFF\xD8\xFF":
                return "image/jpeg"
            if b[:8] == b"\x89PNG\r\n\x1a\n":
                return "image/png"
            if b[:6] in (b"GIF87a", b"GIF89a"):
                return "image/gif"
            if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
                return "image/webp"
        except Exception:
            pass
        return "image/jpeg"

    def _parse_layout_details(self, data):
        texts = []
        page_sizes = []
        if isinstance(data.get("data_info"), dict):
            pages = data["data_info"].get("pages")
            if isinstance(pages, list):
                for p in pages:
                    if isinstance(p, dict):
                        page_sizes.append((p.get("width"), p.get("height")))
        layout_pages = data.get("layout_details")
        if not isinstance(layout_pages, list):
            return texts
        for page_index, blocks in enumerate(layout_pages):
            if not isinstance(blocks, list):
                continue
            page_w, page_h = (None, None)
            if page_index < len(page_sizes):
                page_w, page_h = page_sizes[page_index]
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                bbox = block.get("bbox_2d") or block.get("bbox") or block.get("box") or block.get("rect")
                text = block.get("content") or block.get("text") or ""
                if not bbox:
                    continue
                box = self._bbox_to_polygon(bbox, page_w, page_h)
                if not box:
                    continue
                score = block.get("score", 1.0)
                texts.append({"text": text, "box": box, "score": float(score) if score is not None else 1.0})
        return texts

    def _bbox_to_polygon(self, bbox, page_w, page_h):
        if isinstance(bbox, (list, tuple)) and len(bbox) == 4 and all(isinstance(v, (int, float)) for v in bbox):
            x1, y1, x2, y2 = bbox
            if 0 <= x1 <= 1 and 0 <= y1 <= 1 and 0 <= x2 <= 1 and 0 <= y2 <= 1 and page_w and page_h:
                x1, y1, x2, y2 = x1 * page_w, y1 * page_h, x2 * page_w, y2 * page_h
            return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]
        if isinstance(bbox, (list, tuple)) and len(bbox) >= 4 and all(isinstance(p, (list, tuple)) and len(p) >= 2 for p in bbox):
            pts = bbox[:4]
            return [[p[0], p[1]] for p in pts]
        return None

class MiMoProvider(BaseProvider):
    """小米MiMo服务提供商"""

    def get_default_api_base(self):
        return "https://api.xiaomimimo.com/v1"

    def get_default_model(self):
        return "mimo-v2.5"

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "api-key": self.api_key
        }

    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_completion_tokens": 4000
        }

    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "error" in data:
                error_msg = data["error"].get("message", str(data["error"]))
                raise Exception(f"API错误: {error_msg}")
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except json.JSONDecodeError:
            raise Exception(f"解析MiMo响应失败: 无效的JSON格式。响应内容: {response_text[:500]}")
        except Exception as e:
            if "API错误" in str(e) or "解析MiMo" in str(e):
                raise
            raise Exception(f"解析MiMo响应失败: {str(e)}")


# 新增：魔搭 Provider
class ModelScopeProvider(BaseProvider):
    """魔搭服务提供商"""

    def get_default_api_base(self):
        return "https://api-inference.modelscope.cn/v1"

    def get_default_model(self):
        return ""

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 6000,
            "thinking": {
                "type": "disabled"
            }
        }

    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except Exception as e:
            raise Exception(f"解析魔搭响应失败: {str(e)}")

# Ollama Provider (本地)
class OllamaProvider(BaseProvider):
    """Ollama本地服务提供商"""
    
    def get_default_api_base(self):
        return "http://localhost:11434/api"
        
    def get_default_model(self):
        return ""
        
    def build_headers(self):
        return {
            "Content-Type": "application/json"
        }
        
    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "prompt": prompt,
            "images": [image_base64],
            "stream": False
        }
        
    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "response" in data:
                content = data["response"]
                # 移除推理模型（如 MiniCPM-V 4.6、DeepSeek-R1、Qwen3 等）输出的思维链内容
                content = strip_thinking_content(content)
                return content
            else:
                return None
        except Exception as e:
            raise Exception(f"解析Ollama响应失败: {str(e)}")

# LM Studio Provider (本地)
class LMStudioProvider(BaseProvider):
    """LM Studio本地服务提供商"""
    
    def get_default_api_base(self):
        return "http://localhost:1234/v1"
        
    def get_default_model(self):
        return ""
        
    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}" if self.api_key else "Bearer not-needed"
        }
        
    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 4000
        }
        
    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except Exception as e:
            raise Exception(f"解析LM Studio响应失败: {str(e)}")


# Groq Provider
class GroqProvider(BaseProvider):
    """Groq服务提供商"""

    def get_default_api_base(self):
        return "https://api.groq.com/openai/v1"

    def get_default_model(self):
        # 1. 更换为支持图像的模型
        return "meta-llama/llama-4-scout-17b-16e-instruct"

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

    def build_payload(self, image_base64, prompt):
        # 2. 增加图像大小检查，符合Groq的4MB限制
        # base64编码后大小 = 原始二进制大小 * 1.333，因此原始大小上限为4MB / 1.333 ≈ 3MB
        max_base64_size = 4 * 1024 * 1024  # 4MB
        if len(image_base64) > max_base64_size:
            raise Exception("图像过大，Groq API要求base64编码图像不超过4MB")

        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_completion_tokens": 5000,
            "temperature": 0.2  # 3. 增加温度参数，提高稳定性
        }

    def parse_response(self, response_text):
        try:
            # 4. 增加响应内容检查
            if not response_text.strip():
                raise Exception("收到空响应")

            data = json.loads(response_text)

            # 5. 更详细的错误处理
            if "error" in data:
                raise Exception(f"API错误: {data['error'].get('message', str(data['error']))}")

            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except json.JSONDecodeError as e:
            # 6. 提供更详细的解析错误信息
            raise Exception(f"解析Groq响应失败: 无效的JSON格式。响应内容: {response_text[:100]}... 错误: {str(e)}")
        except Exception as e:
            raise Exception(f"解析Groq响应失败: {str(e)}")


# 腾讯混元 Provider
class HunyuanProvider(BaseProvider):
    """腾讯混元服务提供商 (OpenAI兼容协议)"""

    def get_default_api_base(self):
        return "https://tokenhub.tencentmaas.com/v1"

    def get_default_model(self):
        return "hy-vision-2.0-instruct"

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "stream": False,
            "temperature": 0.7,
            "max_tokens": 5000
        }

    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except Exception as e:
            raise Exception(f"解析腾讯混元响应失败: {str(e)}")


# Mistral Provider
class MistralProvider(BaseProvider):
    """Mistral AI服务提供商 (使用视觉模型)"""

    def get_default_api_base(self):
        return "https://api.mistral.ai/v1"

    def get_default_model(self):
        return "mistral-ocr-latest"  # 默认使用OCR模型（即mistral-ocr-4-0）

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

    def build_payload(self, image_base64, prompt):
        # 结构与OpenAI视觉模型完全兼容
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 6000,
            "stream": False  # 关键修复：明确禁用流式响应
        }

    def parse_response(self, response_text):
        # 响应格式与OpenAI视觉模型完全兼容
        # 增加健壮性：先检查响应是否为空
        if not response_text or not response_text.strip():
            raise Exception("解析Mistral响应失败: 服务器返回了空响应。")

        try:
            data = json.loads(response_text)
            if "choices" in data and len(data["choices"]) > 0:
                # 检查 content 是否为 None
                message = data["choices"][0].get("message", {})
                content = message.get("content")
                if content is not None:
                    return content
                else:
                    # 如果 content 为 null，则返回空结果而不是报错
                    return ""
            else:
                # 如果响应中没有 choices，检查是否有 error 字段
                if "error" in data:
                    error_msg = data["error"].get("message", str(data["error"]))
                    raise Exception(f"API返回错误: {error_msg}")
                return None
        except json.JSONDecodeError:
            # 关键调试优化：在JSON解析失败时，打印出服务器返回的原始内容（截取前500个字符）
            raise Exception(f"解析Mistral响应失败: 无效的JSON格式。服务器返回内容: {response_text[:500]}")
        except Exception as e:
            raise Exception(f"解析Mistral响应失败: {str(e)}")


# 书生AI Provider
"""书生AI服务提供商"""
class InternProvider(BaseProvider):
    """书生AI服务提供商"""

    def get_default_api_base(self):
        return "https://chat.intern-ai.org.cn/api/v1"

    def get_default_model(self):
        return "internvl3.5-241b-a28b"  # 默认使用多模态模型

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

    def build_payload(self, image_base64, prompt):
        payload = {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 6000,
            "stream": False,  # 禁用流式响应
            "thinking_mode": False
        }

        # 对于intern-s1和intern-s1-mini模型，添加thinking_mode参数
        model = self.model or self.get_default_model()
        if model in ["intern-s1", "intern-s1-mini"]:
            # 可以根据需要设置为True或False，这里默认禁用
            payload["thinking_mode"] = False

        return payload

    def parse_response(self, response_text):
        try:
            # 检查响应是否为空
            if not response_text or not response_text.strip():
                raise Exception("服务器返回了空响应")

            data = json.loads(response_text)

            # 检查是否有错误信息
            if "error" in data:
                error_msg = data["error"].get("message", str(data["error"]))
                raise Exception(f"API错误: {error_msg}")

            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except json.JSONDecodeError:
            raise Exception(f"解析书生AI响应失败: 无效的JSON格式。服务器返回内容: {response_text[:500]}")
        except Exception as e:
            raise Exception(f"解析书生AI响应失败: {str(e)}")


# Kimi (月之暗面) Provider
class KimiProvider(BaseProvider):
    """Kimi (月之暗面) 服务提供商 - OpenAI兼容API"""

    def get_default_api_base(self):
        return "https://api.moonshot.cn/v1"

    def get_default_model(self):
        return "kimi-k2.6"

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        },
                        {"type": "text", "text": prompt},
                    ]
                }
            ],
            "max_tokens": 4096
        }

    def parse_response(self, response_text):
        try:
            if not response_text or not response_text.strip():
                raise Exception("服务器返回了空响应")

            data = json.loads(response_text)

            if "error" in data:
                error_msg = data["error"].get("message", str(data["error"]))
                raise Exception(f"API错误: {error_msg}")

            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except json.JSONDecodeError:
            raise Exception(f"解析Kimi响应失败: 无效的JSON格式。服务器返回内容: {response_text[:500]}")
        except Exception as e:
            raise Exception(f"解析Kimi响应失败: {str(e)}")


# NVIDIA NIM Provider
class NvidiaNIMProvider(BaseProvider):
    """NVIDIA NIM服务提供商 - OpenAI兼容API，支持202异步轮询"""

    def get_default_api_base(self):
        return "https://integrate.api.nvidia.com/v1"

    def get_default_model(self):
        return "moonshotai/kimi-k2.6"

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "accept": "application/json",
        }

    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        },
                        {"type": "text", "text": prompt},
                    ]
                }
            ],
            "max_tokens": 16384,
            "temperature": 1,
            "top_p": 0.95,
            "stream": False,
        }

    def parse_response(self, response_text):
        try:
            if not response_text or not response_text.strip():
                raise Exception("服务器返回了空响应")

            data = json.loads(response_text)

            if "error" in data:
                error_msg = data["error"].get("message", str(data["error"]))
                raise Exception(f"API错误: {error_msg}")

            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except json.JSONDecodeError:
            raise Exception(f"解析NVIDIA NIM响应失败: 无效的JSON格式。服务器返回内容: {response_text[:500]}")
        except Exception as e:
            raise Exception(f"解析NVIDIA NIM响应失败: {str(e)}")


class MinerUProvider(BaseProvider):
    def get_default_api_base(self):
        return "https://mineru.net/api/v4"

    def get_default_model(self):
        return "vlm"

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }

    def build_payload(self, image_base64, prompt):
        return {
            "image_base64": image_base64,
            "prompt": prompt,
        }

    def parse_response(self, response_text):
        try:
            if not isinstance(response_text, str):
                response_text = str(response_text)
            s = response_text.strip()
            if not s:
                return None
            if not s.startswith("{") and not s.startswith("["):
                return s

            data = json.loads(s)
            md = None
            if isinstance(data, dict):
                if isinstance(data.get("data"), dict):
                    d = data["data"]
                    if isinstance(d.get("results"), list) and d["results"]:
                        first = d["results"][0]
                        if isinstance(first, dict):
                            md = first.get("md_content") or first.get("markdown") or first.get("content")
                if md is None and isinstance(data.get("results"), list) and data["results"]:
                    first = data["results"][0]
                    if isinstance(first, dict):
                        md = first.get("md_content") or first.get("markdown") or first.get("content")
                if md is None:
                    md = data.get("md_content") or data.get("markdown") or data.get("content")

            if not isinstance(md, str):
                md = response_text

            md = remove_image_tags(md)
            md = re.sub(r"!\[[^\]]*?\]\([^\)]*?\)", "", md)
            md = re.sub(r"\n{3,}", "\n\n", md).strip()
            return md
        except Exception as e:
            raise Exception(f"解析MinerU响应失败: {str(e)}")


# PaddleOCR Provider (在线 - 异步解析模式)
class PaddleProvider(BaseProvider):
    """PaddleOCR在线服务提供商 - 异步解析模式"""
    
    def get_default_api_base(self):
        return "https://paddleocr.aistudio-app.com"

    def get_default_model(self):
        return "PP-OCRv6"

    def build_headers(self):
        return {
            "Authorization": f"Bearer {self.api_key}",
        }
        
    def build_payload(self, image_base64, prompt):
        return {}

    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            
            if data.get("errorCode") != 0:
                raise Exception(f"PaddleOCR API错误: {data.get('errorMsg')}")
                
            result = data.get("result", {})
            if not result:
                 return f"API返回成功但result为空。原始响应: {response_text[:500]}"

            ocr_results = result.get("ocrResults", [])
            if not ocr_results:
                 return f"API返回成功但ocrResults为空。原始响应: {response_text[:500]}"
            
            all_text = []
            for res in ocr_results:
                pruned = res.get("prunedResult", {})
                texts = self._extract_texts_recursive(pruned)
                all_text.extend(texts)
                rec_texts = res.get("rec_texts", [])
                if isinstance(rec_texts, list):
                    for t in rec_texts:
                        if isinstance(t, str) and t.strip():
                            all_text.append(t.strip())
                text_val = res.get("text", "")
                if isinstance(text_val, str) and text_val.strip():
                    all_text.append(text_val.strip())
            
            if not all_text:
                return f"提取文本为空。请截图反馈此信息。原始响应: {response_text[:1000]}"
                
            return "\n".join(all_text)
            
        except Exception as e:
            raise Exception(f"解析PaddleOCR响应失败: {str(e)}")

    def _extract_texts_recursive(self, data):
        texts = []
        if isinstance(data, dict):
            for key in ["text", "rec_text", "transcription", "words"]:
                if key in data and isinstance(data[key], str):
                    texts.append(data[key])
            
            if "rec_texts" in data and isinstance(data["rec_texts"], list):
                for item in data["rec_texts"]:
                    if isinstance(item, str):
                        texts.append(item)
            
            for key, value in data.items():
                texts.extend(self._extract_texts_recursive(value))
        elif isinstance(data, list):
            for item in data:
                texts.extend(self._extract_texts_recursive(item))
        return texts


# PaddleOCR-VL-1.6 Provider (在线 - 异步解析模式)
class PaddleVL16Provider(BaseProvider):
    """PaddleOCR-VL-1.6在线服务提供商 - 异步解析模式"""

    def get_default_api_base(self):
        return "https://paddleocr.aistudio-app.com"

    def get_default_model(self):
        return "PaddleOCR-VL-1.6"

    def build_headers(self):
        return {
            "Authorization": f"Bearer {self.api_key}",
        }

    def build_payload(self, image_base64, prompt):
        return {}

    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if data.get("errorCode") != 0:
                raise Exception(data.get("errorMsg") or "API错误")
            result = data.get("result", {})
            pages = result.get("layoutParsingResults", [])
            if not pages:
                return ""
            parts = []
            for p in pages:
                md = p.get("markdown", {})
                txt = md.get("text") if isinstance(md, dict) else None
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
            result_text = "\n\n".join(parts) if parts else ""
            return remove_image_tags(result_text)
        except Exception as e:
            raise Exception(f"解析PaddleOCR-VL-1.6响应失败: {str(e)}")


# PaddleOCR-VL-1.8 Provider (在线 - 异步解析模式)
# 与 1.6 同一套 jobs API、同一返回结构（layoutParsingResults[].markdown.text）；
# 版面分析升级为 PP-DocLayoutV4，新增 useLayoutDeform 页面几何矫正（见 _build_paddle_optional_payload）
class PaddleVL18Provider(PaddleVL16Provider):
    """PaddleOCR-VL-1.8在线服务提供商 - 异步解析模式"""

    def get_default_model(self):
        return "PaddleOCR-VL-1.8"

    def parse_response(self, response_text):
        try:
            return super().parse_response(response_text)
        except Exception as e:
            raise Exception(str(e).replace("PaddleOCR-VL-1.6", "PaddleOCR-VL-1.8"))


# PP-StructureV3 Provider (在线 - 异步解析模式)
class PPStructureV3Provider(BaseProvider):
    """PP-StructureV3在线服务提供商 - 异步解析模式"""

    def get_default_api_base(self):
        return "https://paddleocr.aistudio-app.com"

    def get_default_model(self):
        return "PP-StructureV3"

    def build_headers(self):
        return {
            "Authorization": f"Bearer {self.api_key}",
        }

    def build_payload(self, image_base64, prompt):
        return {}

    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if data.get("errorCode") != 0:
                raise Exception(data.get("errorMsg") or "API错误")
            result = data.get("result", {})
            layout_results = result.get("layoutParsingResults", [])
            if not layout_results:
                return ""
            parts = []
            for res in layout_results:
                md = res.get("markdown", {})
                txt = md.get("text") if isinstance(md, dict) else None
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
            result_text = "\n\n".join(parts) if parts else ""
            return remove_image_tags(result_text)
        except Exception as e:
            raise Exception(f"解析PP-StructureV3响应失败: {str(e)}")


# 面壁智能（ModelBest）文档解析 Provider
# 文档: https://platform.modelbest.ai/console/docs/models/document-parse
# 同步: POST {base}/v1/document-parse（单张图片，JSON image=base64/dataURI）
# 异步: POST {base}/v1/document-parse/jobs（multipart，支持大图/PDF）→ 轮询 GET .../jobs/{id}
# 响应: choices[0].message.content = 页面 Markdown（HTML表格/LaTeX公式）
#       ocr.blocks[] = {order, label, bbox[x1,y1,x2,y2], content, status} 真实坐标块
# 鉴权: Authorization: Bearer <MAP API Key>（platform.modelbest.ai → API Keys 获取）
class ModelbestProvider(BaseProvider):
    """面壁智能（ModelBest）文档解析服务提供商 - MiniCPM-OCR 同步/异步模式"""

    # 同步请求 JSON 体积上限 32MiB，base64 膨胀约 1.37 倍，原始图片超过 20MiB 时直接走异步
    ASYNC_IMAGE_THRESHOLD = 20 * 1024 * 1024

    def get_default_api_base(self):
        return "https://api.modelbest.ai"

    def get_default_model(self):
        return "MiniCPM-OCR-1.0"

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }

    def build_payload(self, image_base64, prompt):
        return {}

    def parse_response(self, response_text):
        """解析为 {"__modelbest__": page_dict}（与其他 Provider 返回纯文本不同）。

        page_dict 为归一化后的单页结果（同步响应或异步 job 的 pages[] 项），
        由 Api._convert_to_umi_format 按输出格式（纯文本/坐标/Markdown）分别消费，
        全程不落实例状态，天然线程安全（多图并发识别）。
        """
        page = self._extract_page(response_text)
        if not page:
            return {}
        return {"__modelbest__": page}

    def _extract_page(self, response_text):
        """从同步响应或异步 job 响应中提取第一个有效页面。"""
        try:
            data = json.loads(response_text)
        except Exception as e:
            raise Exception(f"解析面壁智能响应失败: {str(e)}")
        err = data.get("error") if isinstance(data, dict) else None
        if err:
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise Exception(f"面壁智能 API错误: {msg}")
        # 异步 job 响应：{status, pages: [...], markdown, error}
        if isinstance(data, dict) and isinstance(data.get("pages"), list):
            for p in data["pages"]:
                if isinstance(p, dict) and p.get("ocr"):
                    return p
            md = data.get("markdown")
            if isinstance(md, str) and md.strip():
                return {"choices": [{"message": {"content": md}}]}
            raise Exception(f"面壁智能任务无有效页面结果 (status={data.get('status')})")
        # 同步单页响应：{choices, ocr, metadata}
        if isinstance(data, dict) and (data.get("choices") or data.get("ocr")):
            return data
        raise Exception(f"面壁智能响应格式异常: {response_text[:300]}")


# Longcat AI Provider
class LongcatProvider(BaseProvider):
    """Longcat AI服务提供商 - OpenAI兼容API"""

    def get_default_api_base(self):
        return "https://api.longcat.chat/openai/v1"

    def get_default_model(self):
        return "LongCat-Flash-Chat"

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 4096
        }

    def parse_response(self, response_text):
        try:
            if not response_text or not response_text.strip():
                raise Exception("服务器返回了空响应")

            data = json.loads(response_text)

            if "error" in data:
                error_msg = data["error"].get("message", str(data["error"]))
                raise Exception(f"API错误: {error_msg}")

            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except json.JSONDecodeError:
            raise Exception(f"解析Longcat响应失败: 无效的JSON格式。服务器返回内容: {response_text[:500]}")
        except Exception as e:
            raise Exception(f"解析Longcat响应失败: {str(e)}")


# Agnes Provider
class AgnesProvider(BaseProvider):
    """Agnes服务提供商 - OpenAI兼容API"""

    def get_default_api_base(self):
        return "https://apihub.agnes-ai.com/v1"

    def get_default_model(self):
        return "agnes-2.0-flash"

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 4000
        }

    def parse_response(self, response_text):
        try:
            if not response_text or not response_text.strip():
                raise Exception("服务器返回了空响应")

            data = json.loads(response_text)

            if "error" in data:
                error_msg = data["error"].get("message", str(data["error"]))
                raise Exception(f"API错误: {error_msg}")

            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except json.JSONDecodeError:
            raise Exception(f"解析Agnes响应失败: 无效的JSON格式。服务器返回内容: {response_text[:500]}")
        except Exception as e:
            raise Exception(f"解析Agnes响应失败: {str(e)}")


# 讯飞星辰 MaaS Provider
class XFlyunProvider(BaseProvider):
    """讯飞星辰MaaS服务提供商 - OpenAI兼容API
    文档: https://www.xfyun.cn/doc/spark/推理服务-http.html
          https://www.xfyun.cn/doc/spark/图像理解API-http.html
    支持模型: xoppaddleocrv16(PaddleOCR-VL-1.6)、xophunyuanocr(HunyuanOCR)
    注意: 讯飞平台模型名需使用xop前缀格式；DeepSeek-OCR暂不支持API调用
    """

    def get_default_api_base(self):
        return "https://maas-api.cn-huabei-1.xf-yun.com/v2"

    def get_default_model(self):
        return "xoppaddleocrv16"

    def build_headers(self):
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 4000,
            "stream": False
        }

    def parse_response(self, response_text):
        try:
            if not response_text or not response_text.strip():
                raise Exception("服务器返回了空响应")

            data = json.loads(response_text)

            if "error" in data:
                error_msg = data["error"].get("message", str(data["error"]))
                raise Exception(f"API错误: {error_msg}")

            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except json.JSONDecodeError:
            raise Exception(f"解析讯飞星辰响应失败: 无效的JSON格式。服务器返回内容: {response_text[:500]}")
        except Exception as e:
            raise Exception(f"解析讯飞星辰响应失败: {str(e)}")


# llama.cpp Provider (本地)
class LlamaCppProvider(BaseProvider):
    """llama.cpp本地服务提供商 - OpenAI兼容API"""

    def get_default_api_base(self):
        return "http://localhost:8080/v1"

    def get_default_model(self):
        return ""

    def build_headers(self):
        headers = {
            "Content-Type": "application/json"
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def build_payload(self, image_base64, prompt):
        return {
            "model": self.model or self.get_default_model(),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_base64}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 4000
        }

    def parse_response(self, response_text):
        try:
            data = json.loads(response_text)
            if "error" in data:
                error_msg = data["error"].get("message", str(data["error"]))
                raise Exception(f"API错误: {error_msg}")
            if "choices" in data and len(data["choices"]) > 0:
                content = data["choices"][0]["message"]["content"]
                return content
            else:
                return None
        except json.JSONDecodeError as e:
            raise Exception(f"解析llama.cpp响应失败: 无效的JSON格式。服务器返回内容: {response_text[:500]}")
        except Exception as e:
            raise Exception(f"解析llama.cpp响应失败: {str(e)}")


# Provider工厂
class ProviderFactory:
    @staticmethod
    def create_provider(provider_name, api_key, api_base=None, model=None, timeout=30, proxy_url=None):
        providers = {
            "openai": OpenAIProvider,
            "custom_openai": OpenAIProvider,  # 自定义OpenAI兼容服务商，复用OpenAI实现
            "gemini": GeminiProvider,
            "xai": XAIProvider,
            "openrouter": OpenRouterProvider,
            "siliconflow": SiliconFlowProvider,
            "doubao": DoubaoProvider,
            "alibaba": AlibabaProvider,
            "zhipu": ZhipuProvider,
            "glm_ocr": GLMOCRProvider,
            "ollama": OllamaProvider,
            "lmstudio": LMStudioProvider,
            "groq": GroqProvider,
            "hunyuan": HunyuanProvider,
            "mistral": MistralProvider,
            "modelscope": ModelScopeProvider,
            "mimo": MiMoProvider,
            "intern": InternProvider,
            "kimi": KimiProvider,
            "nvidia_nim": NvidiaNIMProvider,
            "mineru": MinerUProvider,
            "paddle": PaddleProvider,  # 新增：PaddleOCR Provider
            "paddle_vl_16": PaddleVL16Provider,  # 新增：PaddleOCR-VL-1.6 Provider
            "paddle_vl_18": PaddleVL18Provider,  # PaddleOCR-VL-1.8（PP-DocLayoutV4 版面）
            "pp_structure_v3": PPStructureV3Provider,  # 新增：PP-StructureV3 Provider
            "longcat": LongcatProvider,  # 新增：Longcat AI Provider
            "agnes": AgnesProvider,  # 新增：Agnes Provider
            "xflyun": XFlyunProvider,  # 新增：讯飞星辰 MaaS Provider
            "opencode_go": OpenAIProvider,  # OpenCode Go（OpenAI兼容网关）
            "opencode_zen": OpenAIProvider,  # OpenCode Zen（OpenAI兼容网关）
            "modelbest": ModelbestProvider,  # 面壁智能（ModelBest）文档解析
            "llamacpp": LlamaCppProvider,

        }
        
        if provider_name not in providers:
            raise ValueError(f"不支持的服务提供商: {provider_name}")
        
        provider_class = providers[provider_name]
        
        # 如果没有提供api_base，使用内置的默认值
        if api_base is None:
            temp_provider = provider_class(api_key)
            api_base = temp_provider.get_default_api_base()
        
        # 模型由用户在配置中指定，不使用默认值
        if not model:
            raise ValueError(f"请在配置中指定 {provider_name} 的模型名称")
            
        return provider_class(api_key, api_base, model, timeout, proxy_url)

# HTTP请求工具类
class HTTPClient:
    def __init__(self, timeout=30, proxy_url=None):
        self.timeout = timeout
        self.proxy_url = proxy_url
        # 复用opener，避免每次请求都重新TLS握手
        self._opener = None
    
    def _get_opener(self):
        """获取或创建复用的opener（含SSL和代理配置）"""
        if self._opener is not None:
            return self._opener
        import ssl
        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
        if self.proxy_url:
            proxy_handler = urllib.request.ProxyHandler({
                'http': self.proxy_url,
                'https': self.proxy_url
            })
            https_handler = urllib.request.HTTPSHandler(context=ssl_context)
            self._opener = urllib.request.build_opener(proxy_handler, https_handler)
        else:
            https_handler = urllib.request.HTTPSHandler(context=ssl_context)
            self._opener = urllib.request.build_opener(https_handler)
        return self._opener
    
    def post_multipart(self, url, headers=None, files=None, data=None):
        """发送 multipart/form-data POST请求（用于文件上传）"""
        import uuid
        import mimetypes
        
        try:
            # 生成边界字符串
            boundary = f"----WebKitFormBoundary{uuid.uuid4().hex}"
            boundary_bytes = boundary.encode('utf-8')
            
            # 构建 multipart/form-data 内容
            body_parts = []
            
            # 添加普通字段
            if data:
                for key, value in data.items():
                    part = b'--' + boundary_bytes + b'\r\n'
                    part += f'Content-Disposition: form-data; name="{key}"\r\n'.encode('utf-8')
                    part += b'\r\n'
                    part += str(value).encode('utf-8') + b'\r\n'
                    body_parts.append(part)
            
            # 添加文件字段
            if files:
                for field_name, file_data in files.items():
                    if isinstance(file_data, dict):
                        filename = file_data.get('filename', 'image.jpg')
                        content = file_data.get('content', b'')
                        content_type = file_data.get('content_type', 'image/jpeg')
                    else:
                        filename = 'image.jpg'
                        content = file_data
                        content_type = 'image/jpeg'
                    
                    part = b'--' + boundary_bytes + b'\r\n'
                    part += f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode('utf-8')
                    part += f'Content-Type: {content_type}\r\n'.encode('utf-8')
                    part += b'\r\n'
                    
                    # 确保内容是字节类型
                    if isinstance(content, str):
                        content = content.encode('utf-8')
                    elif isinstance(content, bytes):
                        pass  # 已经是字节类型
                    else:
                        content = str(content).encode('utf-8')
                    
                    part += content + b'\r\n'
                    body_parts.append(part)
            
            # 结束边界
            end_boundary = b'--' + boundary_bytes + b'--\r\n'
            body_parts.append(end_boundary)
            
            # 组装请求体
            body_bytes = b''.join(body_parts)
            
            # 设置请求头
            default_headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                'Accept': 'application/json, text/plain, */*',
                'Content-Type': f'multipart/form-data; boundary={boundary}',
                'Content-Length': str(len(body_bytes))
            }
            
            if headers:
                # 不覆盖 Content-Type，因为 multipart 需要特定格式
                for key, value in headers.items():
                    if key.lower() != 'content-type':
                        default_headers[key] = value
            
            # 创建请求
            req = urllib.request.Request(url, data=body_bytes, headers=default_headers)
            
            # 发送请求（复用opener）
            response = self._get_opener().open(req, timeout=self.timeout)
            response_data = response.read()
            
            # 处理响应
            try:
                response_text = response_data.decode('utf-8')
            except UnicodeDecodeError:
                response_text = response_data.decode('utf-8', errors='ignore')
            
            return {
                'status_code': response.getcode(),
                'text': response_text
            }
            
        except urllib.error.HTTPError as e:
            error_data = e.read()
            try:
                error_text = error_data.decode('utf-8')
            except UnicodeDecodeError:
                error_text = error_data.decode('utf-8', errors='ignore')
            
            return {
                'status_code': e.code,
                'text': error_text
            }
        except Exception as e:
            raise Exception(f"Multipart HTTP请求失败: {str(e)}")
    
    def post(self, url, headers=None, data=None):
        """发送POST请求"""
        try:
            # 设置默认请求头
            try:
                import brotli  # 检测是否可用
                accept_encoding = 'gzip, deflate, br'
            except Exception:
                accept_encoding = 'gzip, deflate'
            default_headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                'Accept': 'application/json, text/plain, */*',
                'Accept-Language': 'en-US,en;q=0.9',
                'Accept-Encoding': accept_encoding,
                'Connection': 'keep-alive',
                'Cache-Control': 'no-cache'
            }
            
            # 合并请求头
            if headers:
                default_headers.update(headers)
            
            # 准备请求数据
            req_data = data.encode('utf-8') if isinstance(data, str) else data
            req = urllib.request.Request(url, data=req_data, headers=default_headers)
            
            # 发送请求（复用opener）
            response = self._get_opener().open(req, timeout=self.timeout)
            response_data = response.read()
            
            # 处理压缩响应
            content_encoding = response.headers.get('Content-Encoding', '').lower()
            if content_encoding == 'gzip':
                import gzip
                response_data = gzip.decompress(response_data)
            elif content_encoding == 'deflate':
                import zlib
                response_data = zlib.decompress(response_data)
            elif content_encoding == 'br':
                # 尝试Brotli解压，未安装brotli库时忽略
                try:
                    import brotli
                    response_data = brotli.decompress(response_data)
                except Exception:
                    pass
            
            # 处理编码
            try:
                response_text = response_data.decode('utf-8')
            except UnicodeDecodeError:
                try:
                    response_text = response_data.decode('latin-1')
                except UnicodeDecodeError:
                    response_text = response_data.decode('utf-8', errors='ignore')
            
            return {
                'status_code': response.getcode(),
                'text': response_text
            }
        except urllib.error.HTTPError as e:
            error_data = e.read()
            
            # 处理错误响应的压缩
            content_encoding = e.headers.get('Content-Encoding', '').lower() if hasattr(e, 'headers') else ''
            if content_encoding == 'gzip':
                import gzip
                try:
                    error_data = gzip.decompress(error_data)
                except:
                    pass
            elif content_encoding == 'deflate':
                import zlib
                try:
                    error_data = zlib.decompress(error_data)
                except:
                    pass
            elif content_encoding == 'br':
                try:
                    import brotli
                    error_data = brotli.decompress(error_data)
                except Exception:
                    pass
            
            try:
                error_text = error_data.decode('utf-8')
            except UnicodeDecodeError:
                try:
                    error_text = error_data.decode('latin-1')
                except UnicodeDecodeError:
                    error_text = error_data.decode('utf-8', errors='ignore')
            
            return {
                'status_code': e.code,
                'text': error_text
            }
        except Exception as e:
            raise Exception(f"HTTP请求失败: {str(e)}")

    def request(self, method, url, headers=None, data=None):
        try:
            try:
                import brotli
                accept_encoding = 'gzip, deflate, br'
            except Exception:
                accept_encoding = 'gzip, deflate'

            default_headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                'Accept': 'application/json, text/plain, */*',
                'Accept-Language': 'en-US,en;q=0.9',
                'Accept-Encoding': accept_encoding,
                'Connection': 'keep-alive',
                'Cache-Control': 'no-cache'
            }
            if headers:
                default_headers.update(headers)

            req_data = data.encode('utf-8') if isinstance(data, str) else data
            req = urllib.request.Request(url, data=req_data, headers=default_headers, method=method.upper())

            response = self._get_opener().open(req, timeout=self.timeout)
            response_data = response.read()

            content_encoding = response.headers.get('Content-Encoding', '').lower()
            if content_encoding == 'gzip':
                import gzip
                response_data = gzip.decompress(response_data)
            elif content_encoding == 'deflate':
                import zlib
                response_data = zlib.decompress(response_data)
            elif content_encoding == 'br':
                try:
                    import brotli
                    response_data = brotli.decompress(response_data)
                except Exception:
                    pass

            try:
                response_text = response_data.decode('utf-8')
            except UnicodeDecodeError:
                try:
                    response_text = response_data.decode('latin-1')
                except UnicodeDecodeError:
                    response_text = response_data.decode('utf-8', errors='ignore')

            return {
                'status_code': response.getcode(),
                'text': response_text
            }
        except urllib.error.HTTPError as e:
            error_data = e.read()

            content_encoding = e.headers.get('Content-Encoding', '').lower() if hasattr(e, 'headers') else ''
            if content_encoding == 'gzip':
                import gzip
                try:
                    error_data = gzip.decompress(error_data)
                except Exception:
                    pass
            elif content_encoding == 'deflate':
                import zlib
                try:
                    error_data = zlib.decompress(error_data)
                except Exception:
                    pass
            elif content_encoding == 'br':
                try:
                    import brotli
                    error_data = brotli.decompress(error_data)
                except Exception:
                    pass

            try:
                error_text = error_data.decode('utf-8')
            except UnicodeDecodeError:
                try:
                    error_text = error_data.decode('latin-1')
                except UnicodeDecodeError:
                    error_text = error_data.decode('utf-8', errors='ignore')

            return {
                'status_code': e.code,
                'text': error_text
            }
        except Exception as e:
            raise Exception(f"HTTP请求失败: {str(e)}")

    def get(self, url, headers=None):
        return self.request("GET", url, headers=headers, data=None)

    def put(self, url, headers=None, data=None):
        return self.request("PUT", url, headers=headers, data=data)

    def request_bytes(self, method, url, headers=None, data=None):
        try:
            default_headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                'Accept': '*/*',
                'Accept-Language': 'en-US,en;q=0.9',
                'Accept-Encoding': 'identity',
                'Connection': 'keep-alive',
                'Cache-Control': 'no-cache'
            }
            if headers:
                default_headers.update(headers)

            req_data = data.encode('utf-8') if isinstance(data, str) else data
            req = urllib.request.Request(url, data=req_data, headers=default_headers, method=method.upper())

            response = self._get_opener().open(req, timeout=self.timeout)
            response_data = response.read()

            return {
                'status_code': response.getcode(),
                'data': response_data
            }
        except urllib.error.HTTPError as e:
            try:
                error_data = e.read()
            except Exception:
                error_data = b""
            return {
                'status_code': e.code,
                'data': error_data
            }
        except Exception as e:
            raise Exception(f"HTTP请求失败: {str(e)}")

    def get_bytes(self, url, headers=None):
        return self.request_bytes("GET", url, headers=headers, data=None)

# 主API类
class Api:
    def __init__(self, globalArgd):
        self.provider = None
        self.http_client = None
        # 兼容新旧键名
        self.max_concurrent = globalArgd.get("z_max_concurrent", globalArgd.get("max_concurrent", 3))
        # 令牌桶限速器（单位时间请求数控制，0=不限制）
        self.rate_limiter = TokenBucket(int(globalArgd.get("z_rate_limit", 0))) if int(globalArgd.get("z_rate_limit", 0)) > 0 else None
        self.executor = None
        
        # 保存全局配置
        self.global_config = globalArgd
        
        # 添加图像尺寸追踪变量
        self.original_size = None  # 保存原始图像尺寸
        self.processed_size = None # 保存预处理后的图像尺寸
        self.scale_ratio = 1.0     # 保存缩放比例
        # 检测-识别双通道：PaddleOCR 检测器句柄
        self.detector = None
        
        # 兼容新旧键名：a_provider 或 provider
        provider = self.global_config.get('a_provider') or self.global_config.get('provider')
        if not provider:
            provider = 'openai'
            self.global_config['a_provider'] = provider
        self.global_config['provider'] = provider  # 保持向后兼容

        print(f"AI OCR 插件初始化完成，当前服务商: {provider}")

    def start(self, argd):
        """启动API"""
        try:
            # 保存局部配置
            self.local_config = argd

            # 局部 a_l_provider 覆盖全局 a_provider（联动机制）
            # a_l_provider 为空表示"跟随全局设置"，非空则覆盖全局并同步
            local_provider = argd.get("a_l_provider", "")
            if local_provider:
                self.global_config["a_provider"] = local_provider
                self.global_config["provider"] = local_provider  # 向后兼容

            # 获取配置（兼容新旧键名）
            provider_name = self.global_config.get("a_provider", self.global_config.get("provider", "openai"))
            
            # 根据选择的服务商获取对应的API密钥和模型
            api_key = self.global_config.get(f"{provider_name}_api_key", "")
            model = self.global_config.get(f"{provider_name}_model", "")

            # 模型下拉菜单：选择"自定义"时改用 {provider}_model_custom 手填值。
            # 旧版配置（模型为手填字符串）原样透传，完全向后兼容。
            if isinstance(model, str) and model.strip() == "__custom__":
                model = self.global_config.get(f"{provider_name}_model_custom", "")
                if not model:
                    from .ai_ocr_config import get_provider_default_model
                    model = get_provider_default_model(provider_name)
            if isinstance(model, str):
                model = model.strip()

            # 获取自定义 API 地址（如果有的话）
            api_base = self.global_config.get(f"{provider_name}_api_base", "")

            # PaddleOCR系列：旧版model字段存的是API URL，需跳过并使用默认模型名
            if provider_name in ("paddle", "paddle_vl_16", "paddle_vl_18", "pp_structure_v3", "modelbest"):
                if isinstance(model, str) and (model.startswith("http://") or model.startswith("https://") or model.startswith("/")):
                    model = ""
            
            # 兼容新旧键名
            timeout = self.global_config.get("a_timeout", self.global_config.get("timeout", 30))
            proxy_url = self.global_config.get("z_proxy_url", self.global_config.get("proxy_url", ""))
            
            # 对于本地服务（Ollama、LM Studio、llama.cpp），API密钥可以为空
            if not api_key and provider_name not in ["ollama", "lmstudio", "llamacpp"]:
                return f"[Error] {provider_name} 的API密钥不能为空，请在设置中配置"

            if not model:
                if provider_name in ("paddle", "paddle_vl_16", "paddle_vl_18", "pp_structure_v3", "modelbest"):
                    from .ai_ocr_config import get_provider_default_model
                    model = get_provider_default_model(provider_name)
                if not model:
                    return f"[Error] {provider_name} 的模型不能为空，请在设置中配置"
            
            # 创建Provider，如果用户配置了自定义API地址则使用，否则使用默认值
            self.provider = ProviderFactory.create_provider(
                provider_name, api_key, api_base if api_base else None, model, timeout, proxy_url
            )
            if provider_name == "groq":
                allowed_models = {
                    "meta-llama/llama-4-scout-17b-16e-instruct",
                    "meta-llama/llama-4-maverick-17b-128e-instruct",
                }
                if model not in allowed_models:
                    return "[Error] groq 的模型必须为视觉模型: meta-llama/llama-4-scout-17b-16e-instruct 或 meta-llama/llama-4-maverick-17b-128e-instruct"
            if provider_name == "mistral":
                try:
                    self.provider.parse_response = self._parse_mistral_response
                    self._use_mistral_ocr = True
                except Exception:
                    self._use_mistral_ocr = False
            
            # 创建HTTP客户端
            self.http_client = HTTPClient(timeout, proxy_url)
            
            # PaddleOCR系列也使用"并发识别数"(dual_max_workers)控制并发
            if provider_name in ("paddle", "paddle_vl_16", "paddle_vl_18", "pp_structure_v3"):
                dual_max = argd.get("dual_max_workers", 3)
                max_workers = int(dual_max) if int(dual_max) > 0 else 3
            else:
                max_workers = self.max_concurrent
            
            # 创建线程池
            self.executor = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)

            # 首次使用某平台时后台补拉一次在线模型列表（有缓存则跳过，失败静默）
            try:
                _auto_fetch_missing_models(provider_name)
            except Exception:
                pass

            return ""
        except Exception as e:
            return f"[Error] 启动失败: {str(e)}"
    
    def stop(self):
        """停止API"""
        if self.executor:
            self.executor.shutdown(wait=True)
            self.executor = None
        # 关闭 PaddleOCR 检测器（若存在）
        try:
            if hasattr(self, 'detector') and self.detector and hasattr(self.detector, 'stop'):
                self.detector.stop()
        except Exception:
            pass
    
    def testConnection(self):
        """测试连接"""
        try:
            # 创建一个简单的测试图像
            test_image = Image.new('RGB', (100, 50), color='white')
            buffer = BytesIO()
            test_image.save(buffer, format='JPEG')
            test_base64 = base64.b64encode(buffer.getvalue()).decode('utf-8')
            
            # 发送测试请求
            result = self._run_ocr(test_base64, {"output_format": "text_only"})
            
            if result["code"] == 100 or result["code"] == 101:
                return {"code": 100, "data": "连接测试成功"}
            else:
                return {"code": 102, "data": result["data"]}
        except Exception as e:
            return {"code": 102, "data": f"连接测试失败: {str(e)}"}
    
    def runPath(self, imgPath: str):
        """处理图片路径"""
        try:
            with open(imgPath, 'rb') as f:
                image_bytes = f.read()
            return self.runBytes(image_bytes)
        except Exception as e:
            return self._create_error_result(f"读取图片失败: {str(e)}")
    
    def runBytes(self, imageBytes):
        """处理图片字节流"""
        try:
            image_base64 = base64.b64encode(imageBytes).decode('utf-8')
            return self.runBase64(image_base64)
        except Exception as e:
            return self._create_error_result(f"处理图片字节流失败: {str(e)}")
    
    def _ensure_paddle_detector(self):
        """加载并启动文本检测器（根据用户配置选择 PP-OCRv6 ONNX 或旧版 v3）"""
        if getattr(self, 'detector', None):
            return
        try:
            base_dir = os.path.dirname(__file__)
            # 检测器版本和模型大小为全局配置；检测分辨率为局部配置
            global_cfg = getattr(self, 'global_config', {}) or {}
            local = getattr(self, 'local_config', {}) or {}
            detector_version = global_cfg.get('a_v6_detector_version', 'v6_onnx')
            model_size = global_cfg.get('a_v6_model_size', 'small')
            limit_side_len = int(local.get('dual_limit_side_len', 1440))

            # 模型大小 -> ONNX 文件名映射
            model_file_map = {
                'tiny': 'PP-OCRv6_det_tiny.onnx',
                'small': 'PP-OCRv6_det_small.onnx',
                'medium': 'PP-OCRv6_det_medium.onnx',
            }
            model_filename = model_file_map.get(model_size, 'PP-OCRv6_det_small.onnx')

            v6_detector_path = os.path.join(base_dir, 'paddle_detector_v6', 'detector.py')
            v6_available = os.path.isfile(v6_detector_path)

            # 根据用户选择决定加载顺序
            use_v6_first = (detector_version == 'v6_onnx') and v6_available

            if use_v6_first:
                try:
                    self._load_v6_detector(v6_detector_path, base_dir, model_filename, limit_side_len)
                    return
                except Exception as e_v6:
                    if sys.platform != 'win32':
                        # Linux/macOS：内置 ONNX Runtime / pyclipper 库与旧版 v3 检测器
                        # （PaddleOCR-json.exe）均为 Windows 专属，无法复用
                        self.detector = None
                        raise RuntimeError(
                            f"当前平台 ({sys.platform}) 无法加载内置检测器（仅支持 Windows）。"
                            f"Linux/macOS 可尝试通过 pip 安装 onnxruntime 与 opencv-python 后重试；"
                            f"或改用\"仅AI高精度识别\"策略（纯文本，不依赖本地检测）。"
                            f"原始错误: {e_v6}"
                        )
                    print(f"[AIOCR] PP-OCRv6 ONNX 检测器加载失败: {e_v6}，尝试回退到旧版...")
                    # 继续尝试旧版

            # 加载旧版 PaddleOCR-json 检测器
            if detector_version == 'v3_legacy':
                print("[AIOCR] 用户选择使用旧版 PP-OCRv3 检测器")
            self._load_v3_detector(base_dir)
        except Exception as e:
            self.detector = None
            raise RuntimeError(f"文本检测器启动失败: {e}")

    def _load_v6_detector(self, v6_detector_path, base_dir, model_filename, limit_side_len):
        """加载 PP-OCRv6 ONNX 检测器（仅检测，不识别）"""
        # 检查模型文件是否存在
        models_dir = os.path.join(base_dir, 'paddle_detector_v6', 'models')
        model_path = os.path.join(models_dir, model_filename)
        if not os.path.isfile(model_path):
            # 回退到 models 目录下任意 .onnx 文件
            available = []
            if os.path.isdir(models_dir):
                available = [f for f in os.listdir(models_dir) if f.endswith('.onnx')]
            hint = f"可用模型: {available}" if available else "models 目录为空或不存在"
            raise RuntimeError(
                f"未找到模型文件 {model_filename}。{hint}。"
                f"请从 https://www.modelscope.cn/models/RapidAI/RapidOCR 下载对应模型。"
            )

        # 动态导入 paddle_detector_v6 包
        pkg_name = 'AIOCR_paddle_detector_v6'
        pkg_path = os.path.join(base_dir, 'paddle_detector_v6')
        if pkg_name not in sys.modules:
            pkg = types.ModuleType(pkg_name)
            pkg.__path__ = [pkg_path]
            sys.modules[pkg_name] = pkg
        spec = importlib.util.spec_from_file_location(
            f'{pkg_name}.detector', v6_detector_path
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        DetectorApi = getattr(module, 'Api', None)
        if DetectorApi is None:
            raise RuntimeError('paddle_detector_v6/detector.py 中未找到 Api 类')
        # 构造全局参数：指定模型文件名和检测分辨率
        default_global = {
            'cpu_threads': os.cpu_count() or 4,
            'limit_side_len': limit_side_len,
            'det_model': model_filename,
        }
        self.detector = DetectorApi(default_global)
        err = self.detector.start({})
        if isinstance(err, str) and err.startswith('[Error]'):
            raise RuntimeError(err)
        print(f"[AIOCR] 已加载 PP-OCRv6 ONNX 检测器（模型: {model_filename}, 分辨率: {limit_side_len}）")

    def _load_v3_detector(self, base_dir):
        """加载旧版 PaddleOCR-json 检测器（兼容回退）"""
        plugins_root = os.path.normpath(os.path.join(base_dir, '..'))
        detector_path = None
        embedded_candidates = [
            os.path.join(base_dir, 'paddle_detector', 'PPOCR_umi.py'),
            os.path.join(base_dir, 'detectors', 'paddle', 'PPOCR_umi.py'),
            os.path.join(base_dir, 'vendor_paddle', 'PPOCR_umi.py'),
        ]
        for candidate in embedded_candidates:
            if os.path.isfile(candidate):
                detector_path = candidate
                break
        if not detector_path:
            for name in os.listdir(plugins_root):
                try:
                    if 'PaddleOCR-json' in name:
                        candidate = os.path.join(plugins_root, name, 'PPOCR_umi.py')
                        if os.path.isfile(candidate):
                            detector_path = candidate
                            break
                except Exception:
                    continue
        if not detector_path:
            raise RuntimeError(
                '未找到文本检测器。请在设置中选择 PP-OCRv6 ONNX 检测器，'
                '或确保 paddle_detector 目录存在。'
            )
        # 动态导入旧版模块
        pkg_name = 'AIOCR_embedded_paddle'
        pkg_path = os.path.dirname(detector_path)
        if pkg_name not in sys.modules:
            pkg = types.ModuleType(pkg_name)
            pkg.__path__ = [pkg_path]
            sys.modules[pkg_name] = pkg
        spec = importlib.util.spec_from_file_location(f'{pkg_name}.PPOCR_umi', detector_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        DetectorApi = getattr(module, 'Api', None)
        if DetectorApi is None:
            raise RuntimeError('PPOCR_umi.py 中未找到 Api 类')
        default_global = {
            'enable_mkldnn': True,
            'cpu_threads': os.cpu_count() or 4,
            'ram_max': -1,
            'ram_time': 60,
        }
        self.detector = DetectorApi(default_global)
        err = self.detector.start({})
        if isinstance(err, str) and err.startswith('[Error]'):
            raise RuntimeError(err)
        print("[AIOCR] 已加载旧版 PaddleOCR-json 检测器（回退模式）")

    def _crop_by_box(self, img, box, padding=0):
        """根据检测框裁剪图像，支持矩形与四点多边形"""
        try:
            pad = int(padding) if isinstance(padding, (int, float, str)) else 0
            if pad < 0:
                pad = 0
            if isinstance(box, dict):
                x = box.get('x', box.get('left'))
                y = box.get('y', box.get('top'))
                w = box.get('w', box.get('width'))
                h = box.get('h', box.get('height'))
                if x is not None and y is not None and w is not None and h is not None:
                    x0, y0 = int(max(0, x - pad)), int(max(0, y - pad))
                    x1, y1 = int(min(img.width, x + w + pad)), int(min(img.height, y + h + pad))
                    return img.crop((x0, y0, x1, y1))
                pts = box.get('points') or box.get('polygon') or box.get('box')
            elif isinstance(box, (list, tuple)):
                if len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
                    x, y, w, h = box
                    x0, y0 = int(max(0, x - pad)), int(max(0, y - pad))
                    x1, y1 = int(min(img.width, x + w + pad)), int(min(img.height, y + h + pad))
                    return img.crop((x0, y0, x1, y1))
                elif len(box) >= 4 and all(isinstance(p, (list, tuple)) and len(p) >= 2 for p in box):
                    pts = box
                else:
                    pts = None
            else:
                pts = None
            if pts:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                x0, y0 = int(max(0, min(xs) - pad)), int(max(0, min(ys) - pad))
                x1, y1 = int(min(img.width, max(xs) + pad)), int(min(img.height, max(ys) + pad))
                if x1 > x0 and y1 > y0:
                    return img.crop((x0, y0, x1, y1))
        except Exception:
            pass
        return img

    def _extract_text_simple(self, parsed):
        """抽取简单文本（用于裁剪后识别）"""
        if parsed is None:
            return ''
        if isinstance(parsed, str):
            return parsed.strip()
        if isinstance(parsed, dict):
            texts = parsed.get('texts') or parsed.get('items')
            if isinstance(texts, list):
                return '\n'.join(t.get('text') if isinstance(t, dict) else str(t) for t in texts)
            return parsed.get('text', '')
        if isinstance(parsed, list):
            return '\n'.join(str(x) for x in parsed)
        return str(parsed)

    def _recognize_lines_by_cropping(self, image_base64, filtered, language):
        local = getattr(self, 'local_config', {}) or {}
        max_workers = int(local.get('dual_max_workers', 3))
        if max_workers <= 0:
            max_workers = 1
        padding = int(local.get('dual_crop_padding', 2))
        if padding < 0:
            padding = 0

        try:
            raw_b64 = image_base64
            if isinstance(raw_b64, str) and raw_b64.startswith("data:image"):
                raw_b64 = raw_b64.split(",", 1)[-1]
            img = Image.open(BytesIO(base64.b64decode(raw_b64, validate=False)))
        except Exception:
            img = None

        if not img:
            return []

        def _crop_to_b64(box):
            try:
                crop = self._crop_by_box(img, box, padding=padding)
                try:
                    if getattr(crop, "mode", None) != "RGB":
                        crop = crop.convert("RGB")
                except Exception:
                    pass
                buf = BytesIO()
                crop.save(buf, format="JPEG", quality=90, optimize=True)
                return base64.b64encode(buf.getvalue()).decode("utf-8")
            except Exception:
                return None

        crop_b64_list = []
        for f in filtered:
            crop_b64_list.append(_crop_to_b64(f.get("box")))

        def _recognize_one(b64str):
            if not b64str:
                return ""
            try:
                resp = self._run_ocr(b64str, {"output_format": "text_only", "language": language})
            except Exception:
                return ""
            if not (isinstance(resp, dict) and resp.get("code") == 100 and isinstance(resp.get("data"), list)):
                return ""
            texts = []
            for it in resp["data"]:
                if not isinstance(it, dict):
                    continue
                t = (it.get("text") or "").strip()
                if t:
                    texts.append(t)
            if not texts:
                return ""
            if len(texts) == 1:
                return texts[0]
            return "".join(texts)

        results = [""] * len(crop_b64_list)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            future_map = {}
            for idx, b64str in enumerate(crop_b64_list):
                future_map[ex.submit(_recognize_one, b64str)] = idx
            for fut in concurrent.futures.as_completed(future_map):
                idx = future_map[fut]
                try:
                    results[idx] = fut.result() or ""
                except Exception:
                    results[idx] = ""
        return results


    def _run_paddle_first_correction(self, image_base64):
        """Paddle优先 + AI纠错：先本地识别行与框，再由AI校正文本。"""
        try:
            self._ensure_paddle_detector()
        except Exception as e:
            # 检测器不可用（如 Linux 下内置 ONNX 库为 Windows 专属）时，
            # 回退到 AI 直出，保证 AI 服务仍被调用（issue #28）
            print(f"[AIOCR] 文本检测器不可用，回退到AI直出: {e}")
            return self._run_ocr(image_base64, getattr(self, 'local_config', {}) or {})
        local = getattr(self, 'local_config', {})
        max_boxes = int(local.get('dual_max_boxes', 100))
        min_area = int(local.get('dual_min_area', 0))
        # 1) 先用Paddle识别获得文本与坐标（增加超时回退）
        paddle_timeout = int(local.get('paddle_timeout', 20))
        start_ts = time.time()
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as _executor:
                future = _executor.submit(self.detector.runBase64, image_base64)
                det = future.result(timeout=paddle_timeout)
            cost = round(time.time() - start_ts, 2)
            print(f"[AIOCR] Paddle识别完成，耗时 {cost}s")
        except concurrent.futures.TimeoutError:
            print(f"[AIOCR] Paddle识别超时({paddle_timeout}s)，回退到AI直出")
            return self._run_ocr(image_base64, getattr(self, 'local_config', {}) or {})
        except Exception as e:
            print(f"[AIOCR] Paddle识别异常，回退到AI直出: {e}")
            return self._run_ocr(image_base64, getattr(self, 'local_config', {}) or {})
        if not isinstance(det, dict) or det.get('code') != 100 or not isinstance(det.get('data'), list):
            print("[AIOCR] Paddle识别失败（无效返回），回退到AI直出")
            return self._run_ocr(image_base64, getattr(self, 'local_config', {}) or {})
        items = det.get('data', [])
        if not items:
            return det
        # 2) 过滤并排序（按行中心y坐标）
        def _bounds_from_box(box):
            pts = None
            if isinstance(box, dict):
                x = box.get('x', box.get('left')); y = box.get('y', box.get('top'))
                w = box.get('w', box.get('width')); h = box.get('h', box.get('height'))
                if x is not None and y is not None and w is not None and h is not None:
                    return int(x), int(y), int(x + w), int(y + h)
                pts = box.get('points') or box.get('polygon') or box.get('box')
            elif isinstance(box, (list, tuple)):
                if len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
                    x, y, w, h = box
                    return int(x), int(y), int(x + w), int(y + h)
                elif len(box) >= 4 and all(isinstance(p, (list, tuple)) and len(p) >= 2 for p in box):
                    pts = box
            if pts:
                xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
                return int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))
            return None
        def _poly_from_box(box):
            poly = None
            if isinstance(box, dict):
                poly = box.get('points') or box.get('polygon') or box.get('box')
                if not poly and all(k in box for k in ('left','top','width','height')):
                    l,t,w,h = box['left'], box['top'], box['width'], box['height']
                    poly = [[l,t],[l+w,t],[l+w,t+h],[l,t+h]]
            elif isinstance(box, (list, tuple)):
                if len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
                    x,y,w,h = box
                    poly = [[x,y],[x+w,y],[x+w,y+h],[x,y+h]]
                elif len(box) >= 4 and all(isinstance(p, (list, tuple)) and len(p) >= 2 for p in box):
                    poly = [[p[0], p[1]] for p in box[:4]]
            return poly or []
        filtered = []
        for it in items:
            raw_box = it.get('box') or it.get('polygon') or it.get('points') or it.get('rect') or it.get('bbox')
            b = _bounds_from_box(raw_box)
            if not b:
                continue
            x0,y0,x1,y1 = b
            area = max(0, x1-x0) * max(0, y1-y0)
            if area < min_area:
                continue
            cy = (y0+y1)/2.0
            # 仅保留检测框，不存储 Paddle 的识别文本（识别任务交给AI）
            filtered.append({
                "text": "",
                "box": _poly_from_box(raw_box),
                "center_y": cy,
            })
        filtered.sort(key=lambda v: v['center_y'])
        if max_boxes > 0:
            if len(filtered) > max_boxes:
                print(f"[AIOCR] 检测到 {len(filtered)} 个框，超过最大框数 {max_boxes}，截断")
            filtered = filtered[:max_boxes]
        # 新增：提前获取语言，便于AI回退
        language = local.get("language", "auto")
        if not filtered:
            # Paddle未检测到有效框，改用AI直出
            ai_only_coords = self._run_ocr(image_base64, {"output_format": "with_coordinates", "language": language})
            if isinstance(ai_only_coords, dict) and ai_only_coords.get("code") == 100 and isinstance(ai_only_coords.get("data"), list) and ai_only_coords.get("data"):
                return ai_only_coords
            ai_only_text = self._run_ocr(image_base64, {"output_format": "text_only", "language": language})
            if isinstance(ai_only_text, dict) and ai_only_text.get("code") == 100:
                return ai_only_text
            # AI 全部失败：返回空检测框列表（不回退到 Paddle 的识别文本，避免遮蔽）
            return {"code": 101, "data": "AI识别失败且Paddle未检测到有效框"}
        # 3) 构建纠错提示，将Paddle识别与坐标作为上下文提供给AI
        language = local.get("language", "auto")
        provider_name = self.global_config.get("a_provider", self.global_config.get("provider", "openai"))
        if provider_name in ("paddle", "paddle_vl_16", "paddle_vl_18", "pp_structure_v3"):
            # Paddle 在线服务自带检测+识别，整图调用一次 API 即可
            # 裁剪小图逐一发送会导致版面分析模型(PP-StructureV3/PaddleOCR-VL)返回空结果，
            # 且 N 次异步请求极其缓慢；改为整图识别后按行顺序匹配到本地检测框
            try:
                ai_result = self._run_ocr(image_base64, {"output_format": "text_only", "language": language})
                if isinstance(ai_result, dict) and ai_result.get("code") == 100 and isinstance(ai_result.get("data"), list):
                    ai_lines = [(it.get("text") or "").strip() for it in ai_result["data"] if isinstance(it, dict)]
                    ai_lines = [t for t in ai_lines if t]
                    if ai_lines:
                        result_data = []
                        for idx, f in enumerate(filtered):
                            text = ai_lines[idx] if idx < len(ai_lines) else ""
                            result_data.append({"text": text, "box": f["box"], "score": 1.0})
                        return {"code": 100, "data": result_data}
            except Exception as e:
                print(f"[AIOCR] Paddle整图识别失败: {e}")
            # 整图识别失败：返回空文本框（保留检测坐标）
            return {"code": 100, "data": [{"text": "", "box": f["box"], "score": 1.0} for f in filtered]}
        lang_map = {"auto": "自动检测语言","zh": "中文","en": "英文","ja": "日文","ko":"韩文","fr":"法文","de":"德文","es":"西班牙文","ru":"俄文","ar":"阿拉伯文"}
        lang_instruction = lang_map.get(language, "自动检测语言")
        # 仅传递检测框坐标作为位置参考（不传递 Paddle 的识别文本，识别任务交给AI）
        candidates = [{"box": f["box"]} for f in filtered]
        try:
            ctx_json = json.dumps({"boxes": candidates}, ensure_ascii=False)
        except Exception:
            # 构建上下文失败，改用AI直出
            ai_only_coords = self._run_ocr(image_base64, {"output_format": "with_coordinates", "language": language})
            if isinstance(ai_only_coords, dict) and ai_only_coords.get("code") == 100:
                return ai_only_coords
            return self._run_ocr(image_base64, {"output_format": "text_only", "language": language})
        variant_note = ("严格禁止对中文进行繁体/简体转换、全角/半角转换、字符归一化；混合繁简时保持混合状态。逐字抄写图像字符，不要重写。示例：不要把 '台灣里体干' 改为 '臺灣裏體幹'，也不要相反。\n" if language in ("auto", "zh") else "")
        prompt = (
            f"请识别这张图片中的文字，语言：{lang_instruction}。\n"
            "图片已通过文本检测模块切分为多个文本块，下面是各文本块的位置坐标（按从上到下顺序）。\n"
            "请按顺序识别每个文本块中的文字，每行输出一个文本块的内容。\n"
            + variant_note +
            "仅输出纯文本，每行一个，顺序与下面的文本块一致。\n"
            "不要解释或添加其他内容。\n"
            f"文本块坐标：```json\n{ctx_json}\n```"
        )
        # 4) 发送请求并解析为统一格式（稳健映射：文本由AI，坐标用Paddle）
        try:
            response_text = self._send_request(image_base64, prompt)
            parsed = self.provider.parse_response(response_text)
            # 4.1 获取AI纠正的纯文本行（不依赖坐标结构）
            # 注意：不做 text 非空过滤，保留空行以维持与 Paddle 框的 1:1 对齐
            text_only = self._convert_to_umi_format(parsed, {"output_format": "text_only"})
            ai_lines = []
            if isinstance(text_only, dict) and text_only.get("code") == 100 and isinstance(text_only.get("data"), list):
                ai_lines = [item.get("text", "") for item in text_only.get("data") if isinstance(item, dict)]
            # 4.1.1 回退解析：若纯文本未提取到行，尝试解析JSON中的texts
            if not ai_lines:
                coord_fmt = self._convert_to_umi_format(parsed, {"output_format": "with_coordinates"})
                if isinstance(coord_fmt, dict) and coord_fmt.get("code") == 100 and isinstance(coord_fmt.get("data"), list):
                    ai_lines = [item.get("text", "") for item in coord_fmt["data"] if isinstance(item, dict)]
            print(f"[AIOCR] AI纠错行数: {len(ai_lines)} / Paddle行数: {len(filtered)}")
            bad_alignment = False
            try:
                if len(ai_lines) == 0:
                    bad_alignment = True
                elif len(filtered) > 0:
                    # 收紧阈值：AI行数少于Paddle框数即触发回退（任意一行缺失都走逐框裁剪）
                    if len(ai_lines) < len(filtered) or len(ai_lines) > int(len(filtered) * 1.2):
                        bad_alignment = True
                if not bad_alignment and ai_lines:
                    max_len = max(len(t) for t in ai_lines if isinstance(t, str))
                    if max_len >= 160 and len(filtered) >= 8:
                        bad_alignment = True
            except Exception:
                bad_alignment = False

            if bad_alignment:
                print(f"[AIOCR] 行数不匹配({len(ai_lines)} vs {len(filtered)})，优先尝试AI整图识别+坐标匹配")
                # 优先走AI整图识别（快，用户反馈仅AI模式不丢内容），避免逐框裁剪卡住
                try:
                    ai_only_coords = self._run_ocr(image_base64, {"output_format": "with_coordinates", "language": language})
                    if isinstance(ai_only_coords, dict) and ai_only_coords.get("code") == 100 and isinstance(ai_only_coords.get("data"), list):
                        ai_text_count = sum(1 for it in ai_only_coords["data"] if isinstance(it, dict) and (it.get("text") or "").strip())
                        if ai_text_count > 0:
                            matched = self._match_ai_text_to_paddle_boxes(ai_only_coords["data"], items, max_boxes, min_area)
                            if matched:
                                print(f"[AIOCR] AI整图匹配成功，返回 {len(matched)} 行")
                                return {"code": 100, "data": [{"text": m["text"], "box": m["box"], "score": m.get("score", 1.0)} for m in matched]}
                except Exception as _e:
                    print(f"[AIOCR] AI整图匹配失败: {str(_e)}")
                # AI整图匹配失败，最后回退到逐框裁剪识别（慢）
                print(f"[AIOCR] AI整图匹配失败，回退到逐框裁剪识别")
                crop_lines = self._recognize_lines_by_cropping(image_base64, filtered, language)
                if crop_lines:
                    result_data = []
                    for idx, f in enumerate(filtered):
                        # AI 识别失败时返回空文本，不回退到 Paddle 的识别结果（避免遮蔽）
                        text = crop_lines[idx] if idx < len(crop_lines) and crop_lines[idx] else ""
                        result_data.append({"text": text, "box": f["box"], "score": 1.0})
                    if result_data:
                        return {"code": 100, "data": result_data}

            # 4.2 若AI纠错未返回行，尝试AI直出后匹配Paddle框
            if len(ai_lines) == 0:
                try:
                    print("[AIOCR] AI纠错为空，尝试AI直出(含坐标)匹配Paddle框")
                    ai_only_coords = self._run_ocr(image_base64, {"output_format": "with_coordinates", "language": language})
                    if isinstance(ai_only_coords, dict) and ai_only_coords.get("code") == 100 and isinstance(ai_only_coords.get("data"), list):
                        ai_text_count = sum(1 for it in ai_only_coords["data"] if isinstance(it, dict) and (it.get("text") or "").strip())
                        if ai_text_count > 0:
                            matched = self._match_ai_text_to_paddle_boxes(ai_only_coords["data"], items, max_boxes, min_area)
                            if matched:
                                return {"code": 100, "data": [{"text": m["text"], "box": m["box"], "score": m.get("score", 1.0)} for m in matched]}
                    print("[AIOCR] 坐标直出为空，尝试AI直出纯文本匹配Paddle框")
                    ai_only_text = self._run_ocr(image_base64, {"output_format": "text_only", "language": language})
                    if isinstance(ai_only_text, dict) and ai_only_text.get("code") == 100 and isinstance(ai_only_text.get("data"), list):
                        ai_text_count2 = sum(1 for it in ai_only_text["data"] if isinstance(it, dict) and (it.get("text") or "").strip())
                        if ai_text_count2 > 0:
                            matched2 = self._match_ai_text_to_paddle_boxes(ai_only_text["data"], items, max_boxes, min_area)
                            if matched2:
                                return {"code": 100, "data": [{"text": m["text"], "box": m["box"], "score": m.get("score", 1.0)} for m in matched2]}
                except Exception as _e:
                    print(f"[AIOCR] AI直出匹配失败: {str(_e)}")

                # 进一步回退：逐框裁剪并对每个框进行AI识别纠错
                try:
                    print("[AIOCR] AI直出仍为空，开始逐框裁剪识别纠错")
                    ai_crop_lines = self._recognize_lines_by_cropping(image_base64, filtered, language)
                    non_empty = sum(1 for t in ai_crop_lines if isinstance(t, str) and t)
                    print(f"[AIOCR] 逐框纠错行数: {non_empty} / {len(filtered)}")
                    if non_empty > 0:
                        result_data = []
                        for idx, f in enumerate(filtered):
                            # AI 识别失败时返回空文本，不回退到 Paddle 的识别结果（避免遮蔽）
                            text = ai_crop_lines[idx] if idx < len(ai_crop_lines) and ai_crop_lines[idx] else ""
                            result_data.append({"text": text, "box": f["box"], "score": 1.0})
                        if result_data:
                            return {"code": 100, "data": result_data}
                except Exception as _e2:
                    print(f"[AIOCR] 逐框裁剪纠错失败: {str(_e2)}")
            # 4.3 统一组装输出：坐标始终使用Paddle，文本仅来自AI（AI未识别的行返回空文本）
            result_data = []
            for idx, f in enumerate(filtered):
                # AI 未识别到该行时返回空文本，不回退到 Paddle 的识别结果（避免遮蔽）
                text = ai_lines[idx] if idx < len(ai_lines) else ""
                result_data.append({"text": text, "box": f["box"], "score": 1.0})
            if result_data:
                return {"code": 100, "data": result_data}
            # AI 完全失败：返回空文本框（仅保留检测坐标，不返回 Paddle 识别文本）
            return {"code": 100, "data": [{"text": "", "box": f["box"], "score": 1.0} for f in filtered]}
        except Exception:
            # AI纠错流程异常，改用AI直出
            ai_only_coords = self._run_ocr(image_base64, {"output_format": "with_coordinates", "language": language})
            if isinstance(ai_only_coords, dict) and ai_only_coords.get("code") == 100:
                return ai_only_coords
            return self._run_ocr(image_base64, {"output_format": "text_only", "language": language})
    def _run_paddle_fallback(self, image_base64):
        """Paddle回退模式：纯本地识别"""
        try:
            det = self.detector.runBase64(image_base64)
            if isinstance(det, dict) and det.get('code') == 100:
                return det
            else:
                return {"code": 101, "data": "Paddle识别失败"}
        except Exception as e:
            return {"code": 101, "data": f"Paddle识别异常: {str(e)}"}

    def _match_ai_text_to_paddle_boxes(self, ai_data, paddle_items, max_boxes, min_area):
        """智能匹配AI识别文本到Paddle检测框"""
        # 提取AI识别的文本行
        ai_texts = []
        for item in ai_data:
            text = item.get('text', '').strip()
            if text:
                ai_texts.append(text)

        # 如果AI没有产生任何文本，直接返回空列表，避免用Paddle文本伪装纠错成功
        if len(ai_texts) == 0:
            return []

        # 辅助：将各种格式的框转换为边界框 (x0,y0,x1,y1)
        def _bounds_from_box(box):
            if isinstance(box, dict):
                x = box.get('x', box.get('left'))
                y = box.get('y', box.get('top'))
                w = box.get('w', box.get('width'))
                h = box.get('h', box.get('height'))
                if x is not None and y is not None and w is not None and h is not None:
                    return int(x), int(y), int(x + w), int(y + h)
                pts = box.get('points') or box.get('polygon') or box.get('box')
            elif isinstance(box, (list, tuple)):
                if len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
                    x, y, w, h = box
                    return int(x), int(y), int(x + w), int(y + h)
                elif len(box) >= 4 and all(isinstance(p, (list, tuple)) and len(p) >= 2 for p in box):
                    pts = box
                else:
                    pts = None
            else:
                pts = None
            if pts:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                return int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))
            return None

        # 辅助：统一生成四点坐标
        def _poly_from_box(box):
            poly = None
            if isinstance(box, dict):
                poly = box.get('points') or box.get('polygon') or box.get('box')
                if not poly and all(k in box for k in ('left','top','width','height')):
                    l,t,w,h = box['left'], box['top'], box['width'], box['height']
                    poly = [[l,t],[l+w,t],[l+w,t+h],[l,t+h]]
            elif isinstance(box, (list, tuple)):
                if len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
                    x,y,w,h = box
                    poly = [[x,y],[x+w,y],[x+w,y+h],[x,y+h]]
                elif len(box) >= 4 and all(isinstance(p, (list, tuple)) and len(p) >= 2 for p in box):
                    poly = [[p[0], p[1]] for p in box[:4]]
            return poly

        # 过滤有效的Paddle框，并按Y排序（仅保留检测框，不存储 Paddle 识别文本）
        valid_boxes = []
        for it in paddle_items:
            box = it.get('box') or it.get('polygon') or it.get('points') or it.get('rect') or it.get('bbox')
            b = _bounds_from_box(box)
            if not b:
                continue
            x0, y0, x1, y1 = b
            area = max(0, x1 - x0) * max(0, y1 - y0)
            if area < min_area:
                continue
            center_y = (y0 + y1) / 2.0
            valid_boxes.append({'box': box, 'center_y': center_y})

        valid_boxes.sort(key=lambda v: v['center_y'])
        if max_boxes > 0:
            valid_boxes = valid_boxes[:max_boxes]

        # 简单顺序匹配：文本仅来自AI，AI文本不足时返回空文本（不回退到 Paddle 识别文本，避免遮蔽）
        results = []
        for i, vb in enumerate(valid_boxes):
            text = ai_texts[i] if i < len(ai_texts) else ""
            poly = _poly_from_box(vb['box'])
            results.append({"text": text, "box": poly, "score": 1.0})

        return results
    def runBase64(self, imageBase64):
        """处理base64图片"""
        try:
            result = None
            # 根据识别策略选择流程（不再需要启用开关）
            if hasattr(self, 'local_config'):
                strategy = self.local_config.get('dual_strategy', 'ai_high_precision_with_coordinates')
                local = getattr(self, 'local_config', {})
                output_format = local.get('output_format', 'text_only')
                self._current_output_format = output_format
                provider_name = self.global_config.get("a_provider", self.global_config.get("provider", "openai"))
                # markdown格式：PaddleOCR-VL/StructureV3/面壁智能原生支持markdown，直接调用API获取
                if output_format == 'markdown' and provider_name in ('paddle_vl_16', 'paddle_vl_18', 'pp_structure_v3', 'modelbest'):
                    processed_base64 = self._preprocess_image(imageBase64)
                    result = self._run_ocr(processed_base64, {"output_format": "markdown", "language": local.get("language", "auto")})
                # 面壁智能：文档解析模型自带真实坐标块，无需本地检测+裁剪，整图直出坐标
                elif provider_name == 'modelbest' and strategy in ('ai_high_precision_with_coordinates', 'paddle_first_correction'):
                    processed_base64 = self._preprocess_image(imageBase64)
                    result = self._run_ocr(processed_base64, {"output_format": "with_coordinates", "language": local.get("language", "auto")})
                # 含位置版：Paddle检测框 + AI纠错文本
                elif strategy in ('ai_high_precision_with_coordinates', 'paddle_first_correction'):
                    result = self._run_paddle_first_correction(imageBase64)
                # 纯文本：整图AI识别（预处理后）
                elif strategy == 'ai_high_precision_text_only':
                    processed_base64 = self._preprocess_image(imageBase64)
                    result = self._run_ocr(processed_base64, {"output_format": output_format, "language": local.get("language", "auto")})
                # 兜底：未知或旧值（如 'ai_first'）均按含位置版处理
                else:
                    result = self._run_paddle_first_correction(imageBase64)
            else:
                self._current_output_format = 'text_only'
                # 预处理图像
                processed_base64 = self._preprocess_image(imageBase64)
                # 执行OCR
                result = self._run_ocr(processed_base64, self.local_config)
            return self._sanitize_ocr_result(result)
        except Exception as e:
            return self._create_error_result(f"OCR处理失败: {str(e)}")
    
    def _preprocess_image(self, image_base64):
        """预处理图像"""
        try:
            # 解码图像获取尺寸信息
            image_data = base64.b64decode(image_base64)
            image = Image.open(BytesIO(image_data))
            self.original_size = image.size
            
            # 检查是否需要处理
            max_size = self.local_config.get("max_image_size", 1536)
            quality_setting = self.local_config.get("image_quality", "auto")
            
            need_resize = max(image.size) > max_size
            need_convert = image.mode != 'RGB'
            need_quality_adjust = quality_setting != "auto"
            
            # 如果不需要任何处理，直接返回原图
            if not (need_resize or need_convert or need_quality_adjust):
                self.scale_ratio = 1.0
                self.processed_size = self.original_size
                return image_base64
            
            # 只在需要时进行转换
            if need_convert:
                image = image.convert('RGB')
            
            # 只在需要时进行缩放
            if need_resize:
                self.scale_ratio = max_size / max(image.size)
                new_size = (int(image.size[0] * self.scale_ratio), int(image.size[1] * self.scale_ratio))
                image = image.resize(new_size, Image.Resampling.LANCZOS)
                self.processed_size = new_size
            else:
                self.scale_ratio = 1.0
                self.processed_size = image.size
            
            # 只在需要时调整质量
            if need_quality_adjust:
                quality_map = {"high": 95, "medium": 85, "low": 75}
                quality = quality_map.get(quality_setting, 85)
            else:
                quality = 85
            
            # 重新编码
            buffer = BytesIO()
            image.save(buffer, format='JPEG', quality=quality, optimize=True)
            return base64.b64encode(buffer.getvalue()).decode('utf-8')
            
        except Exception as e:
            # 预处理失败时保持原图
            self.processed_size = self.original_size
            self.scale_ratio = 1.0
            return image_base64
    
    def _run_ocr(self, image_base64, config):
        """执行OCR识别"""
        try:
            # 构建提示词
            prompt = self._build_prompt(config)
            provider_name = self.global_config.get("a_provider", self.global_config.get("provider", "openai"))
            if provider_name == "glm_ocr":
                setattr(self.provider, "_glm_ocr_output_format", config.get("output_format", "text_only"))
                setattr(self.provider, "_glm_ocr_language", config.get("language", "auto"))
            
            # 发送请求（默认重试3次 -> 可配置，默认1次）
            max_retries = int(config.get("max_retries", 1))
            
            for attempt in range(max_retries + 1):
                try:
                    response_text = self._send_request(image_base64, prompt)
                    
                    # 解析响应
                    parsed_content = self.provider.parse_response(response_text)
                    
                    if parsed_content:
                        # 转换为Umi格式
                        return self._convert_to_umi_format(parsed_content, config)
                    else:
                        return self._create_empty_result()
                        
                except Exception as e:
                    if attempt == max_retries:
                        raise e
                    # 429限流：指数退避等待更久；其他错误按次数递增等待
                    err_text = str(e)
                    if "429" in err_text or "Too Many Requests" in err_text:
                        time.sleep(min(2 ** attempt * 5, 30))
                    else:
                        time.sleep(1 + attempt)  # 重试前等待
                    
        except Exception as e:
            return self._create_error_result(str(e))
    
    def _build_prompt(self, config):
        """构建提示词"""
        language = config.get("language", "auto")
        output_format = config.get("output_format", "text_only")
        
        lang_map = {
            "auto": "自动检测语言",
            "zh": "中文",
            "en": "英文",
            "ja": "日文",
            "ko": "韩文",
            "fr": "法文",
            "de": "德文",
            "es": "西班牙文",
            "ru": "俄文",
            "ar": "阿拉伯文"
        }
        
        lang_instruction = lang_map.get(language, "自动检测语言")
        
        default_text_only = "识别图片中的文字，语言：{language}。保持原有格式，直接返回文字内容。"
        default_with_coordinates = '识别图片文字并返回坐标，语言：{language}\n输出JSON格式：{{"texts": [{{"text": "文字内容", "box": [[x1,y1],[x2,y2],[x3,y3],[x4,y4]]}}]}}\n坐标为像素位置，左上角为原点。直接返回JSON，无其他内容。'
        default_markdown = "识别图片中的文字，语言：{language}。以Markdown格式输出，保留标题、列表、表格、加粗、斜体等结构。直接返回Markdown内容，无其他说明。"
        
        if output_format == "with_coordinates":
            template = self.global_config.get("a_prompt_with_coordinates", "").strip()
            prompt = template.replace("{language}", lang_instruction) if template else default_with_coordinates.replace("{language}", lang_instruction)
        elif output_format == "markdown":
            template = self.global_config.get("a_prompt_markdown", "").strip()
            prompt = template.replace("{language}", lang_instruction) if template else default_markdown.replace("{language}", lang_instruction)
        else:
            template = self.global_config.get("a_prompt_text_only", "").strip()
            prompt = template.replace("{language}", lang_instruction) if template else default_text_only.replace("{language}", lang_instruction)
        if language in ("auto", "zh"):
            prompt += "\n严格禁止对中文进行繁体/简体转换、全角/半角转换、字符归一化；混合繁简时保持混合状态。逐字抄写图像字符，不要重写。示例：不要把 '台灣里体干' 改为 '臺灣裏體幹'，也不要相反。"
        
        return prompt
    
    def _send_request(self, image_base64, prompt):
        """发送API请求"""
        # 关键日志：记录提供商、模型与超时，便于定位卡顿
        try:
            provider_name = self.global_config.get("a_provider", self.global_config.get("provider", "unknown"))
        except Exception:
            provider_name = "unknown"
        # 多密钥池：每次调用前轮询到下一个密钥（单密钥时无副作用）
        try:
            if hasattr(self.provider, "rotate_key"):
                self.provider.rotate_key()
        except Exception:
            pass
        # 令牌桶限速：所有"提交类"API请求前获取令牌（含Paddle/MinerU/NIM异步提交；
        # 不限制任务轮询GET，避免拖慢识别）
        if self.rate_limiter is not None:
            self.rate_limiter.acquire(timeout=min(self.http_client.timeout, 60))
        print(f"[AIOCR] 调用 {provider_name} / 模型 {getattr(self.provider, 'model', None)} / 超时 {getattr(self.http_client, 'timeout', None)}s")
        if provider_name == "mineru":
            return self._send_mineru_request(image_base64)
        if provider_name == "glm_ocr":
            return self._send_glm_ocr_request(image_base64)
        if provider_name in ("paddle", "paddle_vl_16", "paddle_vl_18", "pp_structure_v3"):
            return self._send_paddle_async_request(image_base64)
        if provider_name == "nvidia_nim":
            return self._send_nvidia_nim_request(image_base64, prompt)
        if provider_name == "modelbest":
            return self._send_modelbest_request(image_base64)
        # 构建请求URL
        api_base = self.provider.api_base or self.provider.get_default_api_base()
        provider_name = self.global_config.get("a_provider", self.global_config.get("provider", "openai"))
        
        if provider_name == "gemini":
            model = self.provider.model or self.provider.get_default_model()
            url = f"{api_base}/models/{model}:generateContent?key={self.provider.api_key}"
        elif provider_name == "zhipu":
            url = f"{api_base}/chat/completions"
        elif provider_name == "ollama":
            url = f"{api_base}/generate"
        elif provider_name == "lmstudio":
            url = f"{api_base}/chat/completions"
        elif provider_name == "mistral":
            try:
                if getattr(self, "_use_mistral_ocr", False):
                    url = f"{api_base}/ocr"
                else:
                    url = f"{api_base}/chat/completions"
            except Exception:
                url = f"{api_base}/chat/completions"
        else:
            url = f"{api_base}/chat/completions"
        
        # 构建请求头和载荷
        headers = self.provider.build_headers()
        payload = self.provider.build_payload(image_base64, prompt)
        try:
            if provider_name == "mistral" and getattr(self, "_use_mistral_ocr", False):
                model_name = self.provider.model or self.provider.get_default_model()
                payload = self._build_mistral_ocr_payload(image_base64, prompt, model_name)
        except Exception:
            pass
        
        response = self.http_client.post(url, headers, json.dumps(payload))
        
        if response['status_code'] != 200:
            raise Exception(f"API请求失败 (状态码: {response['status_code']}): {response['text']}")
        
        return response['text']

    def _send_glm_ocr_request(self, image_base64):
        api_base = self.provider.api_base or self.provider.get_default_api_base()
        api_base = api_base.rstrip("/")
        output_format = getattr(self.provider, "_glm_ocr_output_format", "text_only")
        language = getattr(self.provider, "_glm_ocr_language", "auto")

        if output_format == "with_coordinates":
            url = f"{api_base}/layout_parsing"
            headers = self.provider.build_headers()
            payload = self.provider.build_payload(image_base64, "")
            response = self.http_client.post(url, headers, json.dumps(payload))
        else:
            url = f"{api_base}/files/ocr"
            headers = self.provider.build_headers()
            image_bytes = base64.b64decode(image_base64, validate=False)
            filename, mime = self._glm_ocr_guess_file_info(image_bytes)
            files = {
                "file": {
                    "filename": filename,
                    "content": image_bytes,
                    "content_type": mime
                }
            }
            data = {
                "tool_type": "hand_write",
                "language_type": self._glm_ocr_map_language(language),
                "probability": "false"
            }
            response = self.http_client.post_multipart(url, headers=headers, files=files, data=data)

        if response['status_code'] != 200:
            raise Exception(f"API请求失败 (状态码: {response['status_code']}): {response['text']}")

        return response['text']

    def _glm_ocr_guess_file_info(self, image_bytes):
        ext = "jpg"
        mime = "image/jpeg"
        try:
            if image_bytes[:4] == b"%PDF":
                ext = "pdf"
                mime = "application/pdf"
            elif image_bytes[:3] == b"\xFF\xD8\xFF":
                ext = "jpg"
                mime = "image/jpeg"
            elif image_bytes[:8] == b"\x89PNG\r\n\x1a\n":
                ext = "png"
                mime = "image/png"
            elif image_bytes[:6] in (b"GIF87a", b"GIF89a"):
                ext = "gif"
                mime = "image/gif"
            elif image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
                ext = "webp"
                mime = "image/webp"
        except Exception:
            pass
        return f"umi_ocr.{ext}", mime

    def _glm_ocr_map_language(self, language):
        lang_map = {
            "auto": "AUTO",
            "zh": "CHN_ENG",
            "en": "ENG",
            "ja": "JAP",
            "ko": "KOR",
            "fr": "FRE",
            "de": "GER",
            "es": "SPA",
            "ru": "RUS",
            "ar": "ARA",
        }
        return lang_map.get(language, "CHN_ENG")

    def _build_paddle_optional_payload(self, provider_name, local_cfg):
        """构建PaddleOCR异步API的optionalPayload参数"""
        optional_payload = {}
        common_keys = [
            ("useDocUnwarping", "paddle_use_doc_unwarping"),
            ("useDocOrientationClassify", "paddle_use_doc_orientation_classify"),
        ]
        for api_key, cfg_key in common_keys:
            if cfg_key in local_cfg:
                optional_payload[api_key] = bool(local_cfg[cfg_key])

        if provider_name == "paddle":
            paddle_keys = [
                ("useTextlineOrientation", "paddle_use_textline_orientation"),
            ]
            for api_key, cfg_key in paddle_keys:
                if cfg_key in local_cfg:
                    optional_payload[api_key] = bool(local_cfg[cfg_key])

        elif provider_name in ("paddle_vl_16", "paddle_vl_18"):
            paddle_keys_bool = [
                ("useLayoutDetection", "paddle_use_layout_detection"),
                ("useChartRecognition", "paddle_use_chart_recognition"),
                ("prettifyMarkdown", "paddle_prettify_markdown"),
                ("relevelTitles", "paddle_relevel_titles"),
                ("mergeTables", "paddle_merge_tables"),
            ]
            for api_key, cfg_key in paddle_keys_bool:
                if cfg_key in local_cfg:
                    val = local_cfg[cfg_key]
                    if isinstance(val, bool):
                        optional_payload[api_key] = val
                    elif api_key == "prettifyMarkdown":
                        optional_payload[api_key] = bool(val)
            paddle_keys_num = [
                ("repetitionPenalty", "paddle_repetition_penalty"),
                ("temperature", "paddle_temperature"),
            ]
            for api_key, cfg_key in paddle_keys_num:
                if cfg_key in local_cfg:
                    try:
                        optional_payload[api_key] = float(local_cfg[cfg_key])
                    except (ValueError, TypeError):
                        pass
            # 1.8 独有：PP-DocLayoutV4 页面几何矫正（平移/旋转/错切/透视），置信度或形变角
            # 未达阈值时服务端自动降级。仅发送用户显式设置过的值。
            if provider_name == "paddle_vl_18" and "paddle_use_layout_deform" in local_cfg:
                optional_payload["useLayoutDeform"] = bool(local_cfg["paddle_use_layout_deform"])

        elif provider_name == "pp_structure_v3":
            paddle_keys = [
                ("useTextlineOrientation", "paddle_use_textline_orientation"),
                ("useChartRecognition", "paddle_use_chart_recognition"),
                ("useFormulaRecognition", "paddle_use_formula_recognition"),
                ("useSealRecognition", "paddle_use_seal_recognition"),
            ]
            for api_key, cfg_key in paddle_keys:
                if cfg_key in local_cfg:
                    optional_payload[api_key] = bool(local_cfg[cfg_key])

        return optional_payload

    def _send_paddle_async_request(self, image_base64):
        """PaddleOCR异步API请求：提交任务 → 轮询结果 → 下载解析

        异步模式优化策略：
        1. Umi-OCR的ThreadPoolExecutor已实现多线程并发，多张图片会并发调用此方法
        2. 每张图片独立提交异步job，服务端并行处理
        3. 激进轮询：首次0.2s，逐步退避到1s，尽快拿到结果
        4. 多张图片并发时，服务端并行处理使总体速度不低于同步模式
        """
        provider_name = self.global_config.get("a_provider", self.global_config.get("provider", "paddle"))
        api_base = self.provider.api_base or self.provider.get_default_api_base()
        if not api_base:
            api_base = "https://paddleocr.aistudio-app.com"
        api_base = api_base.rstrip("/")

        job_url = f"{api_base}/api/v2/ocr/jobs"
        model_name = self.provider.model or self.provider.get_default_model()

        local_cfg = getattr(self, "local_config", {}) or {}
        optional_payload = self._build_paddle_optional_payload(provider_name, local_cfg)

        headers = {
            "Authorization": f"Bearer {self.provider.api_key}",
        }

        image_bytes = base64.b64decode(image_base64, validate=False)

        data = {
            "model": model_name,
            "optionalPayload": json.dumps(optional_payload),
        }

        files = {
            "file": {
                "filename": "image.jpg",
                "content": image_bytes,
                "content_type": "image/jpeg",
            }
        }

        submit_resp = self.http_client.post_multipart(job_url, headers=headers, files=files, data=data)

        if submit_resp['status_code'] != 200:
            raise Exception(f"PaddleOCR提交任务失败 (状态码: {submit_resp['status_code']}): {submit_resp['text'][:500]}")

        try:
            submit_data = json.loads(submit_resp['text'])
        except Exception:
            raise Exception(f"PaddleOCR提交任务响应解析失败: {submit_resp['text'][:500]}")

        if submit_data.get('code') != 0:
            raise Exception(f"PaddleOCR提交任务错误: {submit_data.get('msg', submit_resp['text'][:500])}")

        job_id = submit_data.get('data', {}).get('jobId')
        if not job_id:
            raise Exception(f"PaddleOCR未返回jobId: {submit_resp['text'][:500]}")

        timeout = getattr(self.http_client, 'timeout', 30)
        max_wait = max(60, timeout * 4)
        # VL-1.8：服务端需排队，实测提交后约 3~15 分钟才开始处理（处理本身约 1 秒），
        # 排队时长随同时提交的任务数波动。默认超时 30s 时 max_wait 仅 120s，会在排队阶段
        # 误报超时，故对 1.8 单独放宽下限。
        if provider_name == "paddle_vl_18":
            max_wait = max(max_wait, 1800)
        poll_url = f"{job_url}/{job_id}"
        poll_headers = {
            "Authorization": f"Bearer {self.provider.api_key}",
            "Content-Type": "application/json",
        }

        start_ts = time.time()
        result_json_url = None

        poll_intervals = [2.0, 3.0, 5.0]
        poll_count = 0

        while time.time() - start_ts < max_wait:
            try:
                poll_resp = self.http_client.get(poll_url, headers=poll_headers)
            except Exception:
                idx = min(poll_count, len(poll_intervals) - 1)
                time.sleep(poll_intervals[idx])
                poll_count += 1
                continue

            if poll_resp.get('status_code') != 200:
                idx = min(poll_count, len(poll_intervals) - 1)
                time.sleep(poll_intervals[idx])
                poll_count += 1
                continue

            try:
                poll_data = json.loads(poll_resp['text'])
            except Exception:
                idx = min(poll_count, len(poll_intervals) - 1)
                time.sleep(poll_intervals[idx])
                poll_count += 1
                continue

            state = poll_data.get('data', {}).get('state', '')

            if state == 'done':
                result_url_obj = poll_data.get('data', {}).get('resultUrl', {})
                result_json_url = result_url_obj.get('jsonUrl') if isinstance(result_url_obj, dict) else None
                break
            elif state == 'failed':
                error_msg = poll_data.get('data', {}).get('errorMsg', '未知错误')
                raise Exception(f"PaddleOCR解析失败: {error_msg}")
            else:
                idx = min(poll_count, len(poll_intervals) - 1)
                time.sleep(poll_intervals[idx])
                poll_count += 1

        if not result_json_url:
            raise Exception(f"PaddleOCR异步解析超时（{max_wait}s）")

        try:
            jsonl_resp = self.http_client.get(result_json_url)
        except Exception:
            raise Exception("PaddleOCR下载结果失败")

        if jsonl_resp.get('status_code') != 200:
            raise Exception(f"PaddleOCR下载结果失败 (状态码: {jsonl_resp.get('status_code')})")

        jsonl_text = jsonl_resp.get('text', '')
        if not jsonl_text or not jsonl_text.strip():
            raise Exception("PaddleOCR返回结果为空")

        lines = jsonl_text.strip().split('\n')
        all_results = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                line_data = json.loads(line)
                result = line_data.get('result', {})
                all_results.append(result)
            except Exception:
                continue

        if not all_results:
            raise Exception("PaddleOCR解析结果为空")

        if provider_name == "paddle":
            sync_result = {"errorCode": 0, "result": {"ocrResults": []}}
            for r in all_results:
                ocr_res = r.get("ocrResults", [])
                sync_result["result"]["ocrResults"].extend(ocr_res)
            return json.dumps(sync_result, ensure_ascii=False)
        else:
            sync_result = {"errorCode": 0, "result": {"layoutParsingResults": []}}
            for r in all_results:
                layout_res = r.get("layoutParsingResults", [])
                sync_result["result"]["layoutParsingResults"].extend(layout_res)
            return json.dumps(sync_result, ensure_ascii=False)

    def _send_modelbest_request(self, image_base64):
        """面壁智能文档解析：同步优先（单图直出），大图自动转异步任务。

        同步：POST {base}/v1/document-parse（JSON body ≤32MiB，原始图 ≤24MiB）
        异步：POST {base}/v1/document-parse/jobs（multipart）→ 轮询 GET .../jobs/{id}
        """
        api_base = (self.provider.api_base or self.provider.get_default_api_base()).rstrip("/")
        model_name = self.provider.model or self.provider.get_default_model()
        local_cfg = getattr(self, "local_config", {}) or {}
        upright = bool(local_cfg.get("modelbest_upright", True))
        seal = bool(local_cfg.get("modelbest_recognize_seal", True))

        raw_b64 = image_base64
        if isinstance(raw_b64, str) and raw_b64.startswith("data:image"):
            raw_b64 = raw_b64.split(",", 1)[-1]
        image_bytes = base64.b64decode(raw_b64, validate=False)

        # 原始图超过阈值（base64 后逼近 32MiB JSON 上限）时直接走异步
        threshold = getattr(self.provider, "ASYNC_IMAGE_THRESHOLD", 20 * 1024 * 1024)
        if len(image_bytes) <= threshold:
            headers = self.provider.build_headers()
            payload = {
                "model": model_name,
                "image": raw_b64,
                "upright": upright,
                "recognize_seal": seal,
            }
            resp = self.http_client.post(f"{api_base}/v1/document-parse", headers, json.dumps(payload))
            if resp["status_code"] == 200:
                return resp["text"]
            # 体积/格式导致的 400/413 回退异步重试一次；其余错误直接报出
            if resp["status_code"] not in (400, 413):
                raise Exception(f"面壁智能 API请求失败 (状态码: {resp['status_code']}): {resp['text'][:500]}")
        return self._modelbest_async_request(image_bytes, model_name, upright, seal, api_base)

    def _modelbest_async_request(self, image_bytes, model_name, upright, seal, api_base):
        """面壁智能异步任务：multipart 提交 → 轮询至终态 → 返回 job JSON 文本。"""
        headers = {"Authorization": f"Bearer {self.provider.api_key}"}
        files = {
            "file": {
                "filename": "image.jpg",
                "content": image_bytes,
                "content_type": "image/jpeg",
            }
        }
        data = {
            "model": model_name,
            "upright": "true" if upright else "false",
            "recognize_seal": "true" if seal else "false",
        }
        submit_resp = self.http_client.post_multipart(
            f"{api_base}/v1/document-parse/jobs", headers=headers, files=files, data=data
        )
        if submit_resp["status_code"] not in (200, 202):
            raise Exception(f"面壁智能提交任务失败 (状态码: {submit_resp['status_code']}): {submit_resp['text'][:500]}")
        try:
            submit_data = json.loads(submit_resp["text"])
        except Exception:
            raise Exception(f"面壁智能任务响应解析失败: {submit_resp['text'][:300]}")
        job_id = submit_data.get("id")
        if not job_id:
            raise Exception(f"面壁智能未返回任务ID: {submit_resp['text'][:300]}")

        timeout = getattr(self.http_client, "timeout", 30)
        max_wait = max(90, timeout * 4)
        poll_url = f"{api_base}/v1/document-parse/jobs/{job_id}"
        poll_headers = {
            "Authorization": f"Bearer {self.provider.api_key}",
            "Content-Type": "application/json",
        }
        intervals = [1.0, 1.5, 2.0]
        start_ts = time.time()
        poll_count = 0
        while time.time() - start_ts < max_wait:
            idx = min(poll_count, len(intervals) - 1)
            try:
                poll_resp = self.http_client.get(poll_url, headers=poll_headers)
            except Exception:
                time.sleep(intervals[idx])
                poll_count += 1
                continue
            if poll_resp.get("status_code") != 200:
                time.sleep(intervals[idx])
                poll_count += 1
                continue
            try:
                poll_data = json.loads(poll_resp.get("text", ""))
            except Exception:
                time.sleep(intervals[idx])
                poll_count += 1
                continue
            status = poll_data.get("status", "")
            if status == "Success":
                return poll_resp["text"]
            if status in ("Failed", "Cancelled"):
                err = poll_data.get("error") or status
                if isinstance(err, dict):
                    err = err.get("message") or json.dumps(err, ensure_ascii=False)
                label = "解析失败" if status == "Failed" else "已取消"
                raise Exception(f"面壁智能任务{label}: {err}")
            time.sleep(intervals[idx])
            poll_count += 1
        raise Exception(f"面壁智能异步解析超时（{max_wait}s）")

    def _convert_modelbest_page(self, page, output_format):
        """面壁智能：归一化页面 → Umi 结果。

        - markdown：整页 Markdown 单块输出
        - text_only / with_coordinates：直接使用文档解析返回的真实坐标块
          （ocr.blocks[].bbox 为 [x1,y1,x2,y2]，坐标系为 ocr.image_width/height）
        """
        if output_format == "markdown":
            content = ""
            try:
                content = page.get("choices", [{}])[0].get("message", {}).get("content") or ""
            except Exception:
                content = ""
            if not content and isinstance(page.get("markdown"), str):
                content = page["markdown"]
            content = remove_image_tags(content)
            if not content.strip():
                return self._create_empty_result()
            return self._parse_markdown(content)
        return self._parse_modelbest_blocks(page)

    def _parse_modelbest_blocks(self, page):
        """面壁智能：解析真实坐标块。按阅读顺序输出，跳过 failed/skipped 块。"""
        ocr = page.get("ocr") or {}
        blocks = [b for b in (ocr.get("blocks") or []) if isinstance(b, dict)]
        # 结果坐标基于 ocr.image_width/height；若与服务端缩放/旋转后的尺寸不一致，
        # 先线性归一到发送图（processed）坐标系，再统一映射回原图
        ow = float(ocr.get("image_width") or 0)
        oh = float(ocr.get("image_height") or 0)
        proc = self.processed_size or self.original_size
        sx = sy = 1.0
        if proc and ow > 0 and oh > 0 and (abs(proc[0] - ow) > 1 or abs(proc[1] - oh) > 1):
            sx = proc[0] / ow
            sy = proc[1] / oh

        def _order_key(b):
            o = b.get("order")
            return o if isinstance(o, (int, float)) else 10 ** 9

        items = []
        for b in sorted(blocks, key=_order_key):
            if b.get("status") not in (None, "", "ok"):
                continue  # failed / skipped_no_vlm / skipped_seal
            text = str(b.get("content") or "").strip()
            if not text:
                continue
            bbox = b.get("bbox")
            if not (isinstance(bbox, (list, tuple)) and len(bbox) == 4):
                regions = b.get("regions")
                if isinstance(regions, list) and regions and isinstance(regions[0], (list, tuple)) and len(regions[0]) == 4:
                    bbox = regions[0]
                else:
                    continue
            try:
                x1, y1, x2, y2 = [float(v) for v in bbox]
            except Exception:
                continue
            box = [
                [x1 * sx, y1 * sy],
                [x2 * sx, y1 * sy],
                [x2 * sx, y2 * sy],
                [x1 * sx, y2 * sy],
            ]
            items.append({
                "text": text,
                "box": self._map_coordinates_to_original(box),
                "score": 1.0,
            })
        if not items:
            return self._create_empty_result()
        return {"code": 100, "data": items}

    def fetch_provider_models(self, provider=None):
        """拉取平台在线模型列表（供按钮钩子与脚本复用）。

        provider 为空时拉取当前选中的服务商；返回 {provider: {...结果...}}。
        """
        try:
            from .model_lists import fetch_all_configured, read_saved_ui_settings
        except Exception as e:
            raise Exception(f"模型列表模块加载失败: {e}")
        settings = read_saved_ui_settings()
        if provider is None:
            provider = self.global_config.get("a_provider", self.global_config.get("provider"))
        providers = [provider] if provider else None
        return fetch_all_configured(providers=providers, settings=settings)

    def _send_nvidia_nim_request(self, image_base64, prompt):
        """NVIDIA NIM请求：支持200直接返回和202异步轮询两种模式

        NVIDIA NIM API可能返回：
        - 200：直接返回结果
        - 202：结果待定，需用requestId轮询 GET /v1/status/{requestId}
        """
        api_base = self.provider.api_base or self.provider.get_default_api_base()
        if not api_base:
            api_base = "https://integrate.api.nvidia.com/v1"
        api_base = api_base.rstrip("/")

        url = f"{api_base}/chat/completions"
        headers = self.provider.build_headers()
        payload = self.provider.build_payload(image_base64, prompt)

        response = self.http_client.post(url, headers, json.dumps(payload))

        status_code = response.get('status_code', 0)

        if status_code == 200:
            return response.get('text', '')

        elif status_code == 202:
            try:
                resp_data = json.loads(response.get('text', '{}'))
            except Exception:
                raise Exception(f"NVIDIA NIM返回202但响应解析失败: {response.get('text', '')[:500]}")

            request_id = resp_data.get('requestId') or resp_data.get('request_id')
            if not request_id:
                raise Exception(f"NVIDIA NIM返回202但未找到requestId: {response.get('text', '')[:500]}")

            poll_url = f"{api_base}/status/{request_id}"
            poll_headers = {
                "Authorization": f"Bearer {self.provider.api_key}",
                "accept": "application/json",
            }

            timeout = getattr(self.http_client, 'timeout', 30)
            max_wait = max(60, timeout * 4)
            start_ts = time.time()

            poll_intervals = [0.5, 1.0, 1.0, 2.0]
            poll_count = 0

            while time.time() - start_ts < max_wait:
                idx = min(poll_count, len(poll_intervals) - 1)
                time.sleep(poll_intervals[idx])
                poll_count += 1

                try:
                    poll_resp = self.http_client.get(poll_url, headers=poll_headers)
                except Exception:
                    continue

                poll_status = poll_resp.get('status_code', 0)

                if poll_status == 200:
                    return poll_resp.get('text', '')
                elif poll_status == 202:
                    continue
                elif poll_status == 422:
                    raise Exception(f"NVIDIA NIM轮询失败(422): {poll_resp.get('text', '')[:500]}")
                elif poll_status == 500:
                    raise Exception(f"NVIDIA NIM服务错误(500): {poll_resp.get('text', '')[:500]}")
                else:
                    continue

            raise Exception(f"NVIDIA NIM异步请求超时（{max_wait}s）")

        else:
            raise Exception(f"NVIDIA NIM请求失败 (状态码: {status_code}): {response.get('text', '')[:500]}")

    def _send_mineru_request(self, image_base64):
        api_base = self.provider.api_base or self.provider.get_default_api_base()
        if not api_base:
            api_base = "https://mineru.net/api/v4"
        api_base = api_base.rstrip("/")

        image_bytes = base64.b64decode(image_base64, validate=False)
        ext = self._mineru_guess_extension(image_bytes)
        file_name = f"umi_ocr_{int(time.time() * 1000)}.{ext}"
        data_id = f"umi_ocr_{int(time.time() * 1000)}"

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.provider.api_key}",
        }
        user_token = self.global_config.get("mineru_user_token", "")
        if isinstance(user_token, str) and user_token.strip():
            headers["token"] = user_token.strip()

        model_version = self.provider.model or self.provider.get_default_model() or "vlm"

        create_url = f"{api_base}/file-urls/batch"
        local_lang = None
        try:
            local_lang = getattr(self, "local_config", {}).get("language")
        except Exception:
            local_lang = None
        lang_map = {
            "auto": "ch",
            "zh": "ch",
            "en": "en",
            "ja": "japan",
            "ko": "korean",
            "fr": "french",
            "de": "german",
            "es": "es",
            "ru": "ru",
            "ar": "ar",
        }
        mineru_language = lang_map.get(local_lang, "ch")
        is_ocr_flag = True
        try:
            if str(ext).lower() == "pdf":
                is_ocr_flag = False
        except Exception:
            pass
        enable_formula = True
        enable_table = True
        try:
            local_cfg = getattr(self, "local_config", {}) or {}
            enable_formula = local_cfg.get("mineru_enable_formula", True)
            enable_table = local_cfg.get("mineru_enable_table", True)
        except Exception:
            pass
        create_payload = {
            "enable_formula": enable_formula,
            "enable_table": enable_table,
            "language": mineru_language,
            "files": [{
                "name": file_name,
                "data_id": data_id,
                "is_ocr": is_ocr_flag,
            }],
            "model_version": model_version,
        }
        create_resp = self.http_client.post(create_url, headers, json.dumps(create_payload))
        if create_resp["status_code"] != 200:
            raise Exception(f"MinerU 获取上传链接失败 (状态码: {create_resp['status_code']}): {create_resp['text']}")

        try:
            create_data = json.loads(create_resp["text"])
        except Exception:
            raise Exception(f"MinerU 获取上传链接失败: {create_resp['text']}")

        if isinstance(create_data, dict) and create_data.get("code") not in (0, "0", None):
            raise Exception(f"MinerU 获取上传链接失败: {create_data.get('msg') or create_resp['text']}")

        batch_id = None
        file_url = None
        if isinstance(create_data, dict):
            d = create_data.get("data")
            if isinstance(d, dict):
                batch_id = d.get("batch_id") or d.get("batchId")
                urls = d.get("file_urls") or d.get("fileUrls") or d.get("urls")
                if isinstance(urls, list) and urls:
                    file_url = urls[0]
        if not batch_id or not file_url:
            raise Exception(f"MinerU 获取上传链接返回异常: {create_resp['text']}")

        def _mineru_put_presigned(upload_url, body_bytes):
            import http.client
            import ssl
            from urllib.parse import urlparse

            u = urlparse(upload_url)
            if u.scheme not in ("http", "https") or not u.netloc:
                raise Exception(f"MinerU 上传链接非法: {upload_url}")

            path = u.path or "/"
            if u.query:
                path = f"{path}?{u.query}"

            timeout = getattr(self.http_client, "timeout", 30)
            if u.scheme == "https":
                ctx = ssl._create_unverified_context()
                conn = http.client.HTTPSConnection(u.netloc, timeout=timeout, context=ctx)
            else:
                conn = http.client.HTTPConnection(u.netloc, timeout=timeout)

            try:
                conn.request("PUT", path, body=body_bytes, headers={"Content-Length": str(len(body_bytes))})
                resp = conn.getresponse()
                resp_bytes = resp.read()
                status = getattr(resp, "status", None) or resp.getcode()
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

            try:
                resp_text = resp_bytes.decode("utf-8")
            except Exception:
                try:
                    resp_text = resp_bytes.decode("latin-1")
                except Exception:
                    resp_text = resp_bytes.decode("utf-8", errors="ignore")

            return {"status_code": status, "text": resp_text}

        upload_resp = _mineru_put_presigned(file_url, image_bytes)
        if upload_resp["status_code"] not in (200, 201, 204):
            raise Exception(f"MinerU 上传文件失败 (状态码: {upload_resp['status_code']}): {upload_resp['text']}")

        max_wait = max(60, int(getattr(self.http_client, "timeout", 30)) * 3)
        poll_url = f"{api_base}/extract-results/batch/{batch_id}"
        start_ts = time.time()
        last_text = ""
        while time.time() - start_ts < max_wait:
            poll_resp = self.http_client.get(poll_url, headers=headers)
            last_text = poll_resp.get("text", "") if isinstance(poll_resp, dict) else ""
            if poll_resp.get("status_code") != 200:
                time.sleep(0.8)
                continue
            try:
                poll_data = json.loads(last_text) if isinstance(last_text, str) else last_text
            except Exception:
                time.sleep(0.8)
                continue

            if isinstance(poll_data, dict) and poll_data.get("code") not in (0, "0", None):
                raise Exception(f"MinerU 解析失败: {poll_data.get('msg') or last_text}")

            data = poll_data.get("data") if isinstance(poll_data, dict) else None
            if isinstance(data, dict):
                extract_result = data.get("extract_result") or data.get("extractResult")
                if isinstance(extract_result, list) and extract_result:
                    item = extract_result[0]
                    if isinstance(item, dict):
                        state = item.get("state")
                        if state == "done":
                            full_zip_url = item.get("full_zip_url") or item.get("fullZipUrl")
                            if isinstance(full_zip_url, str) and full_zip_url.strip():
                                zip_resp = self.http_client.get_bytes(full_zip_url.strip(), headers=None)
                                if not isinstance(zip_resp, dict) or zip_resp.get("status_code") != 200:
                                    raise Exception(f"MinerU 下载结果失败 (状态码: {zip_resp.get('status_code') if isinstance(zip_resp, dict) else None})")
                                zip_bytes = zip_resp.get("data", b"")
                                md_text = self._mineru_extract_markdown_from_zip(zip_bytes)
                                if isinstance(md_text, str) and md_text.strip():
                                    md_text = remove_image_tags(md_text)
                                    md_text = re.sub(r"!\[[^\]]*?\]\([^\)]*?\)", "", md_text)
                                    md_text = re.sub(r"\n{3,}", "\n\n", md_text).strip()
                                    return md_text
                                raise Exception("MinerU 解析结果中未找到 full.md")
                        if state == "failed":
                            err_msg = item.get("err_msg") or item.get("errMsg") or ""
                            raise Exception(f"MinerU 解析失败: {err_msg or last_text}")
                        time.sleep(0.8)
                        continue

                results = data.get("results")
                if isinstance(results, list) and results:
                    first = results[0]
                    if isinstance(first, dict) and isinstance(first.get("md_content"), str) and first["md_content"].strip():
                        md_text = first["md_content"]
                        md_text = remove_image_tags(md_text)
                        md_text = re.sub(r"!\[[^\]]*?\]\([^\)]*?\)", "", md_text)
                        md_text = re.sub(r"\n{3,}", "\n\n", md_text).strip()
                        return md_text

            time.sleep(0.8)

        raise Exception(f"MinerU 解析超时（{max_wait}s）: {last_text[:500]}")

    def _mineru_extract_markdown_from_zip(self, zip_bytes):
        import zipfile
        if not isinstance(zip_bytes, (bytes, bytearray)) or not zip_bytes:
            return ""
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
            target = None
            for n in names:
                if n.endswith("/full.md") or n == "full.md":
                    target = n
                    break
            if not target:
                for n in names:
                    if n.lower().endswith(".md"):
                        target = n
                        break
            if not target:
                return ""
            data = zf.read(target)
            try:
                return data.decode("utf-8")
            except Exception:
                try:
                    return data.decode("utf-8", errors="ignore")
                except Exception:
                    return ""

    def _mineru_guess_extension(self, image_bytes):
        try:
            if image_bytes[:4] == b"%PDF":
                return "pdf"
            if image_bytes[:3] == b"\xFF\xD8\xFF":
                return "jpg"
            if image_bytes[:8] == b"\x89PNG\r\n\x1a\n":
                return "png"
            if image_bytes[:6] in (b"GIF87a", b"GIF89a"):
                return "gif"
            if image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
                return "webp"
        except Exception:
            pass
        return "jpg"

    def _parse_mistral_response(self, response_text):
        if not response_text or not response_text.strip():
            raise Exception("解析Mistral响应失败: 服务器返回了空响应。")
        try:
            data = json.loads(response_text)
            if isinstance(data, dict):
                if "error" in data:
                    msg = data["error"].get("message", str(data["error"]))
                    raise Exception(f"API返回错误: {msg}")
                if isinstance(data.get("pages"), list):
                    parts = []
                    for p in data["pages"]:
                        if isinstance(p, dict):
                            md = p.get("markdown")
                            if isinstance(md, str) and md.strip():
                                parts.append(md.strip())
                            if parts:
                                return "\n\n".join(parts)
                if isinstance(data.get("markdown"), str):
                    return data["markdown"]
                if isinstance(data.get("result"), dict):
                    md = data["result"].get("markdown")
                    if isinstance(md, str):
                        return md
                if isinstance(data.get("content"), str):
                    return data["content"]
            return response_text
        except Exception as e:
            raise Exception(f"解析Mistral响应失败: {str(e)}")

    def _build_mistral_ocr_payload(self, image_base64, prompt, model_name):
        mime = "image/jpeg"
        try:
            b = base64.b64decode(image_base64, validate=False)
            if b[:3] == b"\xFF\xD8\xFF":
                mime = "image/jpeg"
            elif b[:8] == b"\x89PNG\r\n\x1a\n":
                mime = "image/png"
            elif b[:6] in (b"GIF87a", b"GIF89a"):
                mime = "image/gif"
            elif b[:4] == b"RIFF" and b[8:12] == b"WEBP":
                mime = "image/webp"
        except Exception:
            pass
        return {
            "model": model_name,
            "document": {
                "type": "image_url",
                "image_url": f"data:{mime};base64,{image_base64}"
            },
            "include_image_base64": True
        }
    
    def _convert_to_umi_format(self, content, config):
        """转换为Umi格式"""
        output_format = config.get("output_format", "text_only")
        provider_name = self.global_config.get("a_provider", self.global_config.get("provider", "openai"))

        # 面壁智能：文档解析返回归一化页面字典，按输出格式分别消费
        if provider_name == "modelbest" and isinstance(content, dict) and "__modelbest__" in content:
            return self._convert_modelbest_page(content["__modelbest__"], output_format)

        if provider_name == "mineru":
            return self._parse_text_only(content)

        if output_format == "with_coordinates":
            return self._parse_text_with_coordinates(content)
        elif output_format == "markdown":
            return self._parse_markdown(content)
        else:
            return self._parse_text_only(content)

    def _extract_json_from_text(self, content):
        """从混杂文本中尽力提取JSON块（支持代码块与原始文本）"""
        try:
            if not isinstance(content, str):
                content = str(content)
            s = content.strip()
            # 1) 直接是JSON
            if s.startswith('{'):
                return json.loads(s)
            # 2) 代码块中的JSON
            m = re.search(r"```(?:json|JSON)?\s*(\{[\s\S]*?\})\s*```", content)
            if m:
                return json.loads(m.group(1))
            # 3) 文本里第一段花括号内容
            m2 = re.search(r"(\{[\s\S]*\})", content)
            if m2:
                candidate = m2.group(1)
                return json.loads(candidate)
        except Exception:
            return None
        return None

    def _parse_text_with_coordinates(self, content):
        """解析带坐标的文本"""
        try:
            # 确保content是字符串，但要正确处理不同类型
            if isinstance(content, list):
                # 如果是列表，尝试提取文本内容
                text_parts = []
                for item in content:
                    if isinstance(item, str):
                        text_parts.append(item)
                    elif isinstance(item, dict) and "text" in item:
                        text_parts.append(item["text"])
                    else:
                        text_parts.append(str(item))
                content = ' '.join(text_parts)
            elif isinstance(content, dict):
                # 如果是字典，尝试提取text字段
                if "text" in content:
                    content = content["text"]
                else:
                    content = str(content)
            elif not isinstance(content, str):
                content = str(content)
            
            # 尝试提取JSON（支持代码块与混杂文本）
            data = self._extract_json_from_text(content)
            if isinstance(data, dict):
                texts = None
                if "texts" in data and isinstance(data["texts"], list):
                    texts = data["texts"]
                elif "data" in data and isinstance(data["data"], dict) and "texts" in data["data"]:
                    texts = data["data"]["texts"]
                elif "result" in data and isinstance(data["result"], dict) and "texts" in data["result"]:
                    texts = data["result"]["texts"]
                
                if texts:
                    result_data = []
                    for item in texts:
                        box = None
                        if isinstance(item, dict):
                            box = (
                                item.get("box")
                                or item.get("box_2d")
                                or item.get("bbox")
                                or item.get("rect")
                                or item.get("points")
                                or item.get("polygon")
                            )
                        if box is not None:
                            mapped_box = self._map_coordinates_to_original(box)
                            result_data.append({
                                "text": item.get("text", ""),
                                "box": mapped_box,
                                "score": float(item.get("score", 1.0))
                            })
                    
                    if result_data:
                        return {"code": 100, "data": result_data}
                    else:
                        return self._create_empty_result()
            
            # 如果不是JSON格式，尝试解析纯文本
            return self._parse_text_only(content)
            
        except Exception:
            # 解析失败，当作纯文本处理
            return self._parse_text_only(content)
    
    def _map_coordinates_to_original(self, box):
        """将坐标映射回原始图像尺寸，并统一为四点多边形。
        兼容：四数数组(xywh/xyxy)、点集、多矩形数组、字典矩形与字符串格式。
        """
        # 推断处理后尺寸（允许原始尺寸缺失时仍做形状归一化）
        proc_w, proc_h = None, None
        if self.processed_size:
            proc_w, proc_h = self.processed_size
        elif self.scale_ratio and self.original_size:
            proc_w = int(self.original_size[0] * self.scale_ratio)
            proc_h = int(self.original_size[1] * self.scale_ratio)
        elif self.original_size:
            proc_w, proc_h = self.original_size
        
        def clamp_xy(x, y):
            x = int(round(x))
            y = int(round(y))
            if self.original_size:
                x = max(0, min(x, self.original_size[0]))
                y = max(0, min(y, self.original_size[1]))
            return [x, y]
        
        def map_point(x, y):
            # 归一化坐标（0..1）需要尺寸才能映射
            if proc_w is not None and proc_h is not None and 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0:
                x = x * proc_w
                y = y * proc_h
            # 映射回原图尺寸（如果曾缩放）
            if self.scale_ratio and self.scale_ratio != 1.0:
                x = x / self.scale_ratio
                y = y / self.scale_ratio
            return clamp_xy(x, y)
        
        def poly_from_xywh(x, y, w, h):
            p1 = map_point(x, y)
            p2 = map_point(x + w, y)
            p3 = map_point(x + w, y + h)
            p4 = map_point(x, y + h)
            return [p1, p2, p3, p4]
        
        def poly_from_xyxy(x1, y1, x2, y2):
            p1 = map_point(x1, y1)
            p2 = map_point(x2, y1)
            p3 = map_point(x2, y2)
            p4 = map_point(x1, y2)
            return [p1, p2, p3, p4]
        
        def try_numbers_4(vals):
            x1, y1, a, b = vals
            # 判定 [x1,y1,x2,y2] vs [x,y,w,h]
            if proc_w is not None and proc_h is not None:
                if (a > proc_w or b > proc_h) or (x1 + a > proc_w or y1 + b > proc_h):
                    return poly_from_xyxy(x1, y1, a, b)
                return poly_from_xywh(x1, y1, a, b)
            if a > x1 and b > y1:
                return poly_from_xyxy(x1, y1, a, b)
            return poly_from_xywh(x1, y1, a, b)
        
        def union_rect(polys):
            xs = [p[0] for poly in polys for p in poly]
            ys = [p[1] for poly in polys for p in poly]
            if not xs or not ys:
                return None
            return poly_from_xyxy(min(xs), min(ys), max(xs), max(ys))
        
        try:
            # 字符串：提取数字
            if isinstance(box, str):
                nums = re.findall(r"-?\d+\.?\d*", box)
                nums = [float(n) for n in nums]
                if len(nums) == 4:
                    return try_numbers_4(nums)
                if len(nums) == 8:
                    pts = [[nums[i], nums[i+1]] for i in range(0, 8, 2)]
                    return [map_point(p[0], p[1]) for p in pts]
                return box
        
            # 字典：优先 points/polygon/box，其次矩形键
            if isinstance(box, dict):
                pts = box.get('points') or box.get('polygon') or box.get('box')
                if isinstance(pts, (list, tuple)) and len(pts) >= 4 and all(isinstance(p, (list, tuple)) and len(p) >= 2 for p in pts):
                    # 如果点数超过4个，按外接矩形归一
                    if len(pts) > 4:
                        xs = [p[0] for p in pts]
                        ys = [p[1] for p in pts]
                        return poly_from_xyxy(min(xs), min(ys), max(xs), max(ys))
                    return [map_point(p[0], p[1]) for p in pts[:4]]
                x = box.get('left', box.get('x'))
                y = box.get('top', box.get('y'))
                w = box.get('width', box.get('w'))
                h = box.get('height', box.get('h'))
                if all(v is not None for v in (x, y, w, h)):
                    return poly_from_xywh(x, y, w, h)
                # 支持 {x1,y1,x2,y2}
                x1 = box.get('x1'); y1 = box.get('y1'); x2 = box.get('x2'); y2 = box.get('y2')
                if all(v is not None for v in (x1, y1, x2, y2)):
                    return poly_from_xyxy(x1, y1, x2, y2)
                return box
        
            # 列表/元组：多种形状
            if isinstance(box, (list, tuple)):
                # 多个矩形 [[x1,y1,x2,y2], ...] 或 [[x,y,w,h], ...]
                if len(box) >= 1 and all(isinstance(b, (list, tuple)) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b) for b in box):
                    polys = [try_numbers_4(list(b)) for b in box]
                    merged = union_rect(polys)
                    return merged or polys[0]
                # 四点坐标 [[x,y],...]
                if len(box) == 4 and all(isinstance(p, (list, tuple)) and len(p) == 2 for p in box):
                    return [map_point(p[0], p[1]) for p in box]
                # 扁平四数或八数
                if len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
                    return try_numbers_4(list(box))
                if len(box) == 8 and all(isinstance(v, (int, float)) for v in box):
                    pts = [[box[i], box[i+1]] for i in range(0, 8, 2)]
                    return [map_point(p[0], p[1]) for p in pts]
                # 超过4个点的点集 -> 外接矩形
                if all(isinstance(p, (list, tuple)) and len(p) >= 2 for p in box):
                    xs = [p[0] for p in box]
                    ys = [p[1] for p in box]
                    return poly_from_xyxy(min(xs), min(ys), max(xs), max(ys))
        
            # 其他情况：直接返回原值
            return box
        except Exception:
            return box
    
    def _generate_estimated_boxes(self, lines):
        """为纯文本生成估算的边界框"""
        # 使用简化的计算以提高速度
        img_width, img_height = self.original_size if self.original_size else (800, 600)
        
        # 预计算常量
        line_height = min(30, img_height // max(len(lines), 1))
        margin_left = int(img_width * 0.05)
        margin_top = int(img_height * 0.05)
        max_width = int(img_width * 0.9)
        
        result_data = []
        y_offset = margin_top
        
        for line in lines:
            # 简化的宽度计算
            text_width = min(len(line) * 12, max_width)  # 减少字符宽度计算
            
            # 直接创建边界框
            box = [
                [margin_left, y_offset],
                [margin_left + text_width, y_offset],
                [margin_left + text_width, y_offset + line_height],
                [margin_left, y_offset + line_height]
            ]
            
            result_data.append({"text": line, "box": box, "score": 1.0})
            y_offset += int(line_height * 1.2)
        
        return result_data
    
    def _parse_text_only(self, content):
        """解析纯文本"""
        # 确保content是字符串，但要正确处理不同类型
        if isinstance(content, list):
            # 如果是列表，尝试提取文本内容
            text_parts = []
            for item in content:
                if isinstance(item, str):
                    text_parts.append(item)
                elif isinstance(item, dict) and "text" in item:
                    text_parts.append(item["text"])
                else:
                    text_parts.append(str(item))
            content = ' '.join(text_parts)
        elif isinstance(content, dict):
            # 如果是字典，尝试提取text字段
            if "text" in content:
                content = content["text"]
            else:
                content = str(content)
        elif not isinstance(content, str):
            content = str(content)
            
        # 清理内容
        content = content.strip()
        
        if not content:
            return self._create_empty_result()
        
        # 按行分割文本
        lines = [line.strip() for line in content.split('\n') if line.strip()]
        
        if not lines:
            return self._create_empty_result()
        
        # 生成估算的边界框
        result_data = self._generate_estimated_boxes(lines)
        
        return {"code": 100, "data": result_data}
    
    def _parse_markdown(self, content):
        """解析为Markdown格式，包装为Umi-OCR兼容的列表格式"""
        if isinstance(content, list):
            text_parts = []
            for item in content:
                if isinstance(item, str):
                    text_parts.append(item)
                elif isinstance(item, dict) and "text" in item:
                    text_parts.append(item["text"])
                else:
                    text_parts.append(str(item))
            content = '\n'.join(text_parts)
        elif isinstance(content, dict):
            if "text" in content:
                content = content["text"]
            elif "markdown" in content:
                content = content["markdown"]
            else:
                content = str(content)
        elif not isinstance(content, str):
            content = str(content)
        
        content = content.strip()
        
        if not content:
            return self._create_empty_result()
        
        img_width, img_height = self.original_size if self.original_size else (800, 600)
        margin = 5
        box = [
            [margin, margin],
            [img_width - margin, margin],
            [img_width - margin, img_height - margin],
            [margin, img_height - margin]
        ]
        result_data = [{"text": content, "box": box, "score": 1.0}]
        return {"code": 100, "data": result_data}
    
    def _create_empty_result(self):
        """创建空结果"""
        return {"code": 101, "data": ""}
    
    def _create_error_result(self, error_msg):
        """创建错误结果"""
        return {"code": 102, "data": f"[Error] {error_msg}"}

    def _sanitize_ocr_result(self, result):
        """统一清理OCR返回结果中的文本内容，不改变原有返回结构。"""
        if not isinstance(result, dict):
            return result
        if "data" not in result:
            return result

        output_format = getattr(self, '_current_output_format', 'text_only')

        if output_format == 'markdown':
            return result

        data = result.get("data")
        if isinstance(data, str):
            result["data"] = remove_hash_symbol(data)
            return result

        if isinstance(data, list):
            sanitized = []
            for item in data:
                if isinstance(item, dict):
                    new_item = dict(item)
                    if "text" in new_item:
                        new_item["text"] = remove_hash_symbol(new_item.get("text", ""))
                    sanitized.append(new_item)
                elif isinstance(item, str):
                    sanitized.append(remove_hash_symbol(item))
                else:
                    sanitized.append(item)
            result["data"] = sanitized
            return result

        return result



# ============================================================
# =============== 模型列表拉取钩子（按钮联动） ===============
# ============================================================
# 全局设置中的"拉取模型列表"按钮通过 QML callPy("ocr", "aioFetchModels") 触发，
# 该调用落到 Umi-OCR 核心的 MissionOCR 对象上。插件在导入时把拉取方法挂载到
# MissionOCR（猴子补丁），从而无需改动 Umi-OCR 核心代码。
# 注意：按钮文案点击后调用字符串形式的 onClicked 需要 Umi-OCR 的 Configs.qml
# 支持字符串分发（安装检测见 ai_ocr_config.CORE_SUPPORTS_BTN_CALL），不支持时
# 按钮不渲染，用户可通过"刷新模型列表.bat"脚本离线拉取（重启后生效）。

_FETCH_NOTIFIER = None  # 主线程通知器（弹窗 + 下拉菜单热刷新）


def _capture_qmlapp():
    """尝试从 Qt 顶层对象中找到 qmlapp Item（含 globalConfigs 属性）。

    插件导入发生在 GlobalConfigs 初始化期间，主窗口已创建，通常可成功捕获；
    失败时返回 None（钩子仍可拉取并写缓存，仅无弹窗与热刷新）。
    注意：用 metaObject().indexOfProperty 判断属性存在——对象型 var 属性经
    property() 取值在不同 PySide2 版本行为不一，元对象查询最稳。
    """
    try:
        from PySide2.QtGui import QGuiApplication

        def _walk(obj, depth=0):
            if obj is None or depth > 6:
                return None
            try:
                if obj.metaObject().indexOfProperty("globalConfigs") >= 0:
                    return obj
            except Exception:
                pass
            for child in obj.children():
                found = _walk(child, depth + 1)
                if found is not None:
                    return found
            return None

        for top in QGuiApplication.topLevelObjects():
            found = _walk(top)
            if found is not None:
                return found
    except Exception:
        pass
    return None


def _install_fetch_hooks():
    """把 aioFetchModels / aioFetchAllModels 挂载到 MissionOCR（幂等）。"""
    global _FETCH_NOTIFIER
    try:
        from py_src.mission.mission_ocr import MissionOCR
    except Exception:
        return False
    if getattr(MissionOCR, "_aio_fetch_hooks", False):
        return True

    # 主线程通知器：拉取在后台线程执行，弹窗/刷新经队列回到主线程
    try:
        from PySide2.QtCore import QObject, Slot

        class _AioFetchNotifier(QObject):
            @Slot(str, str)
            def notify(self, title, msg):
                try:
                    qmlapp = _AIOCR_QMLAPP[0]
                    if qmlapp is not None:
                        popup = qmlapp.property("popup")
                        if popup is not None:
                            popup.message(title, msg, "")
                except Exception:
                    pass

            @Slot()
            def refreshDropdowns(self):
                try:
                    qmlapp = _AIOCR_QMLAPP[0]
                    if qmlapp is None:
                        return
                    gc = qmlapp.property("globalConfigs")
                    if gc is None:
                        return
                    from .ai_ocr_config import rebuild_model_options, globalOptions
                    # 依据最新缓存/设置重建各平台候选列表（在线列表强制优先）
                    rebuild_model_options()
                    # var 属性从 Python 读出是 QJSValue；链式赋值不可用（AttributeError
                    # 被吞掉导致刷新空转），必须 toVariant -> 改 -> setProperty 整表写回
                    cur = gc.property("configDict")
                    full = cur.toVariant() if hasattr(cur, "toVariant") else dict(cur or {})
                    full["ocr"] = globalOptions
                    gc.setProperty("configDict", full)
                    qmlapp.property("pubSub").publish_("<<settingsReload>>", [])
                except Exception as e:
                    print(f"[AIOCR] 下拉菜单热刷新失败（重启后生效）: {e}")

        _FETCH_NOTIFIER = _AioFetchNotifier()
    except Exception:
        _FETCH_NOTIFIER = None

    # callPy 以 method(*args) 方式调用（实例属性函数无自动绑定），故为无参函数
    def aioFetchModels():
        return _aio_fetch_async(current_only=True)

    def aioFetchAllModels():
        return _aio_fetch_async(current_only=False)

    MissionOCR.aioFetchModels = aioFetchModels
    MissionOCR.aioFetchAllModels = aioFetchAllModels
    MissionOCR._aio_fetch_hooks = True
    return True


# qmlapp 引用（列表包装以便模块内可变）；hooks 安装时尝试捕获
_AIOCR_QMLAPP = [None]


def _aio_notify_fetch(title, msg):
    """（模块级）经主线程通知器弹窗提示；通知器不可用时退化为控制台输出。"""
    try:
        from PySide2.QtCore import QMetaObject, Q_ARG, Qt
        if _FETCH_NOTIFIER is not None:
            QMetaObject.invokeMethod(_FETCH_NOTIFIER, "notify", Qt.QueuedConnection,
                                     Q_ARG(str, title), Q_ARG(str, msg))
    except Exception:
        print(f"[AIOCR] {title}: {msg}")


def _aio_refresh_dropdowns():
    """（模块级）重新赋值 configDict.ocr 并触发设置页重载，使下拉菜单即时更新。"""
    try:
        from PySide2.QtCore import QMetaObject, Qt
        if _FETCH_NOTIFIER is not None:
            QMetaObject.invokeMethod(_FETCH_NOTIFIER, "refreshDropdowns", Qt.QueuedConnection)
    except Exception:
        pass


def _aio_fetch_async(current_only):
    """后台线程拉取模型列表；完成后弹窗汇总并热刷新下拉菜单。"""
    try:
        from .model_lists import fetch_all_configured, read_saved_ui_settings, PROVIDER_LIST_RULES
    except Exception as e:
        print(f"[AIOCR] 模型列表模块加载失败: {e}")
        return f"[Error] 模型列表模块加载失败: {e}"

    def _worker():
        providers = None
        if current_only:
            try:
                settings = read_saved_ui_settings()
                current = settings.get("a_provider", "")
                if current and PROVIDER_LIST_RULES.get(current):
                    providers = [current]
            except Exception:
                providers = None
        try:
            results = fetch_all_configured(providers=providers)
        except Exception as e:
            _aio_notify_fetch("拉取模型列表失败", str(e))
            return
        ok_lines, bad_lines = [], []
        for p, info in results.items():
            name = info.get("name", p)
            if info.get("ok"):
                ok_lines.append(f"✅ {name}: {len(info['models'])} 个模型")
            else:
                bad_lines.append(f"➖ {name}: {info.get('error', '失败')}")
        summary = "\n".join(ok_lines + bad_lines) if (ok_lines or bad_lines) else "没有可拉取的平台（请先配置API密钥或自定义API地址）"
        title = "模型列表已更新" if ok_lines else "模型列表拉取结果"
        if bad_lines and not ok_lines:
            _aio_notify_fetch("模型列表拉取结果", summary)
            return
        _aio_notify_fetch(title, summary + "\n\n下拉菜单已即时刷新；其他页面的设置稍后自动更新。")
        _aio_refresh_dropdowns()

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return "[Success]"


# 本进程内已尝试过自动补拉的服务商（每平台仅一次，避免反复打扰）
_AUTO_FETCHED_PROVIDERS = set()


def _auto_fetch_missing_models(provider):
    """引擎启动后后台补拉一次该服务商的在线模型列表（尚无缓存时才拉，失败静默）。

    下拉菜单默认展示"精选 + 缓存 + 已存值"；此函数让新配置的平台（如自定义 OpenAI
    兼容反代）在首次"应用修改"后无需手动点按钮即获得在线列表。每平台每进程仅尝试一次。
    """
    try:
        if not provider or provider in _AUTO_FETCHED_PROVIDERS:
            return
        from .model_lists import PROVIDER_LIST_RULES, load_model_list_cache, fetch_all_configured
        if not PROVIDER_LIST_RULES.get(provider):
            return
        _AUTO_FETCHED_PROVIDERS.add(provider)
        if provider in load_model_list_cache():
            return  # 已有缓存，不打扰

        def _worker():
            try:
                results = fetch_all_configured(providers=[provider])
                info = results.get(provider) or {}
                if info.get("ok"):
                    _aio_notify_fetch(
                        "模型列表已自动获取",
                        f"{info.get('name', provider)}: {len(info['models'])} 个模型已加入下拉菜单。"
                    )
                    _aio_refresh_dropdowns()
            except Exception:
                pass  # 自动补拉失败静默：下拉仍可用精选/自定义，可手动点按钮重试

        threading.Thread(target=_worker, daemon=True).start()
    except Exception:
        pass


def _aio_startup_hooks():
    """插件导入时的钩子装配：捕获 qmlapp + 挂载 MissionOCR 方法。"""
    try:
        _AIOCR_QMLAPP[0] = _capture_qmlapp()
    except Exception:
        _AIOCR_QMLAPP[0] = None
    try:
        _install_fetch_hooks()
    except Exception:
        pass


_aio_startup_hooks()

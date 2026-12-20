# Umi-OCR AI OCR Plugin

[中文](README.md) | **English**

[![GitHub stars](https://img.shields.io/github/stars/hiroi-sora/Umi-OCR?style=social)](https://github.com/hiroi-sora/Umi-OCR)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/)
[![Multi-AI](https://img.shields.io/badge/AI-Multi--Provider-orange.svg)]()

---

## Overview

This plugin adds **31 mainstream AI providers** (cloud and local offline vision APIs) to **Umi-OCR**. As a high-accuracy companion to offline OCR, it delivers superior handwriting recognition, complex document parsing, and broader language coverage. Every provider's model field in Global Settings is a **dropdown menu** that fetches live model lists directly from the provider's API (see [Model Dropdown & Live Fetching](#15-model-dropdown--live-fetching-new-in-v310)), while manual custom model entry remains fully supported.

## About Umi-OCR

**Umi-OCR** is a free, open-source, batch-capable offline OCR desktop application powered by PaddleOCR:

- **Completely Free**: Open-source, no ads, no subscription.
- **Friendly GUI**: Clean, intuitive modern interface.
- **Batch Processing**: High-throughput batch image and document OCR.
- **Multi-Language**: Chinese, English, Japanese, Korean, and more.
- **Plugin System**: Extensible architecture for custom OCR engines.
- **Cross-Platform**: Windows and Linux.

---

## Supported AI Providers

### Cloud Providers

| Provider | Recommended Models | Highlights |
|----------|--------------------|------------|
| **SiliconFlow** | `PaddlePaddle/PaddleOCR-VL-1.5` (**free**, **strongly recommended**) or `Qwen/Qwen3-VL-32B-Instruct` | Fast, low-cost, many open-source models, **excellent Chinese accuracy**. Note: Qwen2.5-VL series, Qwen3-VL-235B, and PaddleOCR-VL(1.0) were retired in April 2026. |
| **Alibaba Bailian** | `qwen3-vl-235b-a22b-instruct` (**strongly recommended**) / `qwen-vl-ocr` / `qwen3.7-plus` | **Top-tier OCR models** with outstanding Chinese and English accuracy (uses hyphenated names without `Qwen/` prefix). |
| **ZhipuAI** | `GLM-4.6V` / `GLM-OCR` | Strong multimodal reasoning and OCR quality. |
| **Doubao (ByteDance)** | `doubao-seed-2-0-pro` / `doubao-seed-2-1-pro` | Well-optimized for Chinese with great price-performance ratio. |
| **OpenAI** | `gpt-5.5` | High precision and strong multilingual coverage. |
| **Custom OpenAI-Compatible** | Any compatible model (e.g., `gpt-4o`, `qwen-vl-plus`) | **Custom base URL** for vLLM, One API, new-api relays, or self-hosted endpoints. Requests go to `{base_url}/chat/completions`. |
| **Google Gemini** | `gemini-3.5-pro` / `gemini-3.5-flash` | Fast and cost-effective. |
| **xAI Grok** | `grok-4.2` | Capable multimodal model. |
| **OpenRouter** | `moonshotai/kimi-k2.6:free`, `qwen/qwen3-vl-235b-a22b-instruct`, `nvidia/nemotron-3.5-super-vl:free` | Unified API with multiple free vision models. |
| **Groq** | `meta-llama/llama-4-maverick-17b-128e-instruct` | Ultra-fast inference. |
| **ModelScope** | `Qwen/Qwen3-VL-235B-A22B-Instruct` (**strongly recommended**) | Alibaba DAMO Academy open platform, free tier available. |
| **Tencent Hunyuan** | `hy-vision-2.0-instruct` | Tencent multimodal model, OpenAI-compatible protocol. |
| **Mistral AI** | `mistral-ocr-4-0` (`mistral-ocr-latest`) | Strong European vision/OCR models with free tier. |
| **ModelBest** | `MiniCPM-OCR-1.0` | **Dedicated document parsing model**: extracts text, HTML tables, LaTeX formulas, stamps, and layout with native Markdown and **real bounding boxes** (sync & async). No local detector needed in coordinate mode. **Strongly recommended**. |
| **Intern (Shanghai AI Lab)** | `intern-s2-preview` / `intern-s1-pro` / `internvl3.5-241b-a28b` | Free academic platform; `intern-s2-preview` and `intern-s1-pro` excel at Chinese OCR. |
| **Kimi (Moonshot AI)** | `kimi-k2.6` / `kimi-k2.5` | Strong vision and long-context capabilities; supports custom base URL. |
| **NVIDIA NIM** | `moonshotai/kimi-k2.6` | High-performance inference platform; supports custom base URL. |
| **Baidu PaddleOCR Series** | `PP-OCRv6` / `PaddleOCR-VL-1.6` / `PaddleOCR-VL-1.8` / `PP-StructureV3` | Fast async document parsing. `PaddleOCR-VL-1.8` upgrades layout analysis to PP-DocLayoutV4, boosts rare-character & single-line accuracy, and adds 8 ethnic minority scripts (Tibetan, Uyghur, Mongolian, etc.). **Strongly recommended**. |
| **MinerU Series** | `pipeline` (default) / `vlm` (recommended) / `MinerU-HTML` | Industry-leading complex document parser, especially strong on non-standard layouts. |
| **Xiaomi MiMo** | `mimo-v2.5` | Supports custom base URL (Code Plan users can use `token-plan-cn.xiaomimimo.com`). |
| **Longcat AI** | `LongCat-Flash-Chat` / `LongCat-Flash-Thinking` | Meituan platform, OpenAI/Anthropic-compatible with daily free tokens. |
| **Agnes** | `agnes-2.0-flash` | OpenAI-compatible vision API with fast response times. |
| **iFlytek MaaS** | `xoppaddleocrv16` / `xophunyuanocr` | OpenAI-compatible multimodal API. Note: model IDs require the `xop` prefix. |

### Local Providers (100% Offline)

| Provider | Recommended Models | Highlights |
|----------|--------------------|------------|
| **Ollama** | `qwen2.5vl:7b`, `qwen3vl:8b` | **Fully offline**, private, free, supports custom API URL. |
| **LM Studio** | `llava`, `llava-1.5-7b-hf` | **Fully offline**, friendly GUI, OpenAI-compatible, supports custom API URL. |
| **llama.cpp** | Any GGUF vision model | **Fully offline**, high-performance inference, OpenAI-compatible, custom URL & optional API key. |

> **Custom URL Benefits**: Connect to another machine on your LAN, run Umi-OCR on a low-spec PC while offloading inference to a GPU server, or integrate remote self-hosted gateways.

---

## Recognition Comparison

### Settings UI
![Settings UI](docs/images/00.jpg)

### Sample Image (complex handwriting)
![Sample Image](docs/images/1.png)

### Local PaddleOCR (poor on complex handwriting)
![PaddleOCR Result](docs/images/2.jpg)

### WechatOCR (poor on complex handwriting)
![WechatOCR Result](docs/images/3.jpg)

### AI OCR (Gemini 2.5 Flash — near-perfect)
![AI OCR Result](docs/images/4.png)

<img width="542" height="742" alt="image" src="https://github.com/user-attachments/assets/08df5339-7f6c-4061-a822-efe8a2d1da67" />

<img width="541" height="739" alt="image" src="https://github.com/user-attachments/assets/81d0bba5-eed2-4a72-bfc9-0dcf8a3aacf3" />

---

## Key Features

| Feature | Description |
|---------|-------------|
| **High Accuracy** | Powered by modern vision-language and dedicated document-parsing models. |
| **Multi-Language** | Chinese, English, Japanese, Korean, French, German, Spanish, Russian, Arabic, and more. Preserves Simplified/Traditional Chinese variants verbatim. |
| **31 AI Providers** | Switch seamlessly across cloud and local providers from one place. |
| **Model Dropdowns** | Live online model list fetching via provider APIs, with caching and manual custom input fallback. |
| **Bounding Boxes** | Dual-channel mode (local ONNX PP-OCRv6 detector + AI recognition) or native coordinates from document-parse models like MiniCPM-OCR-1.0. |
| **Markdown Output** | Outputs structured Markdown preserving headings, lists, and tables. |
| **Flexible Tuning** | Adjustable image quality, max dimensions, timeouts, and concurrency. |
| **Proxy Support** | HTTP / SOCKS5 proxy support. |
| **Rate Limiting** | Token-bucket limiter (`max requests per minute` in Global Settings > Advanced) to prevent HTTP 429 errors. |
| **API Key Pool** | Enter multiple API keys (comma, semicolon, or newline separated) for automatic round-robin load balancing. |
| **Smart Retry** | Automatic retry with exponential backoff on HTTP 429. |
| **Concurrent Batching** | Parallel image processing for faster batch jobs. |
| **Custom Prompts** | Editable prompts for both plain-text and coordinate OCR modes. |

---

## Requirements & Installation

1. **Umi-OCR**: Install [Umi-OCR](https://github.com/hiroi-sora/Umi-OCR) v2.0+.
2. **API Key** (for cloud providers) or a running local server (Ollama / LM Studio / llama.cpp).
3. **Download** the latest release from [AIOCR Releases](https://github.com/EatWorld/UmiOCR-AI-OCR-Plugin/releases).
4. **Extract** the `AIOCR` folder into:
   ```text
   UmiOCR-data/plugins/
   ```
5. **Restart** Umi-OCR and select **"AI OCR（云端）"** as your OCR engine.

---

## Configuration Guide

### 1. Initial Setup (configure once, switch anytime)
1. Select **"AI OCR（云端）"** in Umi-OCR.
2. In **Global Settings**, fill in API keys and models for any providers you use:
   - **API Key Pool (optional)**: paste multiple keys separated by commas, semicolons, or newlines; the plugin rotates through them automatically.
3. Choose your active provider and click **Apply**.
4. **(Optional) Custom Prompts**: edit the plain-text or coordinate OCR prompts in Global Settings.
5. **(Optional) Rate Limit**: in Global Settings > Advanced, set **Max Requests per Minute** (recommended ~80% of provider quota; `0` = unlimited).
6. In **Local Settings**, choose a **Recognition Strategy**:
   - **Dual-Channel (with coordinates)**: outputs aligned text + bounding boxes (ideal for PDFs/documents).
   - **AI-Only High Accuracy**: outputs clean text without bounding boxes.
7. Choose an **Output Format**:
   - **Text only** / **Text + Coordinates** / **Markdown** (natively supported by `PaddleOCR-VL-1.6`, `PaddleOCR-VL-1.8`, and `PP-StructureV3`).
8. Recommended parameters:
   - Crop padding: `2 px`
   - Max boxes: `30–100`
   - Concurrency: `3–6` (capped at **`2`** for PaddleOCR and MinerU)
   - Min box area: `0` or `100–500 px²` (`0` recommended for small text)

<img width="598" height="789" alt="image" src="https://github.com/user-attachments/assets/17dcfc1a-4c4b-40a8-b686-ece5ecafe19a" />

### 1.5 Model Dropdown & Live Fetching (New in v3.1.0)

Every provider's model field is now a **dropdown menu**:

- **Online-First Candidates**: Once fetched, a provider's dropdown contains strictly `online list + your saved value + Custom`. Before the first fetch, a curated built-in list serves as fallback; the first **Apply** triggers a silent background fetch.
- **Manual Fetch**: Click **Fetch Current Provider** or **Fetch All Configured Providers** at the top of Global Settings. **Custom OpenAI-compatible** providers attempt fetching without requiring an API key as long as a custom base URL is set. Results are cached in `model_lists_cache.json` and take effect immediately. You can also double-click `刷新模型列表.bat` inside the plugin directory (restart Umi-OCR afterwards).
- **URL Normalization**: Gemini automatically resolves `:generateContent` endpoints to the models list endpoint and filters vision-capable models; Ollama uses `/api/tags` (no key needed); other providers use OpenAI-compatible `GET {base_url}/models`.

#### How to Enter a Custom Model Manually
The custom model textbox is hidden by default to keep Global Settings compact:
1. In **Global Settings**, select **Custom (manual input)** in the target provider's model dropdown.
2. Turn on the **Advanced** toggle at the top right of Global Settings (left of **Reset**).
3. Enter any vision-capable model name in the `* <Provider> Custom Model` box that appears directly beneath the dropdown.
4. Click **Apply** to save. (Leaving it blank falls back to the provider's default model.)

#### Popup Height & Scrollbar
With the optional Umi-OCR core UI patch (`Configs.qml`), long dropdown lists cap at ~12 rows with a wider draggable scrollbar and line wrapping. Stock Umi-OCR uses Qt's default popup styling — use the mouse wheel, custom manual input, or `刷新模型列表.bat` if needed.

---

## Important Notes

1. **API Costs**: Cloud APIs are billed by usage — monitor frequency and image size.
2. **Privacy**: Images are sent directly to your chosen provider (or kept 100% local with Ollama / LM Studio / llama.cpp). The plugin author receives no images or keys.
3. **Rate Limits**: Use the built-in token-bucket limiter and lower concurrency for strict free tiers.
4. **Chinese Variant Preservation**: When language is set to Auto/Chinese, prompts explicitly forbid Simplified/Traditional conversion, full-width/half-width conversion, and rewriting.
5. **Linux / macOS Dual-Channel**: The bundled ONNX detector is Windows-only. On Linux/macOS, dual-channel mode automatically falls back to direct AI output unless `onnxruntime` and `opencv-python` are installed manually.

---

## API Key Guides (Cloud Providers)

- **SiliconFlow**: Register at [cloud.siliconflow.cn](https://cloud.siliconflow.cn/) and create an API key.
- **Doubao**: Enable Doubao in [Volcengine Ark](https://console.volcengine.com/ark/) and create an API key.
- **OpenAI**: Create a key at [platform.openai.com/api-keys](https://platform.openai.com/api-keys).
- **Google Gemini**: Create a key at [Google AI Studio](https://aistudio.google.com/app/apikey).
- **xAI Grok**: Register at [console.x.ai](https://console.x.ai/).
- **Alibaba Bailian**: Enable service at [bailian.console.aliyun.com](https://bailian.console.aliyun.com/).
- **ZhipuAI**: Register at [open.bigmodel.cn](https://open.bigmodel.cn/).
- **OpenRouter**: Create a key at [openrouter.ai/keys](https://openrouter.ai/keys).
- **Groq**: Register at [console.groq.com](https://console.groq.com/).
- **ModelScope**: Get an Access Token at [modelscope.cn](https://www.modelscope.cn/).
- **Tencent Hunyuan**: Register at [cloud.tencent.com/product/1823](https://cloud.tencent.com/product/1823). Default base URL: `https://tokenhub.tencentmaas.com/v1`.
- **Mistral AI**: Register at [console.mistral.ai](https://console.mistral.ai/).
- **Intern (Shanghai AI Lab)**: Register at [chat.intern-ai.org.cn](https://chat.intern-ai.org.cn/).
  - **API URL updated (Oct 2026)**: `https://discovery-api.intern-ai.org.cn/v1` (old URL retired; plugin auto-uses the new default).
  - **RPM limits**: 50 req/min (generation) / 200 req/min (decision), **shared across all API keys**. Recommended max RPM setting: `40`.
- **Kimi (Moonshot AI)**: Create a key at [platform.moonshot.cn/console/api-keys](https://platform.moonshot.cn/console/api-keys). Default URL: `https://api.moonshot.cn/v1`.
- **NVIDIA NIM**: Register at [build.nvidia.com](https://build.nvidia.com/). Default URL: `https://integrate.api.nvidia.com/v1`.
- **Xiaomi MiMo**: Create a key at [platform.xiaomimimo.com](https://platform.xiaomimimo.com/). Default URL: `https://api.xiaomimimo.com/v1` (Code Plan: `https://token-plan-cn.xiaomimimo.com/v1`).
- **Longcat AI**: Create a key at [longcat.chat/platform/api_keys](https://longcat.chat/platform/api_keys). Default URL: `https://api.longcat.chat/openai/v1`.
- **Agnes**: Register at [agnes-ai.com](https://agnes-ai.com/). Default URL: `https://apihub.agnes-ai.com/v1`.
- **iFlytek MaaS**: Enable models at [xfyun.cn](https://www.xfyun.cn/). Default URL: `https://maas-api.cn-huabei-1.xf-yun.com/v2` (legacy v1 still supported). Model IDs require the `xop` prefix (`xoppaddleocrv16`, `xophunyuanocr`).
- **Baidu PaddleOCR**: Get an Access Token at [aistudio.baidu.com/account/accessToken](https://aistudio.baidu.com/account/accessToken). Supports `PP-OCRv6`, `PaddleOCR-VL-1.6`, `PaddleOCR-VL-1.8`, and `PP-StructureV3` via async parsing (3,000 pages/day per model). Note: `VL-1.8` queues on the server (typically 3–15 min wait; plugin timeout is 30 min) and adds a **geometric dewarping** toggle.
- **ModelBest**: Create a **MAP API Key** at [platform.modelbest.ai/console](https://platform.modelbest.ai/console). Default model: `MiniCPM-OCR-1.0`. Default URL: `https://api.modelbest.ai` (sync `/v1/document-parse`, async `/v1/document-parse/jobs`). Returns native Markdown (HTML tables, LaTeX math) and real bounding boxes.
- **MinerU**: Register at [mineru.net/apiManage/token](https://mineru.net/apiManage/token). Free 600 high-priority pages/day; single-file limit 200 MB / 600 pages.

---

## Local Service Setup Guides

### Ollama (Fully Offline)
```bash
# Linux / macOS
curl -fsSL https://ollama.ai/install.sh | sh
# Windows: download installer from https://ollama.ai

ollama pull llava
ollama serve
```
- Provider: `Ollama (本地)` | Default URL: `http://localhost:11434/api` | API Key: leave blank.

### LM Studio (GUI)
1. Download from [lmstudio.ai](https://lmstudio.ai/).
2. Pull a vision model (e.g., `llava-1.5-7b-hf`, `llava-1.6-34b-hf`).
3. Start the **Local Server** (default port `1234`).
4. Provider: `LM Studio (本地)` | Default URL: `http://localhost:1234/v1` | API Key: blank or `not-needed`.

### llama.cpp (High Performance)
1. Download from [llama.cpp Releases](https://github.com/ggml-org/llama.cpp/releases) and grab a vision GGUF model from Hugging Face.
2. Start server:
   ```bash
   llama-server -m <model_path> --host 0.0.0.0 --port 8080
   # Optional API key: add --api-key your-secret-key
   ```
3. Provider: `llama.cpp (本地)` | Default URL: `http://localhost:8080/v1`.

---

## Version History

- **v3.2.0**: Added **PaddleOCR-VL-1.8 (Online)** ([official docs](https://ai.baidu.com/ai-doc/AISTUDIO/Qmx70b92q)) with PP-DocLayoutV4 layout analysis and geometric dewarping toggle (`useLayoutDeform`).
- **v3.1.0**: Added **ModelBest (`MiniCPM-OCR-1.0`)** ([official docs](https://platform.modelbest.ai/console/docs/models/document-parse)); upgraded all model fields to online-first dropdowns with caching & hot refresh; updated Intern API endpoint to `https://discovery-api.intern-ai.org.cn/v1`; fixed `i18n.csv` header and `llama.cpp` blank-key check.
- **v3.0.8**: Added OpenCode Go / OpenCode Zen OpenAI-compatible gateways.
- **v3.0.7**: Added **Custom OpenAI-Compatible** provider ([#35](https://github.com/EatWorld/UmiOCR-AI-OCR-Plugin/issues/35)); fixed `i18n.csv` empty-line bug.
- **v3.0.6**: Added token-bucket rate limiting and API key pooling (#12); exponential backoff on 429; fixed Linux/macOS dual-channel fallback (#28).
- **v3.0.5**: Fixed iFlytek MaaS model names to use `xop` prefix.
- **v3.0.4**: Added iFlytek MaaS support.
- **v3.0.3**: Added Agnes support.
- **v3.0.0**: Upgraded local detector from C++ PP-OCRv3 to ONNX PP-OCRv6 (~40 MB); added Tencent Hunyuan; removed Infinigence.
- **v2.9.9**: Added quick provider switcher in local recognition settings.
- **v2.9.8**: Upgraded Baidu PaddleOCR default model to `PP-OCRv6`.
- **v2.9.7b**: Switched Alibaba Bailian to OpenAI-compatible endpoint; added HTTP connection reuse.
- **v2.9.7a**: Fixed NVIDIA NIM `_get_ocr_prompt` error.
- **v2.9.7**: Added Markdown output, `llama.cpp` local provider, and custom Ollama URL.
- **v2.9.6**: Upgraded PaddleOCR-VL to `1.6` with unified async mode.
- **v2.9.5**: Added Kimi, NVIDIA NIM, and Longcat AI.
- **v2.9.4**: Added custom LM Studio URL, Xiaomi MiMo, and editable prompt UI.
- **v2.9.0–v2.9.3**: Added `PP-StructureV3`, `PaddleOCR-VL-1.5`, `GLM-OCR`, and `MinerU`.
- **v1.0.0–v2.8.0**: Dual-channel alignment (`v2.6.0`), local offline providers (`v2.4.0`), multi-provider refactor (`v2.0.0`), initial Gemini OCR (`v1.0.0`).

---

## Support

If this plugin helps you, please consider starring the repo, sharing it with others, opening issues/feedback, or contributing PRs.

**Thank you for using the Umi-OCR Multi-Provider AI OCR Plugin!**

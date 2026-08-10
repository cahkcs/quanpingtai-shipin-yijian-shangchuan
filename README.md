# 📤 Pub — 全平台视频一键上传

> **一次编辑，10+ 平台同时发布。** 抖音 · 快手 · 小红书 · 视频号 · B站 · 知乎 · 百家号 · 头条 · YouTube · Facebook

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey.svg)]()
[![Release](https://img.shields.io/badge/Release-v1.0.0-blue.svg)](https://github.com/cahkcs/quanpingtai-shipin-yijian-shangchuan/releases/tag/v1.0.0)

---

## ✨ 特性

- **🚀 一键多平台分发**：同一个视频 + 标题 + 描述 + 标签，一次操作发布到全部平台
- **📊 实时进度**：每个平台独立卡片，上传进度 / 审核状态实时滚动（桌面 UI + Web 面板双端）
- **🔑 Cookie 路线**：浏览器只用来扫码登录一次，发布全部走 HTTP API，不依赖浏览器自动化
- **🔍 智能过期检测**：真实调用平台接口探测 cookie 是否有效（不只是看 expires 字段）
- **📷 扫码登录**：一键弹浏览器扫码，登录态自动保存，长期复用
- **🛠 抓包逆向工具**：内置 `sniff` 命令，抓取任意平台上传接口，无需 Charles/Fiddler

---

## 🖥️ 桌面应用（推荐）

开箱即用的 Windows 桌面版，**免安装解压即用**：

[⬇️ 下载 v1.0.0（Windows 64 位，75MB）](https://github.com/cahkcs/quanpingtai-shipin-yijian-shangchuan/releases/download/v1.0.0/pub-v1.0.0-win64.zip)

![主界面：发布 Tab + 10 平台卡片](docs/screenshots/main.png)

```
├── 左侧：平台卡片 × 10（账号 / cookie 状态 / 扫码 / 验证 / 删除）
├── 右侧 Tab：
│   ├── 📤 发布：选视频 → 填标题/描述/标签 → 勾选平台 → 一键发布
│   ├── 📊 任务进度：每个平台实时进度条 + 状态徽章（审核中/已通过/失败）
│   └── 📡 日志
```

![日志 Tab + 抖音登录成功状态](docs/screenshots/logs.png)

## 🌐 Web 面板

```bash
pub web
# → 浏览器打开 http://127.0.0.1:8765
```

## 🖥️ 命令行

```bash
# 扫码登录 → 导出 cookies
pub cookies login douyin xiaohongshu baijiahao

# 查看 cookie 状态
pub cookies status

# 发布
pub post --file a.mp4 --title "标题" --desc "正文" --tags 摄影 旅行 \
         --platforms youtube,facebook,baijiahao,toutiao

# 抓包逆向新平台接口
pub sniff douyin
```

---

## 📦 各平台实现状态

| 平台 | 发布 | 说明 |
|------|------|------|
| **YouTube** | ✅ 完整可用 | 官方 OAuth + Data API v3 + resumable upload + 状态轮询 |
| **Facebook** | ✅ 完整可用 | 官方 OAuth + Graph API `/video_reels` |
| **B站** | ✅ 完整可用 | wbi 签名（公开算法）+ 预上传/分片/投稿/审核轮询 |
| **抖音** | ✅ 可用 | 浏览器辅助上传（官方 SDK 签名）+ 页面签名发布 |
| **百家号** | 🟡 框架 | 已接 API 框架，endpoint 待抓包完善 |
| **头条** | 🟡 框架 | 已接 API 框架，endpoint 待抓包完善 |
| **快手** | ❌ | 需逆向 kwai18 签名 |
| **小红书** | ❌ | 需逆向 x-s 签名 |
| **视频号** | ❌ | 微信内部 API 加密复杂 |
| **知乎** | ❌ | 需逆向 x-zse-96 签名 |

> 未实现平台仍支持**扫码登录 + cookie 状态检测**，发布时会有明确提示。

---

## 🔧 安装

```bash
# Python 3.10+
pip install -r requirements.txt
python -m playwright install chromium
```

**推荐安装 Chrome / Edge**（自动优先生成正版浏览器，指纹更真实、扫码成功率更高）。

### YouTube / Facebook OAuth 依赖（可选）

```bash
pip install google-auth-oauthlib google-api-python-client
```

---

## 🚀 快速开始

### 1. 扫码登录

```bash
# 一次性扫码，登录态保存到 data/cookies/，长期复用
pub cookies login douyin
```

### 2. 一键发布

```bash
# 命令行
pub post --file a.mp4 --title "标题" --desc "正文" --tags 摄影 旅行 \
         --platforms youtube,facebook,bilibili,douyin

# 或内容包（支持平台差异化标题）
pub post --content content.json --platforms youtube,baijiahao
```

`content.json` 示例：

```json
{
  "files": ["D:/videos/a.mp4"],
  "cover": "D:/videos/cover.jpg",
  "title": "通用标题",
  "description": "通用正文",
  "tags": ["摄影", "旅行"],
  "publish_at": null,
  "overrides": {
    "xiaohongshu": { "title": "小红书专属标题 ✨" },
    "bilibili": { "title": "B站更详细的标题" }
  }
}
```

### 3. 监控状态

```bash
pub cookies verify douyin      # 主动验证 cookie 是否有效
pub cookies status             # 查看所有平台状态
```

---

## 📁 项目结构

```
publisher/
├── cli.py                 CLI 入口（web / ui / cookies / post / cover / sniff）
├── core/
│   ├── http_base.py       ★ HTTP 路线适配器基类
│   ├── http.py            HTTP 客户端（cookie 注入、重试、海外代理）
│   ├── cookies.py         Cookie 存储 + 过期判断 + 扫码导出 + 接口探测
│   ├── douyin_publish.py  抖音浏览器辅助上传 + 页面签名发布
│   ├── bili_wbi.py        B站 wbi 签名算法（公开）
│   ├── oauth.py           OAuth 2.0（YouTube / Facebook）
│   ├── uploader.py        通用分片上传器
│   ├── monitor.py         审核状态轮询器
│   ├── progress.py        进度事件总线
│   ├── sniff.py           自动化抓包工具
│   └── web.py             FastAPI Web 面板
├── platforms/             10 个平台适配器
└── ui/                    PySide6 桌面应用
```

---

## ⚠️ 免责声明

本项目仅供**学习与个人内容分发**使用。HTTP 路线调用平台未公开接口，账号被风控/封禁的风险显著高于官方 API，请自行评估风险并遵守各平台服务条款。

---

## 📄 License

MIT

# 一键多平台发布（pub）

本地内容分发工具。**纯 Cookie 路线**：浏览器只用来扫码登录导出 cookies，发布全部走 HTTP API。

> ⚠️ 本项目仅供学习与个人内容分发使用。请遵守各平台服务条款与社区规范。HTTP 路线下使用未公开 API 调用平台内部接口，账号被风控/封禁风险显著高于官方 API。

---

## 核心设计

```
┌─────────────────────────────────────────────────────────┐
│                       pub web                           │  ← FastAPI 面板
│  账号状态 / Cookie 过期 / 一键扫码 / 实时进度 / 历史回执   │
└─────────────────────────────────────────────────────────┘
                              │
                              │ WebSocket / REST
                              ▼
┌─────────────────────────────────────────────────────────┐
│   cookies  ·  post  ·  cover  ·  platforms  (CLI)       │
└─────────────────────────────────────────────────────────┘
                              │
              ┌───────────────┴───────────────┐
              ▼                               ▼
   ┌─────────────────┐               ┌──────────────────┐
   │  HTTP 路线发布    │               │  浏览器仅用于扫码   │
   │  Cookie + API    │               │  import cookies  │
   └─────────────────┘               └──────────────────┘
```

**浏览器不再参与发布。** 它的唯一作用是打开平台登录页 → 等用户扫码 → 把 cookie 导出到 `data/cookies/<platform>.json`。

---

## 安装

```bash
# Python 3.10+
pip install -r requirements.txt
python -m playwright install chromium
```

**推荐安装 Chrome 或 Edge**（自动优先生成正版浏览器，指纹更真实、扫码成功率更高）。

### 可选：YouTube OAuth 依赖

```bash
pip install google-auth-oauthlib google-api-python-client
```

---

## 快速开始

### 1. 启动 Web 面板（推荐）

```bash
pub web
# → 浏览器打开 http://127.0.0.1:8765
```

面板上可以：
- 一目了然看到所有平台的账号状态、Cookie 数量、最早过期时间、上次验证时间、账号头像/昵称
- 一键触发「扫码登录」，浏览器自动弹出，扫码后 cookie 自动保存
- 主动「验证」Cookie（ping 平台接口，确认还有效）
- 上传视频 + 填标题描述 + 选平台 → 一键发布
- 实时看到上传进度、审核状态变化（WebSocket 推送）
- 查看历史发布回执

### 2. 命令行模式（高级 / 自动化）

```bash
# 扫码登录 → 导出 cookies.json
pub cookies login douyin xiaohongshu baijiahao

# YouTube / Facebook 走 OAuth
export YT_CLIENT_ID=xxx; export YT_CLIENT_SECRET=xxx
pub cookies login youtube
export FB_APP_ID=xxx; export FB_APP_SECRET=xxx
pub cookies login facebook

# 查看 cookie 状态
pub cookies status
# 平台     code         状态     cookie  最早过期             上次验证          账号
# 抖音     douyin       ✅ 有效   18      2026-11-20 14:30    2026-08-09 16:30  数码评测
# 知乎     zhihu        ❌ 已过期 12      2026-08-01 09:00    2026-08-05 11:20
# ...

# 主动验证（防止 cookie 过期）
pub cookies verify douyin xiaohongshu

# 从外部文件导入（EditThisCookie 浏览器扩展）
pub cookies import douyin --from-file douyin-cookies.json

# 删除某平台 cookie
pub cookies delete douyin

# 发布
pub post --file a.mp4 --title "标题" --desc "正文" --tags 摄影 旅行 \
         --platforms youtube,facebook,baijiahao,toutiao
```

### 3. 内容包（推荐）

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

```bash
pub post --content content.json --platforms youtube,baijiahao
```

---

## 各平台 HTTP 路线实现状态

| 平台 | 状态 | 备注 |
| --- | --- | --- |
| **YouTube** | ✅ **完整可用** | OAuth + Data API v3 + resumable upload + 状态轮询 |
| **Facebook** | ✅ **完整可用** | OAuth + Graph API `/video_reels` |
| **百家号** | 🟡 框架完成 | 按 `platforms/baijiahao.py` 顶部注释抓包替换 endpoint |
| **头条** | 🟡 框架完成 | 按 `platforms/toutiao.py` 顶部注释抓包替换 endpoint |
| **抖音** | ❌ 需逆向 | X-Bogus / a-bogus / msToken 签名 |
| **快手** | ❌ 需逆向 | kwai18 签名 |
| **小红书** | ❌ 需逆向 | x-s 签名 |
| **视频号** | ❌ 需逆向 | 微信视频号内部 API 加密复杂 |
| **B站** | ❌ 需逆向 | wbi + buvid3 |
| **知乎** | ❌ 需逆向 | x-zse-96 |

> ⚠️ 未实现的平台在 Web 面板上**仍可触发扫码登录**（cookie 会被保存），但 `pub post --platforms <该平台>` 会报错 `HTTP 路线尚未实现`。建议继续用浏览器手动发布。

---

## 目录结构

```
publisher/
  cli.py                 CLI 入口（web / cookies / post / cover）
  core/
    base.py              通用工具 + 基类占位
    http_base.py         ★ HTTP 路线适配器基类
    http.py              HTTP 客户端（cookie注入、重试、海外代理）
    cookies.py           ★ Cookie 存储 + 过期判断 + 扫码导出
    oauth.py             OAuth 2.0（YouTube / Facebook）
    uploader.py          通用分片上传器
    monitor.py           审核状态轮询器
    progress.py          进度事件总线
    paths.py             路径管理
    runner.py            发布调度器（仅 HTTP 路线）
    web.py               ★ FastAPI Web 面板
    content.py           内容模型
    cover.py             封面生成
  platforms/             平台适配器
examples/
  content.example.json   内容包模板
data/                    运行数据
  cookies/               各平台 cookies.json（HTTP 路线核心）
  oauth/                 OAuth tokens
  profiles/              浏览器 profile（仅用于扫码登录）
  covers/                自动生成的封面
  output/                content.json、发布回执
  monitor/               进度事件 JSONL 日志
  uploads/               上传分片临时目录
web/
  templates/index.html   Web 主页
  static/app.css         样式
  static/app.js          WebSocket + 交互
```

---

## Cookie 过期判断逻辑

`pub cookies status` / Web 面板上的状态判定：

| 状态 | 颜色 | 含义 | 建议 |
| --- | --- | --- | --- |
| ✅ 有效 | 绿 | cookie 未过期，且最近 48h 内验证过 | 直接用 |
| ⚠️ 待验证 | 黄 | cookie 未过期，但很久没验证 / 全是会话 cookie | 点「验证」按钮 |
| ❌ 已过期 | 红 | 有 cookie 的 `expires < 当前时间` | 重新扫码 |
| — 未导入 | 灰 | 没有 cookie 文件 | 点「扫码登录」 |

---

## Web 面板 API 简表

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 主页 |
| GET | `/api/platforms` | 所有平台状态 |
| GET | `/api/platforms/{code}` | 单平台 + cookie 详情 |
| POST | `/api/cookies/login/{code}` | 触发扫码登录（异步） |
| POST | `/api/cookies/import/{code}` | 上传文件导入 |
| DELETE | `/api/cookies/{code}` | 删除 cookie |
| POST | `/api/verify/{code}` | 主动验证 cookie |
| POST | `/api/post` | 提交发布任务（multipart） |
| GET | `/api/receipts` | 历史发布回执 |
| GET | `/api/monitor` | 最近一次进度事件流 |
| WS | `/ws` | WebSocket 实时事件 |

---

## License

MIT
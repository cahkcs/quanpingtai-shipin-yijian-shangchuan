# 推广文案包 — pub 全平台视频一键上传

> 复制即用。仓库: https://github.com/cahkcs/quanpingtai-shipin-yijian-shangchuan
> Release 下载: https://github.com/cahkcs/quanpingtai-shipin-yijian-shangchuan/releases/tag/v1.0.0

---

## 1. 技术文章（掘金 / 知乎 / CSDN 主推，长文）

### 标题候选
1. 《从 0 到 1：用 Python 实现 10 平台视频一键发布》
2. 《逆向 vs 官方 API：我做多平台视频分发工具的架构取舍》
3. 《一次扫码，全网发布：Cookie 路线多平台分发器实战》

### 正文（约 2000 字骨架）

**开场**：自媒体人每天最烦的事——同一个视频要发 6-8 个平台，每个平台登录、上传、填标题。我花了几周做了一个开源工具，一次操作全平台发布，今天拆解实现思路。

**一、技术选型：为什么不用浏览器自动化？**
- 传统方案（Selenium/Playwright 模拟点击）的问题：慢、易碎、平台一改版就挂
- 我的方案：浏览器只做一件事——扫码登录导出 cookie；发布走 HTTP API，可控、可测、可并发

**二、核心架构（分层）**
- cookie 存储与过期检测（真实调接口探测，不只是看 expires）
- HTTP 客户端（cookie 注入、重试、海外代理）
- 进度事件总线（上传进度 / 审核状态实时推送）
- 平台适配器（10 个平台独立实现，接口签名各异）

**三、各平台的实现策略**
- YouTube / Facebook：官方 OAuth + 官方 API（最合规）
- B站：wbi 签名算法公开，完整实现预上传/分片/投稿/审核轮询
- 抖音：签名在混淆 JS 里，采用「浏览器辅助上传 + 页面签名发布」方案（零签名逆向）
- 其余平台：扫码 + 状态检测可用，发布待实现

**四、踩坑记录**
- Playwright 会话 cookie expires=-1 被误判过期
- SPA 后台未登录也返回 200，页面探测要检测内容特征
- GitHub Release 上传必须显式 Content-Length

**结尾**：项目开源，欢迎 star / issue。仅供学习与个人内容分发，请遵守平台条款。

---

## 2. V2EX 帖子（简洁风）

标题：做了一个开源工具：一次编辑，10 平台视频一键发布

正文：
```
自媒体人痛点：一个视频发 6-8 个平台，每个都要登录-上传-填标题。
我做了个开源工具解决这个问题：

- 10 平台适配：抖音/快手/小红书/B站/知乎/YouTube/Facebook/百家号/头条/视频号
- 桌面应用，解压即用（Windows 75MB）
- 浏览器只扫码一次，发布走 HTTP（可控可并发）
- 实时进度 + 审核状态
- 已实现 HTTP 发布：YouTube/Facebook(OAuth)、B站(wbi)、抖音(浏览器辅助)

技术点：cookie 管理、签名处理（wbi 公开算法 / 抖音页面签名）、
分片上传、进度事件总线。写过逆向的都懂这里的坑。

开源地址：https://github.com/cahkcs/quanpingtai-shipin-yijian-shangchuan
下载：https://github.com/cahkcs/quanpingtai-shipin-yijian-shangchuan/releases/tag/v1.0.0

仅供学习与个人分发，遵守平台 ToS。欢迎 star / 提 issue！
```

---

## 3. 即刻 / 微博 / 朋友圈（短文案）

```
做了一个小工具：一次编辑，10 个平台视频一键发布 🚀
抖音/B站/YouTube/Facebook/头条/百家号… 扫码一次，发布走 API，
实时看进度和审核状态。桌面版解压即用。
开源地址：https://github.com/cahkcs/quanpingtai-shipin-yijian-shangchuan
（仅供学习与个人内容分发）
```

---

## 4. B站 / 小红书视频文案

标题：《用 Python 做了个工具：一个视频同时发 10 个平台》

简介：
```
自媒体人福音！一个视频同时发 10 个平台，还带实时进度。
B站走 wbi 签名、YouTube 走官方 API、抖音用浏览器辅助签名…
全程零浏览器自动化，发布快且稳定。
代码开源：https://github.com/cahkcs/quanpingtai-shipin-yijian-shangchuan
```

脚本要点：
- 开场 5 秒展示"选视频 → 勾 10 平台 → 一键发布 → 进度滚动"
- 30 秒讲原理：cookie 扫码 + HTTP 发布
- 结尾放仓库地址

---

## 5. GitHub 相关优化建议

1. 仓库 About 已设置描述 ✅
2. 已添加 topics ✅（douyin/tiktok/bilibili/youtube/facebook/autopublish 等）
3. 建议：到相关仓库/话题下回复有价值的 issue，带上自己项目的链接（软推广）
4. 关注 GitHub Trending（Python 榜），发布大版本/重大更新时蹭流量

---

## 6. 发布节奏建议

- 第 1 天：V2EX + 掘金文章（最大流量来源）
- 第 2-3 天：知乎回答"自媒体多平台发布工具"类问题 + 即刻
- 第 4 天：B站 demo 视频
- 持续：GitHub issue 响应 + 更新 release 记录

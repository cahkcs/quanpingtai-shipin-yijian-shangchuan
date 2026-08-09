@echo off
REM 一键多平台发布 CLI 快捷入口（双击使用）
REM 用法: pub sniff douyin   → 抓包
REM       pub web            → Web 面板
REM       pub ui             → 桌面版
REM       pub cookies login douyin
REM       pub post --file a.mp4 --title "标题" --platforms youtube,bilibili
setlocal
cd /d "%~dp0"
REM 优先用项目 venv，找不到则回退系统 python
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m publisher.cli %*
) else (
    python -m publisher.cli %*
)
endlocal

#!/usr/bin/env python3
"""Telegram 發送工具"""
import os
import json
import urllib.request


def send_message(text: str, parse_mode: str = "HTML") -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        print(text)
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = json.dumps({"chat_id": int(chat_id), "text": text, "parse_mode": parse_mode, "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            result = json.loads(resp.read())
            ok = result.get("ok", False)
            if ok:
                print(f"[tg] ✅ 訊息已發送 ({len(text)} chars)")
            else:
                print(f"[tg] ❌ API 錯誤: {result}")
            return ok
    except Exception as e:
        print(f"[tg] send error: {e}")
        print(text)
        return False

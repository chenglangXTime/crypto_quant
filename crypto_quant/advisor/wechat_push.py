"""WeChat push notifications via ServerChan (Server酱) or WeCom (企业微信)."""

from __future__ import annotations

import json
import os
from typing import Any
import urllib.request
import urllib.parse


class WeChatPusher:
    """Push investment briefs to WeChat."""

    def __init__(self) -> None:
        self.serverchan_key = os.getenv("SERVERCHAN_SENDKEY", "")
        self.wecom_webhook = os.getenv("WECOM_WEBHOOK_URL", "")

    def is_configured(self) -> bool:
        """Check if any push channel is configured."""
        return bool(self.serverchan_key) or bool(self.wecom_webhook)

    def push_brief(self, title: str, content: str) -> dict[str, Any]:
        """Push a brief to all configured channels.

        Args:
            title: Brief title.
            content: Brief content (Markdown).

        Returns:
            Push results per channel.
        """
        results = {}

        if self.serverchan_key:
            results["serverchan"] = self._push_serverchan(title, content)

        if self.wecom_webhook:
            results["wecom"] = self._push_wecom(title, content)

        return results

    def _push_serverchan(self, title: str, content: str) -> dict[str, Any]:
        """Push via ServerChan (Server酱).

        Free tier: https://sct.ftqq.com/
        API: POST https://sctapi.ftqq.com/{sendkey}.send
        """
        url = f"https://sctapi.ftqq.com/{self.serverchan_key}.send"
        data = urllib.parse.urlencode({
            "title": title,
            "desp": content,
        }).encode("utf-8")

        try:
            req = urllib.request.Request(url, data=data, method="POST")
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
            with urllib.request.urlopen(req, timeout=30) as resp:
                result = json.loads(resp.read().decode("utf-8"))
            return {
                "success": result.get("code") == 0,
                "message": result.get("message", "unknown"),
                "data": result,
            }
        except Exception as e:
            return {"success": False, "message": str(e)}

    def _push_wecom(self, title: str, content: str) -> dict[str, Any]:
        """Push via WeCom (企业微信) webhook.

        Setup: https://work.weixin.qq.com/api/doc/90000/90136/91770
        """
        payload = {
            "msgtype": "markdown",
            "markdown": {
                "content": f"**{title}**\n\n{content}",
            },
        }

        try:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(self.wecom_webhook, data=data, method="POST")
            req.add_header("Content-Type", "application/json")
            with urllib.request.urlopen(req, timeout=30) as resp:
                result = json.loads(resp.read().decode("utf-8"))
            return {
                "success": result.get("errcode") == 0,
                "message": result.get("errmsg", "unknown"),
                "data": result,
            }
        except Exception as e:
            return {"success": False, "message": str(e)}


def format_brief_for_wechat(brief_md: str, max_length: int = 4000) -> str:
    """Format a markdown brief for WeChat (ServerChan/WeCom).

    ServerChan free tier has a message length limit.
    WeCom supports up to 4096 bytes for markdown.
    """
    # Convert markdown headers to bold for better WeChat display
    lines = brief_md.split("\n")
    formatted = []

    for line in lines:
        # Convert ## headers to bold
        if line.startswith("## "):
            line = f"**{line[3:]}**"
        elif line.startswith("# "):
            line = f"**{line[2:]}**"
        # Keep bullet points
        formatted.append(line)

    result = "\n".join(formatted)

    # Truncate if too long
    if len(result) > max_length:
        result = result[:max_length] + "\n\n...（内容已截断，请查看完整报告）"

    return result

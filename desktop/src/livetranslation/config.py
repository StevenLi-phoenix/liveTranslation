from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, fields

from .paths import DATA

log = logging.getLogger(__name__)
SERVICE, ACCOUNT = "LiveTranslation", "llm"


@dataclass
class Config:
    target: str = "zh-Hans"
    base: str = ""
    model: str = ""
    sync: bool = True
    glossary: str = ""

    @classmethod
    def load(cls) -> Config:
        try:
            d = json.loads((DATA / "config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {f.name: type(f.default) for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known and isinstance(v, known[k])})

    def save(self) -> None:
        DATA.mkdir(parents=True, exist_ok=True)
        (DATA / "config.json").write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1), encoding="utf-8")

    def terms(self) -> dict[str, str]:
        out = {}
        for l in self.glossary.splitlines():
            k, eq, v = l.partition("=")
            if eq and k.strip() and v.strip():
                out[k.strip()] = v.strip()
        return out


def read_key() -> str:
    """API key 存在系统密钥库（Windows 凭据管理器 / Secret Service），不进配置文件。"""
    if k := os.environ.get("LIVETRANSLATION_API_KEY"):
        return k
    try:
        import keyring

        return keyring.get_password(SERVICE, ACCOUNT) or ""
    except Exception as e:  # noqa: BLE001 - 没有桌面密钥服务时各后端抛的异常不统一
        log.warning("读不了系统密钥库：%s", type(e).__name__)
        return ""


def write_key(key: str) -> bool:
    try:
        import keyring

        if key:
            keyring.set_password(SERVICE, ACCOUNT, key)
        elif keyring.get_password(SERVICE, ACCOUNT):
            keyring.delete_password(SERVICE, ACCOUNT)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("写不了系统密钥库：%s", type(e).__name__)
        return False

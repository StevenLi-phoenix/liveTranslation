from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from .core import prompt
from .paths import DATA

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class LLMConfig:
    base: str = ""
    model: str = ""
    key: str = ""  # 本机 Ollama、LM Studio 不需要

    @property
    def ready(self) -> bool:
        return bool(self.base and self.model)


class Unserved(RuntimeError):
    """请求没有被受理，没有产生费用，可以放心重试。"""


class LLM:
    """任意 OpenAI 兼容接口，云端或本机都行。"""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        # 读超时的那批可能已经计费，不会重发，等于白译。本机模型第一次请求要先装载，常常超过半分钟，所以等久一点
        self.http = httpx.Client(timeout=httpx.Timeout(30, read=120))

    def translate(self, items: list[str], context: list[str], target: str, app: str, glossary: dict[str, str]) -> list[str | None]:
        c, t = self.config, time.perf_counter()
        body = {
            "model": c.model, "temperature": 0.3, "max_tokens": 4000,
            "messages": [{"role": "system", "content": prompt.system(target, app, glossary)}, {"role": "user", "content": prompt.user(items, context)}]}
        try:
            r = self.http.post(c.base.rstrip("/") + "/chat/completions", headers={"Authorization": f"Bearer {c.key}"} if c.key else {}, json=body)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise Unserved("连不上翻译服务") from e
        self._archive(r.content)
        log.info("LLM %d 条 HTTP %d %d ms", len(items), r.status_code, (time.perf_counter() - t) * 1000)
        if r.status_code != 200:
            # 网关超时：上游可能已经译完并计费
            raise (RuntimeError if r.status_code in (504, 524) else Unserved)(f"翻译服务返回 {r.status_code}")
        return prompt.parse(r.json()["choices"][0]["message"].get("content") or "", items)

    def models(self) -> list[str]:
        c = self.config
        try:
            r = self.http.get(c.base.rstrip("/") + "/models", headers={"Authorization": f"Bearer {c.key}"} if c.key else {}, timeout=6)
            return sorted(m["id"] for m in r.json()["data"] if isinstance(m.get("id"), str))[:300]
        except Exception as e:  # noqa: BLE001 - 列不出来就让用户自己填
            log.info("列不出模型：%s", type(e).__name__)
            return []

    @staticmethod
    def _archive(body: bytes) -> None:
        """原始响应先落盘再解析，只留最近 200 份。"""
        d = DATA / "raw"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{time.time():.3f}.json").write_bytes(body)
        for p in sorted(d.glob("*.json"))[:-200]:
            p.unlink(missing_ok=True)


class Fake:
    """自检用：不联网，按表返回固定译文。"""

    config = LLMConfig("fake", "fake")

    def __init__(self, table: dict[str, str], delay: float = 0.3) -> None:
        self.table, self.delay = table, delay

    def translate(self, items: list[str], *_: object) -> list[str | None]:
        time.sleep(self.delay)
        return [next((v for k, v in self.table.items() if k in s), None) for s in items]


class Cache:
    """追加写的 JSONL。同一句台词第二次出现时零延迟、零花费。"""

    def __init__(self, path: Path | None) -> None:
        self.path, self.map, self.lock = path, {}, threading.Lock()
        if path and path.exists():
            for l in path.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(l)
                    self.map[r["k"]] = r["v"]
                except (ValueError, KeyError):
                    continue

    def get(self, k: str) -> str | None:
        return self.map.get(k)

    def set(self, k: str, v: str) -> None:
        with self.lock:
            if self.map.get(k) == v:
                return
            self.map[k] = v
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"k": k, "v": v}, ensure_ascii=False) + "\n")

    def clear(self) -> None:
        with self.lock:
            self.map.clear()
            if self.path:
                self.path.unlink(missing_ok=True)

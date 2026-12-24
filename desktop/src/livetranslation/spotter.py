"""QTS：给一块画面和若干字符串，返回每个字符串此刻的四角。查询是模型输入，换词不用重新导出。"""
from __future__ import annotations

import json
import logging
import math
import struct
import threading
import time
from collections import OrderedDict
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

from .core.geometry import Quad, Rect, Similarity
from .core.tracker import Spot
from .imaging import Frame

log = logging.getLogger(__name__)
STRIDE = 4.0
BIN_LOGIT = math.log(0.3 / 0.7)


def providers() -> list[str]:
    have = ort.get_available_providers()
    return ["CPUExecutionProvider"] + [p for p in ("CUDAExecutionProvider", "DmlExecutionProvider") if p in have]


def session(path: Path, prov: list[str], threads: int = 4) -> ort.InferenceSession:
    o = ort.SessionOptions()
    o.intra_op_num_threads = threads
    o.log_severity_level = 3
    o.add_session_config_entry("session.intra_op.allow_spinning", "0")  # 不空转抢 CPU
    if "DmlExecutionProvider" in prov:  # DirectML 的硬性要求
        o.enable_mem_pattern = False
        o.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    return ort.InferenceSession(str(path), o, providers=prov)


class Spotter:
    def __init__(self, models: Path) -> None:
        meta = json.loads((models / "meta.json").read_text())
        self.k, self.length, self.max_len, self.dim = meta["k"], meta["length"], meta["max_len"], meta["tok_dim"]
        self.w, self.h = meta["size"]
        self.net = self._fastest(models / "spotter.onnx")
        self.enc = session(models / "query_encoder.onnx", ["CPUExecutionProvider"], 1)
        raw = (models / "glyphs.bin").read_bytes()
        n = struct.unpack_from("<I", raw, 4)[0]
        self.codes = np.frombuffer(raw, "<u4", n, 8)
        self.glyphs = np.frombuffer(raw, np.uint8, n * 1024, 8 + n * 4).reshape(n, 32, 32)
        self.cache: OrderedDict[str, dict[str, np.ndarray] | None] = OrderedDict()
        self.lock = threading.Lock()
        self.last_ms = 0.0
        log.info("QTS 就绪：%s", self.net.get_providers()[0])

    @staticmethod
    def _fastest(path: Path) -> ort.InferenceSession:
        """显卡和 CPU 各跑几次，用快的那个。驱动不合适或没有显卡时自然落到 CPU。"""
        best: tuple[float, ort.InferenceSession] | None = None
        for p in providers():
            try:
                s = session(path, [p])
                if s.get_providers()[0] != p:  # 没有可用的显卡时 ORT 会悄悄退回 CPU
                    continue
                feed = {i.name: np.zeros(i.shape, np.float32) for i in s.get_inputs()}
                ms = []
                for _ in range(4):
                    t = time.perf_counter()
                    s.run(None, feed)
                    ms.append((time.perf_counter() - t) * 1000)
            except Exception as e:  # noqa: BLE001 - 各家驱动的异常类型不统一
                log.warning("QTS 不能用 %s：%s", p, str(e)[:200])
                continue
            log.info("QTS %s：%.0f ms", p, min(ms))
            if best is None or min(ms) < best[0]:
                best = (min(ms), s)
        if best is None:
            raise RuntimeError("跟踪模型无法运行")
        return best[1]

    def _encode(self, s: str) -> dict[str, np.ndarray] | None:
        if s in self.cache:
            return self.cache[s]
        n, length = len(s), self.length
        g = np.zeros((length, 1, 32, 32), np.float32)
        ink = [not c.isspace() for c in s]
        out: dict[str, np.ndarray] | None = {}
        for i, c in enumerate(s[:length]):
            if ink[i]:
                j = int(np.searchsorted(self.codes, ord(c)))
                if j >= len(self.codes) or self.codes[j] != ord(c):
                    out = None  # 没有这个字形，不跟踪
                    break
                g[i, 0] = self.glyphs[j] / 255.0
        if out is not None and 0 < n <= length:
            idx = np.arange(length)
            on = idx < n
            tok, q = self.enc.run(None, {"glyphs": g, "mask": on[None].astype(np.float32), "back": np.maximum(n - 1 - idx, 0)[None].astype(np.int64), "qlen": np.array([n], np.int64)})
            use = np.zeros(length, np.float32)
            use[:n] = ink
            pos = np.stack([idx / self.max_len, idx / (n - 1) if n > 1 else np.full(length, 0.5), idx == 0, idx == n - 1], -1).astype(np.float32) * on[:, None]
            out = {"tok": tok[0], "q": q[0],
                   "pad": np.where(on, 0, -1e4).astype(np.float32), "use": use, "pos": pos, 
                   "pw": np.where(on, (idx + 1) / n, 0).astype(np.float32), "sw": np.where(on, (n - idx) / n, 0).astype(np.float32)}
        self.cache[s] = out
        if len(self.cache) > 2000:
            self.cache.popitem(last=False)
        return out

    def spot(self, queries: list[str], f: Frame, region: Rect) -> list[list[Spot]]:
        """region：只看画面的这一块。小区域按原分辨率送进网络，高分屏里的小字也看得清。"""
        with self.lock:
            t0 = time.perf_counter()
            x, y, w, h = (int(v) for v in region)
            s = min(1.0, self.w / w, self.h / h)
            crop = f.image[y : y + h, x : x + w, :3]
            if s < 1:
                crop = cv2.resize(crop, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
            image = np.zeros((1, 3, self.h, self.w), np.float32)
            image[0, :, : crop.shape[0], : crop.shape[1]] = crop[..., ::-1].transpose(2, 0, 1)
            codes = [self._encode(q) for q in queries]
            blank = self._encode("Settings")
            assert blank is not None
            slots = [(codes[k] if k < len(codes) else None) or blank for k in range(self.k)]
            feed = {n: np.stack([c[n] for c in slots])[None] for n in ("tok", "q", "pad", "use", "pos", "pw", "sw")}
            out = self.net.run(None, {"image": image, **feed})[0].reshape(self.k, 13, self.h // 4, self.w // 4)
            mh, mw = math.ceil(crop.shape[0] / 4), math.ceil(crop.shape[1] / 4)
            back = Similarity(w / crop.shape[1], 0, x, y)
            res = [[Spot(back.quad(d.quad), d.score) for d in decode(out[k, :, :mh, :mw])] if c else [] for k, c in enumerate(codes)]
            self.last_ms = (time.perf_counter() - t0) * 1000
            return res


def decode(m: np.ndarray) -> list[Spot]:
    """匹配图 + 几何偏移 → 四边形：连通域 → 近处格子投票出四角 → 沿上下边拟合直线修正。"""
    live = (m[0] > BIN_LOGIT).astype(np.uint8)
    if not live.any():
        return []
    n, labels = cv2.connectedComponents(live, connectivity=8)
    out = []
    for i in range(1, min(n, 65)):
        ys, xs = np.nonzero(labels == i)
        p = 1 / (1 + np.exp(-m[0, ys, xs].astype(np.float64)))
        core = max(1, math.ceil(0.5 * len(p)))
        score = float(np.sort(p)[-core:].mean())
        if score < 0.3:
            continue
        v = m[1:, ys, xs].T.astype(np.float64)
        off = (np.sign(v) * 4 * np.expm1(np.minimum(np.abs(v), 7.5))).reshape(-1, 6, 2)
        votes = (np.stack([xs, ys], 1) + 0.5)[:, None] * STRIDE + off
        height = float(np.median(np.linalg.norm(off[:, 4] - off[:, 5], axis=1)))
        ref, take = max(height, STRIDE), max(1, math.ceil(0.25 * len(p)))
        c = np.zeros((4, 2))
        for k in range(4):
            d = np.linalg.norm(off[:, k], axis=1)
            order = np.argsort(d)
            near = order[: min(take, max(int((d < 3 * ref).sum()), min(8, len(p))))]
            vv, w = votes[near, k], p[near]
            if len(near) >= 3:
                ok = np.linalg.norm(vv - np.median(vv, 0), axis=1) <= 0.3 * ref
                if ok.any():
                    vv, w = vv[ok], w[ok]
            c[k] = (vv * w[:, None]).sum(0) / w.sum()
        length = (np.linalg.norm(c[1] - c[0]) + np.linalg.norm(c[2] - c[3])) / 2
        for edge, a, b in ((4, 0, 1), (5, 3, 2)):
            pts = votes[:, edge]
            c0 = (pts * p[:, None]).sum(0) / p.sum()
            if len(p) >= 6 and length > 2.5 * max(height, 1):
                q = pts - c0
                u = np.linalg.eigh((q * p[:, None]).T @ q)[1][:, 1]
            else:
                u = c[b] - c[a]
                if np.linalg.norm(u) < 1e-6:
                    continue
                u = u / np.linalg.norm(u)
            for k in (a, b):
                c[k] = c0 + ((c[k] - c0) @ u) * u
        out.append(Spot(Quad(*((float(x), float(y)) for x, y in c)), score))
    return sorted(out, key=lambda s: -s.score)

"""把 QTS 导出成“可随时换词”的 Core ML 图。

上游 `MultiQueryGraph` 把每个查询的长度和空格掩码固化成常量，换词就要重新转换（数秒到数分钟）。
这里把与查询形状有关的量全部变成输入，一张图服务任意 K 条查询：

  Spotter.mlpackage       image, tok, q, pad, use, pos, pw, sw -> out (1, 13K, H/4, W/4)
  QueryEncoder.mlpackage  glyphs, mask, back, qlen -> tok, q（每条新文字算一次）

掩码写成在半精度下精确的形式：注意力 <= 1，所以 where(use, att, 1) == max(att, 1 - use)。

用法：QTS_FONT_ROOT=<rt>/fonts <rt>/venv/bin/python tools/export_qts.py --ckpt <rt>/weights/final.pt --out <dir>
"""
from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path

import coremltools as ct
import numpy as np
import torch
import torch.nn.functional as F
from torch import nn

from qts.coreml_runtime import _load_model, export_patches
from qts.infer import Predictor
from qts.model.chain import _EPS, _U_MAX, N_SCALES
from qts.model.export import encode_frame

log = logging.getLogger("export_qts")


def chain_maps(att, use, pw, sw, radius, length):
    k = 2 * radius + 1
    supp = torch.maximum(att, 1.0 - use)
    one = torch.ones_like(att[:, :1])
    prefix, suffix = [], []
    r = one
    for i in range(length):
        r = torch.minimum(supp[:, i : i + 1], F.max_pool2d(r, k, 1, radius))
        prefix.append(r)
    s = one
    for i in range(length - 1, -1, -1):
        s = torch.minimum(supp[:, i : i + 1], F.max_pool2d(s, k, 1, radius))
        suffix.append(s)
    r_all = torch.cat(prefix, 1) * use
    s_all = torch.cat(suffix[::-1], 1) * use
    m = torch.minimum(r_all, s_all).amax(1, keepdim=True)
    return m, (r_all * pw).amax(1, keepdim=True), (s_all * sw).amax(1, keepdim=True)


class DynamicSpotter(nn.Module):
    def __init__(self, model, k, length, size):
        super().__init__()
        self.model, self.k, self.length = model, k, length
        self.h8, self.w8 = size[0] // 8, size[1] // 8

    def head(self, p_hat, slim8, ctx8, t, q, pad, use, pos, pw, sw):
        m, length = self.model, self.length
        al = m.aligner
        vals = torch.cat([al.val(t), pos], -1)
        s = al.scale()
        keys = F.normalize(al.key(t), dim=-1, eps=1e-6) * s
        n_hat = F.normalize(al.null, dim=0, eps=1e-6) * s
        lg = F.conv2d(p_hat, torch.cat([keys, n_hat[None]], 0)[:, :, None, None])
        null = (lg[:, length:] + al.null_bias).clamp(-60.0, 60.0)
        att = torch.softmax(torch.cat([lg[:, :length] + pad, null], 1), dim=1)[:, :length]
        x = torch.cat([F.conv2d(att, vals.t()[:, :, None, None]), att.sum(1, keepdim=True)], 1)
        x8 = F.pixel_unshuffle(x, 2)
        ch = m.chain
        att8 = F.max_pool2d(att, 2)
        odd = bool(self.h8 % 2 or self.w8 % 2)
        fine = F.max_pool2d(torch.cat(chain_maps(att8, use, pw, sw, ch.radius, length), 1), 3, 1, 1)
        coarse = torch.cat(chain_maps(F.max_pool2d(att8, 2, 2, ceil_mode=odd), use, pw, sw, ch.radius, length), 1)
        coarse = F.interpolate(F.max_pool2d(coarse, 3, 1, 1), scale_factor=2.0, mode="nearest")[:, :, : self.h8, : self.w8]
        mm = torch.cat([fine[:, :1], coarse[:, :1]], 1)
        temp = ch.log_temp.exp().clamp(0.2, 5.0).view(1, N_SCALES, 1, 1)
        u = ((torch.log(mm + _EPS) - ch.bounded_log_theta().view(1, N_SCALES, 1, 1)) / temp).clamp(-_U_MAX, _U_MAX)
        feats = torch.cat([mm, u / _U_MAX, fine[:, 1:2], coarse[:, 1:2], fine[:, 2:3], coarse[:, 2:3]], 1)
        return m.aggregator(x8, slim8, ctx8, q, feats)

    def forward(self, image, tok, q, pad, use, pos, pw, sw):
        p_hat, slim8, ctx8 = encode_frame(self.model, image)
        L = self.length
        return torch.cat([
            self.head(p_hat, slim8, ctx8, tok[0, k], q[0, k : k + 1],
                      *(v[0, k].reshape(1, L, 1, 1) for v in (pad, use)), pos[0, k],
                      *(v[0, k].reshape(1, L, 1, 1) for v in (pw, sw)))
            for k in range(self.k)], 1)


class QueryEnc(nn.Module):
    """一条查询：字形位图 -> tok / q。back、qlen 是整数下标。"""

    def __init__(self, model, length):
        super().__init__()
        self.e, self.length = model.query, length

    def forward(self, glyphs, mask, back, qlen):
        e, L = self.e, self.length
        x = e.glyph.net((glyphs - 0.2) * 3.0)
        g = e.glyph.norm(e.glyph.fc(x.flatten(1)))
        t = g[None] + e.pos_f.weight[:L][None] + e.pos_b(back) + e.len_emb(qlen)[:, None, :]
        t = t * mask[..., None]
        for blk in e.blocks:
            t = blk(t, mask > 0.5)
        t = e.norm(t) * mask[..., None]
        return t, t.sum(1) / mask.sum(1, keepdim=True)


def shape_inputs(max_len, length, inks):
    """inks: 每条查询的 ink 布尔列表。返回 pad/use/pos/pw/sw。与 Swift 侧 QueryShape 保持一致。"""
    K = len(inks)
    pad = np.full((1, K, length), -1e4, np.float32)
    use, pw, sw = (np.zeros((1, K, length), np.float32) for _ in range(3))
    pos = np.zeros((1, K, length, 4), np.float32)
    for k, ink in enumerate(inks):
        n = len(ink)
        for i in range(n):
            pad[0, k, i] = 0
            use[0, k, i] = float(ink[i])
            pw[0, k, i] = (i + 1) / n
            sw[0, k, i] = (n - i) / n
            pos[0, k, i] = (i / max_len, i / (n - 1) if n > 1 else 0.5, float(i == 0), float(i == n - 1))
    return pad, use, pos, pw, sw


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--k", type=int, default=6)
    ap.add_argument("--length", type=int, default=24)
    # M4 Pro 神经引擎、6 条查询：1280x736 37 ms，960x544 17 ms，640x384 7.3 ms；并发提交没有收益
    ap.add_argument("--size", default="640x384")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    w, h = map(int, a.size.split("x"))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    model, ckpt = _load_model(Path(a.ckpt))
    pred = Predictor(model, device="cpu", amp=False)
    assert ckpt.get("glyph_fingerprint") in (None, pred.renderer.fingerprint()), "字体与训练时不一致"
    words = ["Take this rusted key.", "Beyond the cellar door", "Cloudflare", "冒険の書", "LV 45", "Press [E] to interact"]
    words = [words[i % len(words)][: a.length] for i in range(a.k)]
    L = a.length
    with torch.inference_mode():
        enc = pred._query_batch(words)
    n0 = enc["tok"].shape[2]
    tok = torch.zeros(1, a.k, L, enc["tok"].shape[-1])
    tok[:, :, :n0] = enc["tok"].float()
    q = enc["q"].float().clone()
    inks = [[bool(enc["qink"][0, k, i]) for i in range(len(t))] for k, t in enumerate(words)]
    extra = [torch.from_numpy(x) for x in shape_inputs(model.cfg.max_len, L, inks)]
    names = ["image", "tok", "q", "pad", "use", "pos", "pw", "sw"]

    image = torch.rand(1, 3, h, w) * 255.0
    g = DynamicSpotter(model, a.k, L, (h, w)).eval()
    args = (image, tok, q, *extra)
    with export_patches(), torch.no_grad():
        ref = g(*args).numpy()
        # 与上游固定形状的图逐值对照：改写必须是恒等变换
        from qts.model.export import MultiQueryGraph
        shapes = [(len(t), enc["qmask"][0, k, : len(t)].clone(), enc["qink"][0, k, : len(t)].clone()) for k, t in enumerate(words)]
        ref0 = MultiQueryGraph(model, shapes, size=(h, w)).eval()(image, tok, q).numpy()
        log.info("改写 vs 上游（fp32）max|diff| = %.2e", np.abs(ref - ref0).max())
        traced = torch.jit.trace(g, args, check_trace=False)
    t0 = time.perf_counter()
    ml = ct.convert(traced, inputs=[ct.TensorType(name=n, shape=tuple(x.shape), dtype=np.float16) for n, x in zip(names, args)],
                    outputs=[ct.TensorType(name="out", dtype=np.float16)], convert_to="mlprogram",
                    compute_precision=ct.precision.FLOAT16, minimum_deployment_target=ct.target.macOS15)
    ml.save(str(out / "Spotter.mlpackage"))
    log.info("Spotter 转换 %.1fs", time.perf_counter() - t0)

    qe = QueryEnc(model, L).eval()
    gl = torch.from_numpy(np.stack([pred.renderer.render(c) for c in words[0]])).float() / 255.0
    n = len(words[0])
    glyphs = torch.zeros(L, 1, 32, 32)
    glyphs[:n, 0] = gl.reshape(n, 32, 32)
    mask = torch.zeros(1, L)
    mask[0, :n] = 1
    back = torch.tensor([[max(n - 1 - i, 0) for i in range(L)]], dtype=torch.int32)
    qlen = torch.tensor([n], dtype=torch.int32)
    with torch.no_grad():
        t1, q1 = qe(glyphs, mask, back, qlen)
        log.info("查询编码 vs 上游 tok %.2e q %.2e", (t1[0, :n] - tok[0, 0, :n]).abs().max(), (q1[0] - q[0, 0]).abs().max())
        tq = torch.jit.trace(qe, (glyphs, mask, back, qlen), check_trace=False)
    mq = ct.convert(tq, inputs=[ct.TensorType(name="glyphs", shape=glyphs.shape, dtype=np.float32), ct.TensorType(name="mask", shape=mask.shape, dtype=np.float32),
                                ct.TensorType(name="back", shape=back.shape, dtype=np.int32), ct.TensorType(name="qlen", shape=qlen.shape, dtype=np.int32)],
                    outputs=[ct.TensorType(name="tok", dtype=np.float32), ct.TensorType(name="q", dtype=np.float32)],
                    convert_to="mlprogram", compute_precision=ct.precision.FLOAT32, minimum_deployment_target=ct.target.macOS15)
    mq.save(str(out / "QueryEncoder.mlpackage"))
    (out / "meta.json").write_text(json.dumps({"k": a.k, "length": L, "size": [w, h], "max_len": model.cfg.max_len, "tok_dim": int(tok.shape[-1]),
                                               "glyph_fingerprint": pred.renderer.fingerprint()}, indent=1))

    feed = {n: x.numpy().astype(np.float16) for n, x in zip(names, args)}
    for unit in ("CPU_AND_NE", "CPU_AND_GPU"):
        t0 = time.perf_counter()
        m = ct.models.MLModel(str(out / "Spotter.mlpackage"), compute_units=getattr(ct.ComputeUnit, unit))
        load = time.perf_counter() - t0
        ts = []
        for _ in range(25):
            t0 = time.perf_counter()
            o = m.predict(feed)["out"]
            ts.append((time.perf_counter() - t0) * 1e3)
        o = np.asarray(o, np.float32).reshape(a.k, 13, -1)
        r = ref.reshape(a.k, 13, -1)
        log.info("%s: 首次加载 %.1fs, 中位 %.1f ms, match diff %.3f / 量程 %.1f, geo diff %.3f / 量程 %.1f", unit, load, np.median(ts[5:]),
                 np.abs(o[:, 0] - r[:, 0]).max(), np.abs(r[:, 0]).max(), np.abs(o[:, 1:] - r[:, 1:]).max(), np.abs(r[:, 1:]).max())


if __name__ == "__main__":
    main()

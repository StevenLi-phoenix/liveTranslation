"""导出 Windows / Linux 用的 ONNX 版 QTS，结构与 export_qts.py 完全相同（可换词）。

  spotter.onnx        image, tok, q, pad, use, pos, pw, sw -> out
  query_encoder.onnx  glyphs, mask, back, qlen -> tok, q
用法同 export_qts.py。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import types
from pathlib import Path

import numpy as np
import torch

if "coremltools" not in sys.modules:
    try:
        import coremltools  # noqa: F401
    except ImportError:  # 非 mac 环境没有，也用不到
        sys.modules["coremltools"] = types.ModuleType("coremltools")
sys.path.insert(0, str(Path(__file__).parent))
from export_qts import DynamicSpotter, QueryEnc, shape_inputs  # noqa: E402
from qts.coreml_runtime import _load_model, export_patches  # noqa: E402
from qts.infer import Predictor  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--ckpt", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--k", type=int, default=6, help="一次查几条")
a = ap.parse_args()
K, L, W, H = a.k, 24, 640, 384
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)
model, _ = _load_model(Path(a.ckpt))
pred = Predictor(model, device="cpu", amp=False)
words = ["Take this rusted key.", "Beyond the cellar door", "Cloudflare", "冒険の書", "LV 45", "Press [E] to interact"][:K]
with torch.inference_mode():
    enc = pred._query_batch(words)
n0 = enc["tok"].shape[2]
tok = torch.zeros(1, K, L, enc["tok"].shape[-1])
tok[:, :, :n0] = enc["tok"].float()
q = enc["q"].float().clone()
inks = [[bool(enc["qink"][0, k, i]) for i in range(len(t))] for k, t in enumerate(words)]
extra = [torch.from_numpy(x) for x in shape_inputs(model.cfg.max_len, L, inks)]
args = (torch.rand(1, 3, H, W) * 255.0, tok, q, *extra)
names = ["image", "tok", "q", "pad", "use", "pos", "pw", "sw"]
net = DynamicSpotter(model, K, L, (H, W)).eval()
with export_patches(), torch.no_grad():
    ref = net(*args).numpy()
    torch.onnx.export(net, args, str(out / "spotter.onnx"), input_names=names, output_names=["out"], opset_version=17, dynamo=False)
qe = QueryEnc(model, L).eval()
n = len(words[0])
glyphs = torch.zeros(L, 1, 32, 32)
glyphs[:n, 0] = torch.from_numpy(np.stack([pred.renderer.render(c) for c in words[0]])).float().reshape(n, 32, 32) / 255.0
mask = torch.zeros(1, L)
mask[0, :n] = 1
qa = (glyphs, mask, torch.tensor([[max(n - 1 - i, 0) for i in range(L)]], dtype=torch.int64), torch.tensor([n], dtype=torch.int64))
with torch.no_grad():
    qref = [x.numpy() for x in qe(*qa)]
    torch.onnx.export(qe, qa, str(out / "query_encoder.onnx"), input_names=["glyphs", "mask", "back", "qlen"], output_names=["tok", "q"], opset_version=17, dynamo=False)
(out / "meta.json").write_text(json.dumps({"k": K, "length": L, "size": [W, H], "max_len": model.cfg.max_len, "tok_dim": int(tok.shape[-1])}))

import onnxruntime as ort  # noqa: E402

s = ort.InferenceSession(str(out / "spotter.onnx"), providers=["CPUExecutionProvider"])
feed = {n: x.numpy() for n, x in zip(names, args)}
o = s.run(None, feed)[0]
t = time.perf_counter()
for _ in range(10):
    s.run(None, feed)
print(f"spotter 与 PyTorch 最大差 {np.abs(o - ref).max():.2e}，CPU {(time.perf_counter() - t) * 100:.0f} ms/次，{(out / 'spotter.onnx').stat().st_size / 1e6:.1f} MB")
e = ort.InferenceSession(str(out / "query_encoder.onnx"), providers=["CPUExecutionProvider"]).run(None, {n: x.numpy() for n, x in zip(["glyphs", "mask", "back", "qlen"], qa)})
print("query_encoder 最大差", max(float(np.abs(x - y).max()) for x, y in zip(e, qref)))

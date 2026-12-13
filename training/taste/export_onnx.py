"""Export encoder + trained heads to one ONNX file, quantise to int8, embed metadata.

    uv run --group taste python -m training.taste.export_onnx OUT_DIR/heads.pt models/taste/taste_int8.onnx

The app loads the result via TASTE_MODEL_PATH (default models/taste/taste_int8.onnx).
Inputs:  pixel_values float32 [N,3,224,224] (see app.taste.preprocess)
Outputs: score float32 [N]   (ranking score; app maps it to 0-100 with the stored calibration)
         flaw_probs [N,K]    (probability of each flaw type, names in metadata)
Metadata key "taste": JSON with encoder, licence, mean/std, flaw names and calibration.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import torch

from training.taste import taste_lib as tl


def export(heads_path: Path, out_path: Path, quantize: bool = True) -> Path:
    import onnx

    heads, ck = tl.load_heads(heads_path)
    net = tl.TasteNet(tl.Encoder(ck["encoder"]), heads).eval()
    dummy = torch.zeros(2, 3, tl.IMAGE_SIZE, tl.IMAGE_SIZE)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        fp32 = Path(tmp) / "taste_fp32.onnx"
        names = {"input_names": ["pixel_values"], "output_names": ["score", "flaw_probs"]}
        try:  # TorchScript exporter: no extra packages; deprecated in recent torch releases
            torch.onnx.export(
                net, (dummy,), str(fp32), **names, opset_version=17, dynamo=False,
                dynamic_axes={"pixel_values": {0: "batch"}, "score": {0: "batch"}, "flaw_probs": {0: "batch"}},
            )
        except Exception as exc:  # newer torch: dynamo exporter (pip install onnxscript)
            print(f"TorchScript export failed ({exc}); trying the dynamo exporter")
            batch = torch.export.Dim("batch", min=1, max=64)
            torch.onnx.export(net, (dummy,), str(fp32), **names, opset_version=18, dynamo=True,
                              dynamic_shapes={"pixel_values": {0: batch}}, external_data=False)
        src = fp32
        if quantize:
            from onnxruntime.quantization import QuantType, quantize_dynamic

            q = Path(tmp) / "taste_int8.onnx"
            quantize_dynamic(str(fp32), str(q), weight_type=QuantType.QInt8)
            src = q
        model = onnx.load(str(src))
        entry = model.metadata_props.add()
        entry.key, entry.value = "taste", tl.dumps_meta(ck)
        onnx.save(model, str(out_path))
    return out_path


def check(onnx_path: Path, heads_path: Path | None = None) -> dict:
    """Load with onnxruntime, time one slide, and compare with PyTorch when heads are given."""
    import onnxruntime as ort

    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    x = np.random.default_rng(0).normal(size=(1, 3, tl.IMAGE_SIZE, tl.IMAGE_SIZE)).astype(np.float32)
    sess.run(None, {"pixel_values": x})  # warm-up
    t0 = time.perf_counter()
    for _ in range(5):
        score, probs = sess.run(None, {"pixel_values": x})
    info = {"ms_per_slide": round((time.perf_counter() - t0) / 5 * 1000, 1), "flaw_outputs": probs.shape[-1],
            "size_mb": round(onnx_path.stat().st_size / 1e6, 1)}
    if heads_path:
        heads, ck = tl.load_heads(heads_path)
        net = tl.TasteNet(tl.Encoder(ck["encoder"]), heads).eval()
        with torch.no_grad():
            ref = net(torch.from_numpy(x))[0].numpy()
        info["abs_diff_vs_torch"] = float(np.abs(ref - score).max())
    return info


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("heads", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--no-quantize", action="store_true")
    args = ap.parse_args(argv)
    path = export(args.heads, args.out, quantize=not args.no_quantize)
    print(path, check(path, args.heads))
    return 0


if __name__ == "__main__":
    sys.exit(main())

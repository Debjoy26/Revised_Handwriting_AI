#!/usr/bin/env python3
"""One-off TrOCR ONNX export for the L5 re-read lane (ocr-service/ocr/htr.py).

Produces models/htr/encoder.onnx + models/htr/decoder.onnx (monolithic) from
microsoft/trocr-base-handwritten (MIT). Run in a THROWAWAY venv with:
    python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
    python -m pip install transformers optimum-onnx onnx onnxruntime onnxscript accelerate
    python tools/export_trocr_onnx.py
(~2 GB of downloads; keep the venv outside git. This split-pass script exists
because a single combined export OOMs on 8 GB RAM machines.)
"""
import os

import torch
from transformers import VisionEncoderDecoderModel

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models", "htr")

print("loading microsoft/trocr-base-handwritten ...", flush=True)
model = VisionEncoderDecoderModel.from_pretrained("microsoft/trocr-base-handwritten")
model.eval()
torch.set_grad_enabled(False)

# --- encoder: pixel_values [1,3,384,384] -> last_hidden_state [1,seq,768]
class Enc(torch.nn.Module):
    def __init__(self, m):
        super().__init__()
        self.encoder = m.encoder

    def forward(self, pixel_values):
        return self.encoder(pixel_values=pixel_values).last_hidden_state

enc = Enc(model)
px = torch.zeros(1, 3, 384, 384)
print("exporting encoder ...", flush=True)
torch.onnx.export(
    enc, (px,), os.path.join(OUT, "encoder.onnx"),
    input_names=["pixel_values"], output_names=["last_hidden_state"],
    dynamic_axes={"pixel_values": {0: "batch"}, "last_hidden_state": {0: "batch"}},
    opset_version=17, do_constant_folding=True,
)
print("encoder done", flush=True)

# --- decoder: TrOCRForCausalLM (RoBERTa-style) runs its own output_projection;
# calling it directly avoids the VisionEncoderDecoderModel wrapper that insists
# on re-running the encoder.
class Dec(torch.nn.Module):
    def __init__(self, m):
        super().__init__()
        self.decoder = m.decoder

    def forward(self, input_ids, encoder_hidden_states):
        return self.decoder(input_ids=input_ids, encoder_hidden_states=encoder_hidden_states).logits

dec = Dec(model)
ids = torch.ones(1, 4, dtype=torch.int64)
hid = torch.zeros(1, 577, 768)
print("exporting decoder ...", flush=True)
torch.onnx.export(
    dec, (ids, hid), os.path.join(OUT, "decoder.onnx"),
    input_names=["input_ids", "encoder_hidden_states"], output_names=["logits"],
    dynamic_axes={
        "input_ids": {0: "batch", 1: "seq"},
        "encoder_hidden_states": {0: "batch", 1: "enc_seq"},
        "logits": {0: "batch", 1: "seq"},
    },
    opset_version=17, do_constant_folding=True,
)
print("decoder done", flush=True)

# --- torch may write external-data companions; merge into single files
import onnx
for name in ("encoder", "decoder"):
    p = os.path.join(OUT, name + ".onnx")
    m = onnx.load(p, load_external_data=True)
    onnx.save(m, p)
    print("monolithic", name + ".onnx saved", flush=True)

# --- ORT load sanity check
import onnxruntime as ort
for name in ("encoder", "decoder"):
    s = ort.InferenceSession(os.path.join(OUT, name + ".onnx"))
    print(name, "inputs:", [(i.name, i.shape) for i in s.get_inputs()])
print("ALL DONE", flush=True)

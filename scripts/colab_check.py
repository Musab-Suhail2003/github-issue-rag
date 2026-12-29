"""Runs on Colab: confirm a GPU, internet access and a live session."""
import time
import urllib.request

import torch

assert torch.cuda.is_available(), "no GPU"
print("GPU:", torch.cuda.get_device_name(0), flush=True)
with urllib.request.urlopen("https://huggingface.co/api/models/BAAI/bge-small-en-v1.5", timeout=30) as r:
    print("Hugging Face:", r.status, flush=True)

# Colab may end sessions that bypass the notebook page, so stay busy for a while.
x = torch.randn(2000, 2000, device="cuda")
start = time.time()
for minute in range(1, 11):
    while time.time() - start < minute * 60:
        x = torch.nn.functional.normalize(x @ x)
        torch.cuda.synchronize()
    print(f"alive after {minute} min", flush=True)
print("COLAB_CHECK_OK", flush=True)

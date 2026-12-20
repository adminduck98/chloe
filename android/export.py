"""Экспорт фиксированного окна и проверка совпадения с PyTorch."""
import json
from pathlib import Path
import torch
from chloe.dialogue import Chat, PAIRS, WINDOW, encode

out = Path(__file__).parent / "build/assets"
out.mkdir(parents=True, exist_ok=True)
chat = Chat()
torch.backends.mha.set_fastpath_enabled(False)
ids = torch.zeros((1, WINDOW), dtype=torch.long)
torch.onnx.export(chat.model, ids, str(out/"model.onnx"), input_names=["input"], output_names=["logits"],
                  opset_version=17, dynamo=False)
(out/"answers.json").write_text(json.dumps(PAIRS, ensure_ascii=False), encoding="utf8")
import onnxruntime as ort
session = ort.InferenceSession(str(out/"model.onnx"))
for text, _ in PAIRS:
    data, pos = encode(text.split("|")[0])
    ids = torch.tensor([data])
    actual = session.run(None, {"input": ids.numpy()})[0]
    torch.testing.assert_close(chat.model(ids)[0, pos], torch.from_numpy(actual[0, pos]), rtol=1e-4, atol=1e-4)
print("Проверено тем:", len(PAIRS))

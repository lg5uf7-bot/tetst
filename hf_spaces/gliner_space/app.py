"""HF Space 2: GLiNER ONNX INT8 FastAPI Microservice (/ner/batch)."""
from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI
from gliner import GLiNER
from pydantic import BaseModel

app = FastAPI(title="Startup Jobs GLiNER NER Space", version="1.0.0")

MODEL_ID = os.getenv("GLINER_MODEL_ID", "urchade/gliner_small-v2.1")
_model: GLiNER | None = None


def get_model() -> GLiNER:
    global _model
    if _model is None:
        _model = GLiNER.from_pretrained(MODEL_ID, load_onnx_model=True, onnx_model_file="onnx/model_int8.onnx")
    return _model


class NerItem(BaseModel):
    id: str
    text: str


class NerBatchRequest(BaseModel):
    items: list[NerItem]
    labels: list[str]
    threshold: float = 0.36


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "model": MODEL_ID}


@app.post("/ner/batch")
def ner_batch(req: NerBatchRequest) -> dict[str, Any]:
    model = get_model()
    results = []
    for item in req.items:
        ents = model.predict_entities(item.text[:5600], req.labels, threshold=req.threshold)
        results.append([
            {"text": e["text"], "label": e["label"], "score": round(float(e["score"]), 3)}
            for e in ents
        ])
    return {"results": results}

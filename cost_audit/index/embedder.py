"""The e5 sentence embedder (fastembed, ONNX, CPU)."""

from __future__ import annotations

from pathlib import Path

import numpy as np

DEFAULT_MODEL = "intfloat/multilingual-e5-base"
E5_MODELS = {"intfloat/multilingual-e5-small": 384, "intfloat/multilingual-e5-base": 768}


class Embedder:
    """multilingual-e5 via fastembed (ONNX, CPU). e5 expects 'query: ' / 'passage: ' prefixes."""

    def __init__(self, model: str):
        from fastembed import TextEmbedding
        from fastembed.common.model_description import ModelSource, PoolingType

        if model in E5_MODELS and model not in {m["model"] for m in TextEmbedding.list_supported_models()}:
            TextEmbedding.add_custom_model(
                model=model, pooling=PoolingType.MEAN, normalization=True,
                sources=ModelSource(hf=model), dim=E5_MODELS[model], model_file="onnx/model.onnx",
            )
        self.model = TextEmbedding(model, cache_dir=str(Path.home() / ".cache" / "fastembed"))

    def passages(self, texts: list[str]) -> np.ndarray:
        return self._embed([f"passage: {t}" for t in texts])

    def query(self, text: str) -> np.ndarray:
        return self._embed([f"query: {text}"])[0]

    def _embed(self, texts: list[str]) -> np.ndarray:
        vectors = np.array(list(self.model.embed(texts, batch_size=16)), dtype=np.float32)
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)

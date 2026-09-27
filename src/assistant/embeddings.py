import numpy as np
from openai import AsyncOpenAI


class EmbeddingError(Exception):
    pass


class Embedder:
    def __init__(self, base_url: str, api_key: str, model: str):
        self.model = model
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=30)

    async def embed(self, text: str) -> np.ndarray:
        try:
            response = await self._client.embeddings.create(
                model=self.model, input=text, encoding_format="float"
            )
        except Exception as e:
            raise EmbeddingError(f"Embedding request to {self.model} failed: {e}") from e
        if not response.data:
            raise EmbeddingError(f"Embedding response from {self.model} contained no data")
        return np.asarray(response.data[0].embedding, dtype=np.float32)

import pytest

from backend.app import main


@pytest.fixture(autouse=True)
def use_deterministic_test_embeddings(monkeypatch):
    def fake_embed_text(text: str) -> list[float]:
        normalized = text.casefold()
        if "chair" in normalized or "seat" in normalized:
            return [1.0, 0.0]
        if "network" in normalized or "server" in normalized:
            return [0.0, 1.0]
        return [0.70710678, 0.70710678]

    monkeypatch.setattr(main, "embed_text", fake_embed_text)

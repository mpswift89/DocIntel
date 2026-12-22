"""The learning aids are part of the product, so they are tested too."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
import yaml

from app.config import ROOT, load_settings

MODULES = [p for p in sorted((ROOT / "app").rglob("*.py")) if p.name != "__init__.py"]


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(ROOT)))
def test_every_module_explains_itself(path: Path) -> None:
    docstring = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))) or ""
    for part in ("Role:", "Production failure mode:", "Interview talking point:"):
        assert part in docstring, f"{path.name} lacks {part!r}"


@pytest.mark.parametrize("folder", ["llm", "prompting", "rag", "tools", "finetuning", "eval"])
def test_every_area_has_try_changing_hints(folder: str) -> None:
    files = [*(ROOT / "app" / folder).rglob("*.py"), *(ROOT / "app" / folder).rglob("*.yaml")]
    assert sum(f.read_text(encoding="utf-8").count("TRY CHANGING:") for f in files) >= 1


def test_no_framework_or_placeholder_sneaks_in() -> None:
    for path in MODULES:
        source = path.read_text(encoding="utf-8")
        assert "langchain" not in source.lower() and "llama_index" not in source.lower()
        # RAGAS measures the pipeline from outside. If the pipeline needed it, it would be a framework.
        assert path.name == "ragas_eval.py" or not re.search(r"^\s*(from|import) ragas", source, re.MULTILINE)
        assert "TODO" not in source and "FIXME" not in source


def test_unknown_config_keys_fail(tmp_path: Path) -> None:
    data = yaml.safe_load((ROOT / "configs/default.yaml").read_text(encoding="utf-8"))
    data["rag"]["chunk_sise"] = 10
    path = tmp_path / "typo.yaml"
    path.write_text(yaml.safe_dump(data, default_flow_style=False), encoding="utf-8")
    with pytest.raises(ValueError, match="chunk_sise"):
        load_settings(path)


def test_modified_config_changes_only_what_it_lists() -> None:
    default, modified = load_settings(), load_settings("configs/modified.yaml")
    assert modified.rag.retriever.mode == "vector_only" != default.rag.retriever.mode
    assert modified.rag.retriever.top_k == default.rag.retriever.top_k and modified.app == default.app


def test_env_overrides_apply(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_MODEL", "qwen")
    settings = load_settings()
    assert (settings.llm.provider, settings.llm.model) == ("ollama", "qwen")

.PHONY: install doctor test lint fmt synth demo-data eval eval-courier eval-ollama eval-claude serve live

install:        ## install dependencies (Python 3.13 via uv)
	uv sync

doctor:         ## check Tesseract, the model and the data dir
	uv run docintel doctor

test:           ## offline test suite (no model needed)
	uv run pytest

live:           ## tests against the real local model
	DOCINTEL_LIVE_TESTS=1 uv run pytest -m live

lint:
	uv run ruff check src tests
	uv run ruff format --check src tests

fmt:
	uv run ruff check --fix src tests
	uv run ruff format src tests

synth:          ## regenerate the synthetic messy PDFs
	uv run docintel synth --out data/synthetic

demo-data:      ## 100 Dominican courier invoices for a client demo (digital, scans, phone photos)
	uv run docintel synth --set courier --out data/courier

eval-courier:   ## the 100 courier invoices with the rules baseline
	uv run docintel --provider rules eval --data data/courier --workers 4 --gate --min-field-accuracy 0.90

eval:           ## evaluation with the rules baseline (what CI runs)
	uv run docintel --provider rules eval --data data/synthetic --gate --min-field-accuracy 0.90

eval-ollama:    ## evaluation with the local model
	uv run docintel --provider ollama eval --data data/synthetic --gate

eval-claude:    ## evaluation with Claude (spends money: ~29 documents)
	uv run docintel --provider anthropic eval --data data/synthetic --gate

serve:
	uv run docintel serve --port 8000

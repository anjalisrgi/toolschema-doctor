# Contributing to `toolschema-doctor`

Contributions are welcome!

## Development setup

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

## Running checks

```bash
ruff check src tests
pytest -q
```

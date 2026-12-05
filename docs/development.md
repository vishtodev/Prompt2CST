# Development & Contributor Workflow

See [../CONTRIBUTING.md](../CONTRIBUTING.md) and [../AGENTS.md](../AGENTS.md) for non-negotiable architecture and security rules.

## Coding Standards

- **Python target**: 3.11 (`pyproject.toml`: `requires-python = ">=3.11,<3.12"`).
- **Schemas**: Strict Pydantic v2 models (`ConfigDict(extra="forbid")`); reject unknown keys at trust boundaries.
- **Deterministic RF & EM compilation**: Keep all RF math in Python modules (`calculations.py`, `design.py`, `optimizer/`), and generate CST/openEMS operations strictly from typed `DesignIR`.
- **Line length & imports**: Configured via `[tool.ruff]` (`line-length = 88`, rules `E4`, `E7`, `E9`, `F`, `I`).

## Running Offline Verification

```bash
# Full unittest suite
python -m unittest discover -s tests -v

# Pytest suite
python -m pytest -q

# Syntax & bytecode compilation check
python -m compileall -q src tests

# Installed dependency consistency
python -m pip check

# QML static syntax lint
pyside6-qmllint -I src/prompt2cst/qml src/prompt2cst/qml/*.qml

# Optional linter & static type checks (if installed)
python -m ruff check src tests
python -m mypy src
```

## Testing & Mocking Boundaries

- Mock **only** the external COM/CST or openEMS solver boundary in offline tests.
- Never fabricate full-wave S11 datasets or label synthetic results as `VERIFIED_SIMULATION`.
- Run `tests/test_repository.py` to confirm version alignment, QML packaging, and absence of committed API keys before pushing.

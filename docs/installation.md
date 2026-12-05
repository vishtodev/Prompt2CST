# Installation & Environment Guide

## Prerequisites

- **Python**: **3.11** (`>=3.11,<3.12`) — required by `pyproject.toml` and verified by `prompt2cst doctor` / `tests/test_readiness.py`.
- **Operating System**:
  - Windows 10/11 for CST Studio Suite 2026 COM automation (`pywin32` installed automatically on Windows).
  - Windows, Linux, or macOS for core planning, agent runtime, optimizer, surrogate framework, and openEMS workflows.

## 1. Standard Setup

```bash
git clone https://github.com/vishtodev/Prompt2CST.git
cd Prompt2CST
python -m venv .venv
```

Activate and install editable package + dev tools:

- **Windows PowerShell**:
  ```powershell
  .\.venv\Scripts\Activate.ps1
  python -m pip install --upgrade pip
  python -m pip install -e ".[dev]"
  ```
- **Linux / macOS**:
  ```bash
  source .venv/bin/activate
  python -m pip install --upgrade pip
  python -m pip install -e ".[dev]"
  ```

Or run the repository helper scripts: `setup.bat` / `setup.ps1` (Windows) or `./setup.sh` (Linux/macOS).

## 2. Diagnostic Check (`doctor`)

```bash
python -m prompt2cst doctor
```

Inspects:
- Python version (must be 3.11)
- Required packages (`PySide6`, `PyYAML`, `httpx`, `mcp`, `pydantic`, `numpy`, `scikit-learn`, `scipy`)
- Optional `OPENROUTER_API_KEY` environment configuration (never commit keys!)
- External `openEMS` / `CSXCAD` runtime discovery
- External `CST Studio Suite 2026` availability

## 3. Windows Security / Application Control Note

If deploying inside a OneDrive-synced folder on Windows 11 with Smart App Control / Application Control policies enabled, executing `.venv\Scripts\python.exe` inside a synced cloud directory may be blocked by OS policy. In that scenario, create `.venv` in a local non-synced directory (e.g., `C:\venvs\prompt2cst`) and install this repo in editable mode:

```powershell
python -m venv C:\venvs\prompt2cst
C:\venvs\prompt2cst\Scripts\python.exe -m pip install -e ".[dev]"
```

## 4. Optional OpenRouter Configuration

Copy `.env.example` (if present) or set `OPENROUTER_API_KEY` locally when testing LLM-backed workspace planning features. Core deterministic synthesis, optimization, `agent --mode mock`, and all offline unit tests run with **zero API keys**.

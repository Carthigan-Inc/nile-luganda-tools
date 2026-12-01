# Nile-Luganda-Tools

[![Dataset on Hugging Face](https://img.shields.io/badge/Hugging%20Face-carthigan--research%2FNile--Luganda--Tools-2A2A2A)](https://huggingface.co/datasets/carthigan-research/Nile-Luganda-Tools)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-2A2A2A)](LICENSE)

Reproducible dataset builder, strict schema validator, and evaluation harness for **Nile-Luganda-Tools** (`v1.1`)—an open Apache 2.0 tool-calling and on-device assistant benchmark for **Luganda (`lg`)** and everyday **Kampala Luglish** (Luganda–English code-switching), created by **Carthigan Research** ([carthigan.com/research](https://carthigan.com/research)).

The compiled Parquet (`data/*.parquet`), JSONL (`jsonl/*.jsonl`), and native-speaker QA review sheets are hosted on Hugging Face:
**[huggingface.co/datasets/carthigan-research/Nile-Luganda-Tools](https://huggingface.co/datasets/carthigan-research/Nile-Luganda-Tools)**

---

## Dataset Summary (`v1.1`)

| Statistic | Value |
|---|---|
| **Total examples** | **6,068** (deduplicated, zero prompt leakage across splits) |
| **Splits** | `train`: 4,856 · `validation`: 606 · `test`: 606 (stratified by tool & register) |
| **Registers** | `luganda`: 3,021 (49.8%) · `luglish`: 3,047 (50.2%) |
| **Tools covered** | **22 / 22** mobile actions (`136–316` rows each) + **408** multi-tool chains + **200** clarification turns + **556** `no_tool` controls |
| **License** | Apache 2.0 |

### East African Luganda Clock Conventions

All natural Luganda time expressions follow authentic East African clock telling rather than literal English hour numbers:

| Luganda Expression | Normalized 24-Hour Time |
|---|---|
| `ssaawa kkumi n'ebbiri ez'enkya` | `06:00` |
| `ssaawa emu ez'enkya` | `07:00` |
| `ssaawa bbiri ez'enkya` | `08:00` |
| `ssaawa mukaaga ez'emisana` | `12:00` |
| `ssaawa musanvu ez'emisana` | `13:00` |
| `ssaawa emu ey'akawungeezi` | `19:00` |
| `ssaawa bbiri ez'ekiro` | `20:00` |

Kampala Luglish prompts use standard Western clock phrasing (`6:30am` → `06:30`, `7pm` → `19:00`).

---

## Quickstart

### 1. Load directly from Hugging Face

```python
from datasets import load_dataset
import json

ds = load_dataset("carthigan-research/Nile-Luganda-Tools")
row = ds["test"][0]

print(row["register"], "->", row["expected_tool"])
print("User:", row["user_prompt"])
print("Expected calls:", json.loads(row["tool_calls_json"]))
```

### 2. Reproduce locally from source

```bash
uv run --with pyarrow python build_dataset.py
```

This deterministically generates and validates all 6,068 examples into `data/*.parquet`, `jsonl/*.jsonl`, and `review/native_review_sheet.csv`.

### 3. Evaluate any local or hosted model

`eval_harness.py` evaluates any OpenAI-compatible server (`llama-server`, vLLM, Ollama, LM Studio, or hosted APIs) against the held-out `validation` or `test` split. It parses Pythonic Ramesses calls (`<|tool_call_start|>[fn(arg="val")]<|tool_call_end|>`), `<tool_call>{...}</tool_call>` JSON tags, and native OpenAI `tool_calls` arrays.

```bash
# Verify harness integrity in oracle mode (100% expected across all splits)
uv run python eval_harness.py --split test --oracle

# Benchmark a local llama.cpp server (llama-server -m model.gguf --port 8080)
uv run python eval_harness.py \
  --split test \
  --base-url http://127.0.0.1:8080/v1 \
  --model my-local-model \
  --out results_test.json
```

Metrics reported:
- **Tool Selection Exact Accuracy** (exact ordered tool sequence match)
- **Full Tool + Arguments Exact Accuracy** (normalized structured & Ugandan `+256` phone/time match)
- **East African Clock Accuracy** (isolated Luganda clock conversion score)
- **No-Tool False-Positive Rate** (hallucinated tool calls on `no_tool` & `clarification` turns)
- Breakdown by **register** (`luganda` vs `luglish`) and all **10 categories**.

---

## Repository Structure

```text
.
├── build_dataset.py   # Deterministic generator + strict schema & leakage validator
├── eval_harness.py    # OpenAI-compatible benchmark runner + dual-syntax tool parser
├── pyproject.toml     # Python package metadata (uv compatible)
└── LICENSE            # Apache License 2.0
```

---

## Contributing & Native-Speaker Review

All `v1.1` records carry `needs_native_review = true`. Native Luganda speakers can review `review/native_review_sheet.csv` (exported on Hugging Face or via `build_dataset.py`) and open a Pull Request or Discussion on Hugging Face with dialect, phrasing, or orthography improvements.

---

## Citation

```bibtex
@dataset{carthigan_nile_luganda_tools_2026,
  title     = {Nile-Luganda-Tools: A Luganda and Kampala Luglish Tool-Calling Dataset for On-Device Assistants},
  author    = {{Carthigan Research}},
  year      = {2026},
  publisher = {Hugging Face},
  url       = {https://huggingface.co/datasets/carthigan-research/Nile-Luganda-Tools}
}
```

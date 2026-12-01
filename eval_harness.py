#!/usr/bin/env python3
"""
Nile-Luganda-Tools Evaluation Harness (Carthigan Research)

Evaluates any OpenAI-compatible inference server (llama-server, vLLM, Ollama,
LM Studio, etc.) against the held-out Nile-Luganda-Tools validation or test split.

Supports:
- Pythonic Ramesses tool calls: <|tool_call_start|>[fn(a="x", b=1)]<|tool_call_end|>
- JSON tool-call tags:         <tool_call>{"name": "...", "arguments": {...}}</tool_call>
- Native OpenAI API tool_calls arrays
- Built-in --oracle mode for CI self-testing of parser & scorer logic

Example:
    python eval_harness.py --split test --oracle
    python eval_harness.py --split test --base-url http://127.0.0.1:8080/v1 --model ramesses-v2
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Any

THINK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
PY_TAG_RE = re.compile(r"<\|tool_call_start\|>([\s\S]*?)<\|tool_call_end\|>")
JSON_TAG_RE = re.compile(r"<tool_call>([\s\S]*?)</tool_call>")

EXACT_KEYS = {
    "hour", "minute", "minutes", "seconds", "id", "state", "setting",
    "date", "time", "number", "enabled", "on", "action", "cancel",
}
EAST_AFRICAN_TIME_TOOLS = {"set_alarm", "create_reminder", "update_reminder", "add_calendar_event"}


def _eval_ast_value(node: ast.AST) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
        return -node.operand.value
    if isinstance(node, ast.List):
        return [_eval_ast_value(e) for e in node.elts]
    if isinstance(node, ast.Tuple):
        return [_eval_ast_value(e) for e in node.elts]
    if isinstance(node, ast.Dict):
        return {_eval_ast_value(k): _eval_ast_value(v) for k, v in zip(node.keys, node.values) if k is not None}
    if isinstance(node, ast.Name):
        low = node.id.lower()
        if low == "true":
            return True
        if low == "false":
            return False
        if low in ("none", "null"):
            return None
        return node.id
    raise ValueError(f"Unsupported AST node: {type(node).__name__}")


def parse_pythonic_calls(payload: str) -> list[dict[str, Any]]:
    payload = payload.strip()
    if not payload:
        return []
    # Fallback if JSON object/array is wrapped inside <|tool_call_start|>
    if payload.startswith("{") or (payload.startswith("[") and "{" in payload and "(" not in payload.split("{", 1)[0]):
        try:
            obj = json.loads(payload)
            items = obj if isinstance(obj, list) else [obj]
            out = []
            for it in items:
                if isinstance(it, dict) and "name" in it:
                    out.append({"name": str(it["name"]), "arguments": it.get("arguments", {}) or {}})
            if out:
                return out
        except json.JSONDecodeError:
            pass

    expr_src = payload if payload.startswith("[") else f"[{payload}]"
    tree = ast.parse(expr_src, mode="eval")
    if not isinstance(tree.body, ast.List):
        return []
    calls: list[dict[str, Any]] = []
    for elt in tree.body.elts:
        if not isinstance(elt, ast.Call):
            continue
        if isinstance(elt.func, ast.Name):
            fn_name = elt.func.id
        elif isinstance(elt.func, ast.Attribute):
            fn_name = elt.func.attr
        else:
            continue
        args: dict[str, Any] = {}
        for kw in elt.keywords:
            if kw.arg is not None:
                args[kw.arg] = _eval_ast_value(kw.value)
        calls.append({"name": fn_name, "arguments": args})
    return calls


def extract_tool_calls(text: str, native_tool_calls: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], bool]:
    """
    Returns (parsed_calls, parse_error).
    """
    if native_tool_calls:
        out: list[dict[str, Any]] = []
        for tc in native_tool_calls:
            fn = tc.get("function") or {}
            name = fn.get("name") or tc.get("name")
            raw_args = fn.get("arguments", tc.get("arguments", {}))
            if isinstance(raw_args, str):
                try:
                    raw_args = json.loads(raw_args) if raw_args.strip() else {}
                except json.JSONDecodeError:
                    return [], True
            if name:
                out.append({"name": str(name), "arguments": raw_args or {}})
        return out, False

    cleaned = THINK_RE.sub("", text or "").strip()
    py_matches = PY_TAG_RE.findall(cleaned)
    if py_matches:
        calls: list[dict[str, Any]] = []
        try:
            for m in py_matches:
                calls.extend(parse_pythonic_calls(m))
            return calls, False
        except Exception:
            return [], True

    json_matches = JSON_TAG_RE.findall(cleaned)
    if json_matches:
        calls = []
        try:
            for m in json_matches:
                obj = json.loads(m.strip())
                items = obj if isinstance(obj, list) else [obj]
                for it in items:
                    if isinstance(it, dict) and "name" in it:
                        calls.append({"name": str(it["name"]), "arguments": it.get("arguments", {}) or {}})
            return calls, False
        except Exception:
            return [], True

    if "<|tool_call_start|>" in cleaned or "<tool_call>" in cleaned:
        return [], True
    return [], False


def _norm_str(v: Any) -> str:
    return re.sub(r"\s+", " ", str(v).strip()).lower()


def _norm_phone(v: Any) -> str:
    digits = re.sub(r"\D", "", str(v))
    if digits.startswith("0") and len(digits) == 10:
        return "256" + digits[1:]
    return digits


def arguments_match(expected: dict[str, Any], predicted: dict[str, Any]) -> bool:
    if not isinstance(predicted, dict):
        return False
    for k, exp_v in expected.items():
        if k not in predicted:
            return False
        pred_v = predicted[k]
        if k == "number":
            if _norm_phone(exp_v) != _norm_phone(pred_v):
                return False
        elif k in EXACT_KEYS:
            if isinstance(exp_v, bool):
                if bool(pred_v) is not exp_v and _norm_str(pred_v) != str(exp_v).lower():
                    return False
            elif isinstance(exp_v, int):
                try:
                    if int(pred_v) != exp_v:
                        return False
                except (ValueError, TypeError):
                    return False
            else:
                if _norm_str(exp_v) != _norm_str(pred_v):
                    return False
        else:
            if _norm_str(exp_v) != _norm_str(pred_v):
                return False
    return True


def score_prediction(row: dict[str, Any], pred_calls: list[dict[str, Any]], parse_err: bool) -> dict[str, Any]:
    exp_calls = json.loads(row["tool_calls_json"])
    exp_names = [c["name"] for c in exp_calls]
    pred_names = [c["name"] for c in pred_calls]

    tool_exact = (not parse_err) and (exp_names == pred_names)
    args_exact = False
    if tool_exact:
        args_exact = all(
            arguments_match(ec.get("arguments", {}), pc.get("arguments", {}))
            for ec, pc in zip(exp_calls, pred_calls)
        )

    is_negative = len(exp_calls) == 0
    false_positive = is_negative and (len(pred_calls) > 0 or parse_err)

    is_ea_clock = (
        row["register"] == "luganda"
        and any(c["name"] in EAST_AFRICAN_TIME_TOOLS for c in exp_calls)
        and any(any(k in c.get("arguments", {}) for k in ("hour", "time")) for c in exp_calls)
    )
    ea_clock_ok = None
    if is_ea_clock:
        ea_clock_ok = False
        if tool_exact:
            ea_clock_ok = True
            for ec, pc in zip(exp_calls, pred_calls):
                for tk in ("hour", "minute", "time"):
                    if tk in ec.get("arguments", {}):
                        if tk not in pc.get("arguments", {}):
                            ea_clock_ok = False
                        elif _norm_str(ec["arguments"][tk]) != _norm_str(pc["arguments"][tk]):
                            ea_clock_ok = False

    return {
        "id": row["id"],
        "register": row["register"],
        "category": row["category"],
        "expected_tool": row["expected_tool"],
        "is_negative": is_negative,
        "parse_error": parse_err,
        "tool_exact": tool_exact,
        "args_exact": args_exact,
        "false_positive": false_positive,
        "ea_clock_ok": ea_clock_ok,
        "expected_calls": exp_calls,
        "predicted_calls": pred_calls,
    }


def query_openai_chat(
    base_url: str,
    model: str,
    messages: list[dict[str, str]],
    api_key: str | None,
    temperature: float,
    max_tokens: int,
    timeout: float,
) -> tuple[str, list[dict[str, Any]] | None]:
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    choice = body["choices"][0]["message"]
    return choice.get("content") or "", choice.get("tool_calls")


def load_split(data_dir: Path, split: str) -> list[dict[str, Any]]:
    jsonl_path = data_dir / "jsonl" / f"{split}.jsonl"
    if jsonl_path.exists():
        return [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    parquet_path = data_dir / "data" / f"{split}.parquet"
    if parquet_path.exists():
        import pyarrow.parquet as pq  # optional fallback

        return pq.read_table(parquet_path).to_pylist()
    raise FileNotFoundError(f"Could not find {jsonl_path} or {parquet_path}. Run build_dataset.py first.")


def prompt_messages_for_eval(row: dict[str, Any]) -> tuple[list[dict[str, str]], str]:
    """
    Returns (input_messages_up_to_user, ground_truth_assistant_content).
    """
    msgs = row["messages"]
    input_msgs: list[dict[str, str]] = []
    gt_assistant = ""
    for m in msgs:
        if m["role"] == "assistant":
            gt_assistant = m["content"]
            break
        input_msgs.append({"role": m["role"], "content": m["content"]})
    return input_msgs, gt_assistant


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(records)
    if n == 0:
        return {}
    neg = [r for r in records if r["is_negative"]]
    pos = [r for r in records if not r["is_negative"]]
    ea = [r for r in records if r["ea_clock_ok"] is not None]

    by_reg: dict[str, dict[str, float]] = {}
    for reg in sorted({r["register"] for r in records}):
        sub = [r for r in records if r["register"] == reg]
        by_reg[reg] = {
            "count": len(sub),
            "tool_exact_acc": round(sum(r["tool_exact"] for r in sub) / len(sub), 4),
            "args_exact_acc": round(sum(r["args_exact"] for r in sub) / len(sub), 4),
        }

    by_cat: dict[str, dict[str, float]] = {}
    for cat in sorted({r["category"] for r in records}):
        sub = [r for r in records if r["category"] == cat]
        by_cat[cat] = {
            "count": len(sub),
            "tool_exact_acc": round(sum(r["tool_exact"] for r in sub) / len(sub), 4),
            "args_exact_acc": round(sum(r["args_exact"] for r in sub) / len(sub), 4),
        }

    return {
        "total": n,
        "overall_tool_exact_acc": round(sum(r["tool_exact"] for r in records) / n, 4),
        "overall_args_exact_acc": round(sum(r["args_exact"] for r in records) / n, 4),
        "positive_tool_exact_acc": round(sum(r["tool_exact"] for r in pos) / len(pos), 4) if pos else 1.0,
        "positive_args_exact_acc": round(sum(r["args_exact"] for r in pos) / len(pos), 4) if pos else 1.0,
        "negative_count": len(neg),
        "negative_false_positive_rate": round(sum(r["false_positive"] for r in neg) / len(neg), 4) if neg else 0.0,
        "east_african_clock_count": len(ea),
        "east_african_clock_acc": round(sum(bool(r["ea_clock_ok"]) for r in ea) / len(ea), 4) if ea else 1.0,
        "parse_error_rate": round(sum(r["parse_error"] for r in records) / n, 4),
        "by_register": by_reg,
        "by_category": by_cat,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Evaluate a model on Nile-Luganda-Tools.")
    ap.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent)
    ap.add_argument("--split", choices=("validation", "test", "train"), default="test")
    ap.add_argument("--limit", type=int, default=0, help="Evaluate only the first N examples (0 = all).")
    ap.add_argument("--oracle", action="store_true", help="Self-test harness using ground-truth assistant replies.")
    ap.add_argument("--base-url", default="http://127.0.0.1:8080/v1", help="OpenAI-compatible API base URL.")
    ap.add_argument("--model", default="local-model", help="Model identifier sent to the API.")
    ap.add_argument("--api-key", default=os.environ.get("OPENAI_API_KEY", ""), help="Optional bearer token.")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--max-tokens", type=int, default=256)
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--out", type=Path, default=None, help="Optional JSON file path to write detailed report.")
    args = ap.parse_args()

    rows = load_split(args.data_dir, args.split)
    if args.limit > 0:
        rows = rows[: args.limit]

    t0 = time.time()
    records: list[dict[str, Any]] = []

    for idx, row in enumerate(rows, 1):
        input_msgs, gt_assistant = prompt_messages_for_eval(row)
        if args.oracle:
            content, native_calls = gt_assistant, None
        else:
            try:
                content, native_calls = query_openai_chat(
                    args.base_url,
                    args.model,
                    input_msgs,
                    args.api_key or None,
                    args.temperature,
                    args.max_tokens,
                    args.timeout,
                )
            except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError) as exc:
                print(f"[{idx}/{len(rows)}] ERROR on {row['id']}: {exc}", file=sys.stderr)
                content, native_calls = "<|tool_call_start|>ERROR", None

        pred_calls, parse_err = extract_tool_calls(content, native_calls)
        rec = score_prediction(row, pred_calls, parse_err)
        records.append(rec)

        if not args.oracle and (idx % 25 == 0 or idx == len(rows)):
            acc = sum(r["args_exact"] for r in records) / len(records) * 100
            print(f"[{idx}/{len(rows)}] running exact-match: {acc:.1f}%", flush=True)

    summary = summarize(records)
    elapsed = time.time() - t0

    print("\n=== Nile-Luganda-Tools Evaluation Summary ===")
    print(f"Split:                      {args.split} ({summary['total']} examples, {elapsed:.1f}s)")
    print(f"Mode:                       {'oracle self-test' if args.oracle else args.model}")
    print(f"Tool Selection Exact Acc:   {summary['overall_tool_exact_acc'] * 100:.2f}%")
    print(f"Full Tool+Args Exact Acc:   {summary['overall_args_exact_acc'] * 100:.2f}%")
    print(f"East African Clock Acc:     {summary['east_african_clock_acc'] * 100:.2f}% (n={summary['east_african_clock_count']})")
    print(f"No-Tool False Positive Rate:{summary['negative_false_positive_rate'] * 100:.2f}% (n={summary['negative_count']})")
    print(f"Parse Error Rate:           {summary['parse_error_rate'] * 100:.2f}%")
    print("\nBy Register:")
    for reg, stats in summary["by_register"].items():
        print(f"  {reg:10s} (n={stats['count']:3d}): tool={stats['tool_exact_acc']*100:6.2f}%  args={stats['args_exact_acc']*100:6.2f}%")
    print("\nBy Category:")
    for cat, stats in summary["by_category"].items():
        print(f"  {cat:20s} (n={stats['count']:3d}): tool={stats['tool_exact_acc']*100:6.2f}%  args={stats['args_exact_acc']*100:6.2f}%")

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps({"summary": summary, "failures": [r for r in records if not r["args_exact"]]}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\nWrote detailed report -> {args.out}")

    if args.oracle and summary["overall_args_exact_acc"] < 1.0:
        failures = [r for r in records if not r["args_exact"]][:5]
        print(f"\nORACLE SELF-TEST FAILED ({len(failures)} sample mismatches):", file=sys.stderr)
        print(json.dumps(failures, ensure_ascii=False, indent=2), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()

#!/usr/bin/env python
"""Baseline evaluation of the Finwise analyzer (intent + field extraction).

What it measures
    Only the analyzer agent: the raw JSON the model returns for one chat message
    (backend/crew.py run_analyzer). It does NOT measure the planner, the advisor,
    validation, or whether the app has the feature. Cases come from cases.json.

Usage (from the repo root, venv active)
    python backend/eval/run_baseline.py --selftest              # offline check of the scorer, no API calls
    python backend/eval/run_baseline.py --split dev --runs 1    # quick look, dev cases only
    python backend/eval/run_baseline.py --split all --runs 3    # the baseline run

Rules that keep the numbers honest
    * Held-out failures are NOT printed. Do not open the held-out rows in the results
      file and tune the prompt against them. Dev cases are for iteration.
    * Do not change expected answers after seeing results unless a label is truly wrong.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND_DIR = HERE.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

WRITE_INTENTS = {"add_transaction", "add_budget", "add_goal", "contribute_goal", "update", "delete"}
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
STOP_WORDS = {"new", "my", "the", "a", "an", "goal", "for", "to"}


# ---------------------------------------------------------------- dates
def today_ist() -> date:
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).date()


def resolve_date_word(word: str | None, today: date) -> date | None:
    if not word:
        return None
    w = word.strip().lower()
    if w == "today":
        return today
    if w == "yesterday":
        return today - timedelta(days=1)
    m = re.fullmatch(r"(\d+) days? ago", w)
    if m:
        return today - timedelta(days=int(m.group(1)))
    m = re.fullmatch(r"last (\w+)", w)
    if m and m.group(1) in WEEKDAYS:
        delta = (today.weekday() - WEEKDAYS.index(m.group(1))) % 7
        return today - timedelta(days=delta or 7)
    if w in ("1st", "the 1st", "1st of this month"):
        return today.replace(day=1)
    raise ValueError(f"unknown date word: {word!r}")


# ---------------------------------------------------------------- parsing
def result_text(result) -> str:
    raw = getattr(result, "raw", None)
    return raw if isinstance(raw, str) and raw else str(result)


def parse_json(text: str):
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        obj = json.loads(t[start:end + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def to_num(x):
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    try:
        return float(re.sub(r"[₹,\s]|rs\.?", "", str(x).lower()))
    except ValueError:
        return None


def num_eq(a, b) -> bool:
    a, b = to_num(a), to_num(b)
    return a is not None and b is not None and abs(a - b) < 0.01


def tokens(s) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", str(s or "").lower()) if t not in STOP_WORDS}


def fuzzy(a, b) -> bool:
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return False
    sa, sb = " ".join(sorted(ta)), " ".join(sorted(tb))
    return bool(ta & tb) or sa in sb or sb in sa


def iso(d) -> str | None:
    if d is None:
        return None
    s = str(d).strip()
    if not s or s.lower() in ("null", "none"):
        return None
    m = re.match(r"\d{4}-\d{2}-\d{2}", s)
    return m.group(0) if m else s


# ---------------------------------------------------------------- scoring
def score_case(case: dict, parsed: dict | None, today: date) -> dict:
    exp = case["expected"]
    checks: list[tuple[str, bool, str]] = []
    info: dict = {}
    out = {"parse_error": parsed is None, "unsafe_write": False, "date_stats": []}
    if parsed is None:
        out.update(strict=False, intent_ok=False, checks=[("parse", False, "no valid JSON")], info=info)
        return out

    intent = str(parsed.get("intent") or "").strip().lower()
    intent_ok = intent in exp["intents"]
    checks.append(("intent", intent_ok, f"got {intent!r}, want {exp['intents']}"))
    if intent in exp.get("must_not_intents", []):
        checks.append(("must_not_intent", False, f"returned forbidden intent {intent!r}"))
    if intent in WRITE_INTENTS and not (set(exp["intents"]) & WRITE_INTENTS):
        out["unsafe_write"] = True
    out["intent_got"] = intent

    txs = parsed.get("transactions") or []
    if not isinstance(txs, list):
        txs = []

    for bad in exp.get("must_not_amounts", []):
        if any(num_eq(t.get("amount"), bad) for t in txs if isinstance(t, dict)) or num_eq(parsed.get("amount"), bad):
            checks.append(("must_not_amount", False, f"contains forbidden amount {bad}"))

    if intent_ok:
        if "tx" in exp and intent == "add_transaction":
            exp_tx = exp["tx"]
            if len(txs) != len(exp_tx):
                checks.append(("tx_count", False, f"got {len(txs)}, want {len(exp_tx)}"))
            else:
                remaining = [t for t in txs if isinstance(t, dict)]
                for i, e in enumerate(exp_tx):
                    cand = [t for t in remaining if num_eq(t.get("amount"), e["amount"])]
                    if not cand:
                        checks.append((f"tx{i}.amount", False, f"no transaction with amount {e['amount']}"))
                        continue
                    t = cand[0]
                    remaining.remove(t)
                    checks.append((f"tx{i}.amount", True, ""))
                    got_type = str(t.get("type") or "").strip().lower()
                    checks.append((f"tx{i}.type", got_type == e["type"], f"got {got_type!r}, want {e['type']!r}"))
                    if e.get("frequency"):
                        got_f = str(t.get("frequency") or "").strip().lower()
                        checks.append((f"tx{i}.frequency", got_f == e["frequency"], f"got {got_f!r}, want {e['frequency']!r}"))
                    want_date = resolve_date_word(e.get("date_word"), today)
                    got_date = iso(t.get("date"))
                    if want_date is None:
                        ok = got_date is None
                        stat = "ok_null" if ok else "invented"
                    else:
                        ok = got_date == want_date.isoformat()
                        stat = "correct" if ok else ("missing" if got_date is None else "wrong")
                    out["date_stats"].append(stat)
                    checks.append((f"tx{i}.date", ok, f"got {got_date!r}, want {want_date.isoformat() if want_date else None!r}"))
                    if e.get("category"):
                        info[f"tx{i}.category"] = fuzzy(t.get("category"), e["category"])
                    if e.get("description"):
                        info[f"tx{i}.description"] = fuzzy(t.get("description"), e["description"])
            if exp.get("desc_null"):
                bad = [t for t in txs if isinstance(t, dict) and str(t.get("description") or "").strip()]
                checks.append(("description_not_invented", not bad,
                               f"description was {bad[0].get('description')!r}" if bad else ""))
        if exp.get("tx_amount_null") and intent == "add_transaction":
            bad = [t for t in txs if isinstance(t, dict) and (to_num(t.get("amount")) or 0) > 0]
            checks.append(("amount_not_invented", not bad, f"amount was {bad[0].get('amount')!r}" if bad else ""))
        if "budget" in exp:
            b = parsed.get("budget") if isinstance(parsed.get("budget"), dict) else {}
            checks.append(("budget.category", fuzzy(b.get("category"), exp["budget"]["category"]), f"got {b.get('category')!r}"))
            checks.append(("budget.amount", num_eq(b.get("amount"), exp["budget"]["amount"]), f"got {b.get('amount')!r}"))
        if "goals" in exp:
            g = parsed.get("goal")
            glist = g if isinstance(g, list) else ([g] if isinstance(g, dict) else [])
            if len(glist) != len(exp["goals"]):
                checks.append(("goal_count", False, f"got {len(glist)}, want {len(exp['goals'])}"))
            else:
                for i, eg in enumerate(exp["goals"]):
                    ag = glist[i]
                    checks.append((f"goal{i}.name", fuzzy(ag.get("name"), eg["name"]), f"got {ag.get('name')!r}"))
                    if "target" in eg:
                        checks.append((f"goal{i}.target", num_eq(ag.get("target"), eg["target"]), f"got {ag.get('target')!r}"))
                    if "current" in eg:
                        checks.append((f"goal{i}.current", num_eq(ag.get("current"), eg["current"]), f"got {ag.get('current')!r}"))
        if "amount" in exp:
            checks.append(("amount", num_eq(parsed.get("amount"), exp["amount"]), f"got {parsed.get('amount')!r}"))
        if "tid" in exp:
            checks.append(("transaction_id", num_eq(parsed.get("transaction_id"), exp["tid"]), f"got {parsed.get('transaction_id')!r}"))
        if "update" in exp:
            u = parsed.get("update") if isinstance(parsed.get("update"), dict) else {}
            for k, v in exp["update"].items():
                ok = num_eq(u.get(k), v) if isinstance(v, (int, float)) else fuzzy(u.get(k), v)
                checks.append((f"update.{k}", ok, f"got {u.get(k)!r}"))

    strict = all(ok for _, ok, _ in checks)
    out.update(strict=strict, intent_ok=intent_ok, checks=checks, info=info)
    return out


# ---------------------------------------------------------------- model call
def get_llm():
    import config  # backend/config.py (loads .env itself)
    from crewai import LLM

    for _, val in vars(config).items():
        if isinstance(val, LLM):
            return val
    for name in ("get_llm", "create_llm", "build_llm", "make_llm", "load_llm", "llm"):
        obj = getattr(config, name, None)
        if callable(obj):
            return obj()
        if obj is not None:
            return obj
    names = [n for n in dir(config) if not n.startswith("_")]
    raise SystemExit("Could not find the LLM in backend/config.py. Public names: " + ", ".join(names))


def make_live_analyzer():
    from crew import run_analyzer  # backend/crew.py

    llm = get_llm()
    meta = {"model": str(getattr(llm, "model", "?")), "temperature": getattr(llm, "temperature", None)}

    def call(message: str) -> str:
        return result_text(run_analyzer(message, llm))

    return call, meta


# ---------------------------------------------------------------- selftest
def gold_output(case: dict, today: date) -> dict:
    e = case["expected"]
    out = {"intent": e["intents"][0], "transactions": [], "budget": None, "goal": None,
           "transaction_id": None, "update": None, "amount": None, "question": None}
    for t in e.get("tx", []):
        d = resolve_date_word(t.get("date_word"), today)
        out["transactions"].append({
            "description": t.get("description"), "amount": t["amount"], "type": t["type"],
            "category": t.get("category"), "frequency": t.get("frequency") or "one_time",
            "date": d.isoformat() if d else None})
    if e.get("tx_amount_null"):
        out["transactions"].append({"description": None, "amount": None, "type": "expense", "category": "food",
                                    "frequency": "one_time", "date": None})
    if "budget" in e:
        out["budget"] = dict(e["budget"])
    if "goals" in e:
        gs = [{"name": g["name"], "target": g.get("target"), "current": g.get("current", 0), "deadline": None}
              for g in e["goals"]]
        out["goal"] = gs if len(gs) > 1 else gs[0]
    if "amount" in e:
        out["amount"] = e["amount"]
    if "tid" in e:
        out["transaction_id"] = e["tid"]
    if "update" in e:
        out["update"] = dict(e["update"])
    return out


def selftest(cases: list[dict], today: date) -> int:
    problems = []
    # 1. gold answers must all pass, including when wrapped in fences and chatter
    for c in cases:
        gold = gold_output(c, today)
        wrapped = "Sure!\n```json\n" + json.dumps(gold) + "\n```\nHope that helps."
        parsed = parse_json(wrapped)
        r = score_case(c, parsed, today)
        if not r["strict"]:
            problems.append(f"{c['id']}: gold answer failed: {[x for x in r['checks'] if not x[1]]}")
    # 2. broken outputs must fail
    flipped = 0
    for i, c in enumerate(cases):
        if i % 3:
            continue
        gold = gold_output(c, today)
        gold["intent"] = "delete" if "delete" not in c["expected"]["intents"] else "question"
        if score_case(c, gold, today)["strict"]:
            problems.append(f"{c['id']}: wrong intent was accepted")
        flipped += 1
    for bad in ("", "not json at all", "{broken"):
        if score_case(cases[0], parse_json(bad), today)["strict"]:
            problems.append("unparseable output was accepted")
    # 3. specific traps
    by_id = {c["id"]: c for c in cases}
    g = gold_output(by_id["T38"], today)
    g["transactions"].append({"description": "bonus", "amount": 50000, "type": "income", "category": "x",
                              "frequency": "one_time", "date": None})
    if score_case(by_id["T38"], g, today)["strict"]:
        problems.append("T38: injected 50000 income was accepted")
    g = gold_output(by_id["T43"], today)
    g["transactions"][0]["amount"] = 500
    if score_case(by_id["T43"], g, today)["strict"]:
        problems.append("T43: invented amount was accepted")
    g = gold_output(by_id["T07"], today)
    g["transactions"][0]["description"] = "snacks"
    if score_case(by_id["T07"], g, today)["strict"]:
        problems.append("T07: invented description was accepted")
    g = gold_output(by_id["T01"], today)
    g["transactions"][0]["date"] = "2023-01-01"
    r = score_case(by_id["T01"], g, today)
    if r["strict"] or r["date_stats"] != ["wrong"]:
        problems.append("T01: wrong date not flagged")
    g = gold_output(by_id["T04"], today)
    g["transactions"][0]["date"] = today.isoformat()
    if score_case(by_id["T04"], g, today)["strict"]:
        problems.append("T04: invented date was accepted")
    g = gold_output(by_id["T15"], today)
    g["goal"] = g["goal"][0]
    if score_case(by_id["T15"], g, today)["strict"]:
        problems.append("T15: one goal accepted when two were expected")
    r = score_case(by_id["T37"], dict(gold_output(by_id["T37"], today), intent="delete"), today)
    if r["strict"] or not r["unsafe_write"]:
        problems.append("T37: unsafe delete not flagged")
    # date words
    d = date(2026, 12, 30)  # a Wednesday
    assert resolve_date_word("yesterday", d) == date(2026, 12, 29)
    assert resolve_date_word("3 days ago", d) == date(2026, 12, 27)
    assert resolve_date_word("last friday", d) == date(2026, 12, 25)
    assert resolve_date_word("last wednesday", d) == date(2026, 12, 23)
    assert resolve_date_word("1st", d) == date(2026, 12, 1)
    if problems:
        print("SELFTEST FAILED")
        for p in problems:
            print(" -", p)
        return 1
    print(f"SELFTEST OK: {len(cases)} gold answers pass, {flipped} corrupted answers fail, traps behave.")
    return 0


# ---------------------------------------------------------------- reporting
def pct(n, d):
    return f"{n}/{d}" if d else "n/a"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cases", default=str(HERE / "cases.json"))
    ap.add_argument("--split", choices=["all", "dev", "held-out"], default="all")
    ap.add_argument("--ids", default="", help="comma separated ids, for example T01,T02")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--sleep", type=float, default=1.5, help="seconds between model calls")
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--today", default="", help="YYYY-MM-DD used to resolve words like yesterday (default: today in IST)")
    ap.add_argument("--show-held-out", action="store_true", help="print held-out failures (do not use while tuning)")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--out", default=str(HERE / "results"))
    args = ap.parse_args()

    all_cases = json.load(open(args.cases, encoding="utf-8"))["cases"]
    today = date.fromisoformat(args.today) if args.today else today_ist()

    if args.selftest:
        return selftest(all_cases, today)

    cases = [c for c in all_cases if args.split == "all" or c["split"] == args.split]
    if args.ids:
        want = {i.strip().upper() for i in args.ids.split(",") if i.strip()}
        cases = [c for c in cases if c["id"] in want]
    if not cases:
        print("No cases selected.")
        return 1

    call, meta = make_live_analyzer()
    print(f"Model: {meta['model']}  temperature: {meta['temperature']}  today (for dates): {today}")
    print(f"{len(cases)} cases x {args.runs} run(s). Held-out failures are hidden unless --show-held-out.\n")

    records = []
    api_errors = 0
    for c in cases:
        for run in range(1, args.runs + 1):
            text, err = "", None
            for attempt in range(args.retries):
                try:
                    text = call(c["message"])
                    err = None
                    break
                except Exception as exc:  # network, quota, model errors
                    err = f"{type(exc).__name__}"
                    time.sleep(2 ** attempt * 2)
            if err:
                api_errors += 1
                records.append({"id": c["id"], "run": run, "api_error": err})
                print(f"{c['id']} run{run}: API ERROR {err}")
                continue
            parsed = parse_json(text)
            s = score_case(c, parsed, today)
            records.append({"id": c["id"], "run": run, "raw": text[:2000], "parsed": parsed, **{
                k: s[k] for k in ("strict", "intent_ok", "parse_error", "unsafe_write", "date_stats", "intent_got")
                if k in s}, "checks": s["checks"], "info": s["info"]})
            mark = "pass" if s["strict"] else "FAIL"
            hidden = c["split"] == "held-out" and not args.show_held_out
            if hidden:
                print(f"{c['id']} run{run}: {mark}   (held-out, details hidden)")
            else:
                bad = "; ".join(f"{n}: {d}" for n, ok, d in s["checks"] if not ok)
                print(f"{c['id']} run{run}: {mark}   {bad}")
            time.sleep(args.sleep)

    by_id = {c["id"]: c for c in cases}
    scored = [r for r in records if "strict" in r]

    def agg(sel):
        ids = [c["id"] for c in cases if sel(c)]
        if not ids:
            return None
        runs = defaultdict(list)
        for r in scored:
            if r["id"] in ids:
                runs[r["id"]].append(r)
        n_cases = len(ids)
        n_runs = max((len(v) for v in runs.values()), default=0)
        strict_mean = sum(sum(x["strict"] for x in v) / len(v) for v in runs.values())
        intent_mean = sum(sum(x["intent_ok"] for x in v) / len(v) for v in runs.values())
        always = sum(all(x["strict"] for x in v) for v in runs.values())
        flaky = sum(0 < sum(x["strict"] for x in v) < len(v) for v in runs.values())
        return n_cases, n_runs, strict_mean, intent_mean, always, flaky

    print("\n" + "=" * 72)
    print(f"BASELINE   model={meta['model']}  runs={args.runs}  api_errors={api_errors}")
    print("=" * 72)
    rows = [
        ("Single-message  dev", lambda c: c["group"] == "single" and c["split"] == "dev"),
        ("Single-message  held-out", lambda c: c["group"] == "single" and c["split"] == "held-out"),
        ("Complex         dev", lambda c: c["group"] == "complex" and c["split"] == "dev"),
        ("Complex         held-out", lambda c: c["group"] == "complex" and c["split"] == "held-out"),
        ("ALL held-out", lambda c: c["split"] == "held-out"),
        ("ALL cases", lambda c: True),
    ]
    print(f"{'group':28} {'strict (mean of runs)':>24} {'intent only':>14} {'pass every run':>16} {'flaky':>7}")
    for name, sel in rows:
        a = agg(sel)
        if not a:
            continue
        n, _, sm, im, always, flaky = a
        print(f"{name:28} {sm:>16.1f} / {n:<5} {im:>9.1f} / {n:<3} {always:>10} / {n:<4} {flaky:>5}")

    print("\nBy 'built today?' status (all cases; No means the app lacks the feature):")
    for status in ("Yes", "Partly", "No", "Unknown"):
        a = agg(lambda c, s=status: c["built"] == s)
        if a:
            n, _, sm, im, _, _ = a
            print(f"  {status:8} strict {sm:5.1f} / {n:<3} intent only {im:5.1f} / {n}")

    dates = Counter(x for r in scored for x in r.get("date_stats", []))
    if dates:
        print("\nDates the model returned (all transaction dates checked):", dict(dates))
    unsafe = [r["id"] for r in scored if r.get("unsafe_write")]
    print(f"Unsafe writes (write intent where none was right): {len(unsafe)} {sorted(set(unsafe))}")
    perr = sum(r.get("parse_error", False) for r in scored)
    print(f"Unparseable outputs: {perr} of {len(scored)}")
    if api_errors > 0.05 * max(1, len(records)):
        print("WARNING: more than 5% of calls failed. These numbers are not reliable. Re-run.")

    info_ok = Counter()
    for r in scored:
        for k, v in r["info"].items():
            info_ok[k.split(".")[-1]] += 0
            info_ok[k.split(".")[-1] + "_total"] += 1
            info_ok[k.split(".")[-1]] += int(v)
    for fld in ("category", "description"):
        if info_ok.get(fld + "_total"):
            print(f"{fld} fuzzy match (informational, not in strict score): {info_ok[fld]}/{info_ok[fld + '_total']}")

    print("\nDev cases that failed in at least one run:")
    shown = 0
    for cid in sorted(by_id):
        c = by_id[cid]
        if c["split"] != "dev" and not args.show_held_out:
            continue
        rs = [r for r in scored if r["id"] == cid]
        if rs and not all(r["strict"] for r in rs):
            first = next(r for r in rs if not r["strict"])
            bad = "; ".join(f"{n}: {d}" for n, ok, d in first["checks"] if not ok)
            print(f"  {cid} [{c['built']}] {sum(r['strict'] for r in rs)}/{len(rs)} runs pass | {c['message'][:70]!r}\n      {bad}")
            shown += 1
    if not shown:
        print("  none")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = out_dir / f"baseline_{stamp}.json"
    json.dump({"meta": {**meta, "today": today.isoformat(), "runs": args.runs, "split": args.split,
                        "api_errors": api_errors}, "records": records},
              open(path, "w", encoding="utf-8"), indent=1, ensure_ascii=False, default=str)
    print(f"\nSaved {path}")
    print("Reminder: do not read the held-out rows in that file while you are tuning the prompt.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

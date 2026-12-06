"""verifikasi_output — SECURITY tool (quantum-verification pattern).

Idea (borrowed from the Google Quantum AI verification approach):
instead of trusting one model output, sample the endpoint n times,
count how many samples VIOLATE a checkable criterion, and bound the
TRUE error rate with a Clopper-Pearson upper confidence bound.

Math
----
Given n samples with k observed errors, the Clopper-Pearson upper
bound at confidence 1 - delta is the smallest p such that

    P(X <= k | n, p) = delta,

i.e. the (1 - delta) quantile of Beta(k+1, n-k). We solve it by binary
search on p, evaluating the binomial CDF via the regularized incomplete
beta function (continued-fraction expansion, Numerical Recipes betacf)
— implemented here from scratch with `math` only, no scipy.

Defaults for small n
--------------------
log2_delta = -10  =>  delta = 2^-10 ~= 0.001 (99.9% confidence).
-128 (the quantum default) is WRONG here: with n=5, k=0 it gives a
bound of ~1 - 2^(-128/5) ~= 1.0, i.e. every check fails no matter how
good the output is. With -10, n=5, k=0 gives ~0.75 — still honest
(small n cannot prove a low error rate) but usable, and the bound
tightens fast as n grows (n=50, k=0 -> ~0.13).

Criteria (check.type):
- "contains": output must contain `keyword` (case-insensitive).
- "json_schema": output must be valid JSON matching a small schema
  subset: {"type": "object", "required": [...], "properties":
  {name: {"type": "string"|"number"|"integer"|"boolean"|"array"|"object"}}}.
- "equals": output.strip() must equal `expected` exactly.

Tamper check: the same criterion is run against a deliberately
corrupted output (keyword removed / JSON field dropped / text altered)
and must FAIL. If the tampered version passes, the criterion itself is
broken and tamper_test.passed is False.
"""
from __future__ import annotations

import json
import math

from ._common import llm_chat

TOOL_SPEC = {
    "name": "verifikasi_output",
    "description": (
        "Verify a model output (or sample an endpoint n times) against "
        "a checkable criterion (contains keyword / JSON schema / exact "
        "match), then bound the true error rate with a Clopper-Pearson "
        "upper bound. Includes a tamper check that must flag a "
        "corrupted output."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": "Prompt to sample from the endpoint "
                               "(required unless candidate_output is "
                               "given).",
            },
            "candidate_output": {
                "type": "string",
                "description": "A single output to check directly "
                               "instead of sampling the endpoint.",
            },
            "check": {
                "type": "object",
                "description": "Criterion: {\"type\": \"contains\", "
                               "\"keyword\": \"...\"} | {\"type\": "
                               "\"json_schema\", \"schema\": {...}} | "
                               "{\"type\": \"equals\", \"expected\": "
                               "\"...\"}.",
            },
            "n_samples": {
                "type": "integer",
                "description": "Samples to draw from the endpoint "
                               "(default 5; ignored when "
                               "candidate_output is given).",
            },
            "threshold": {
                "type": "number",
                "description": "Max allowed effective (upper-bound) "
                               "error rate (default 1/16 = 0.0625).",
            },
            "log2_delta": {
                "type": "number",
                "description": "log2 of delta for the Clopper-Pearson "
                               "bound (default -10, i.e. 99.9% "
                               "confidence). Do NOT use -128 with small "
                               "n — the bound becomes ~1.0.",
            },
            "model": {
                "type": "string",
                "description": "Model override for sampling.",
            },
            "max_tokens": {
                "type": "integer",
                "description": "Max output tokens per sample "
                               "(default 1024).",
            },
        },
        "required": ["check"],
    },
}

DEFAULT_LOG2_DELTA = -10
DEFAULT_THRESHOLD = 1 / 16


# --- regularized incomplete beta (Numerical Recipes betacf) --------

def _betacf(a: float, b: float, x: float) -> float:
    MAXIT, EPS, FPMIN = 200, 3e-14, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < FPMIN:
        d = FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, MAXIT + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN:
            d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN:
            c = FPMIN
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < EPS:
            break
    return h


def _betainc_reg(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                  + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _binom_cdf_le(k: int, n: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p), via I_{1-p}(n-k, k+1)."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    return _betainc_reg(n - k, k + 1, 1.0 - p)


def clopper_pearson_upper(k: int, n: int, delta: float) -> float:
    """Smallest p with P(X <= k | n, p) = delta (binary search)."""
    if n <= 0:
        return 1.0
    if k >= n:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if _binom_cdf_le(k, n, mid) > delta:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# --- criteria -------------------------------------------------------

def _check_one(output: str, check: dict) -> tuple[bool, str]:
    ctype = check.get("type")
    if ctype == "contains":
        kw = str(check.get("keyword") or "")
        if not kw:
            return False, "contains check needs 'keyword'"
        ok = kw.lower() in output.lower()
        return ok, "" if ok else f"keyword {kw!r} not found"
    if ctype == "equals":
        exp = str(check.get("expected") or "")
        ok = output.strip() == exp.strip()
        return ok, "" if ok else "output != expected"
    if ctype == "json_schema":
        schema = check.get("schema") or {}
        try:
            data = json.loads(output)
        except Exception as exc:
            return False, f"not valid JSON: {exc}"
        if schema.get("type") == "object" and not isinstance(data, dict):
            return False, "JSON is not an object"
        for field in schema.get("required") or []:
            if field not in data:
                return False, f"missing required field {field!r}"
        _types = {"string": str, "number": (int, float),
                  "integer": int, "boolean": bool, "array": list,
                  "object": dict}
        for fname, fspec in (schema.get("properties") or {}).items():
            if fname in data and isinstance(fspec, dict):
                want = _types.get(fspec.get("type"))
                if want and not isinstance(data[fname], want):
                    return False, (f"field {fname!r} has wrong type "
                                   f"(want {fspec.get('type')})")
                if want is int and isinstance(data[fname], bool):
                    return False, f"field {fname!r} is bool, not integer"
        return True, ""
    return False, f"unknown check type {ctype!r}"


def _tamper(output: str, check: dict) -> str:
    """Deliberately corrupt the output so the same check MUST fail."""
    ctype = check.get("type")
    if ctype == "contains":
        kw = str(check.get("keyword") or "")
        return output.replace(kw, "XXXTAMPEREDXXX").replace(
            kw.lower(), "xxxtamperedxxx") if kw else "tampered"
    if ctype == "equals":
        return output + " [TAMPERED]"
    if ctype == "json_schema":
        try:
            data = json.loads(output)
            if isinstance(data, dict):
                req = (check.get("schema") or {}).get("required") or []
                if req:
                    data.pop(req[0], None)
                else:
                    data["__tampered__"] = True
                return json.dumps(data)
            return "not json anymore"
        except Exception:
            return output + " [TAMPERED]"
    return output + " [TAMPERED]"


def verifikasi_output(**kwargs) -> dict:
    check = kwargs.get("check") or {}
    if not isinstance(check, dict) or not check.get("type"):
        return {"ok": False, "error": "check with a 'type' is required"}
    try:
        threshold = float(kwargs.get("threshold")
                          if kwargs.get("threshold") is not None
                          else DEFAULT_THRESHOLD)
        log2_delta = float(kwargs.get("log2_delta")
                           if kwargs.get("log2_delta") is not None
                           else DEFAULT_LOG2_DELTA)
        n_samples = int(kwargs.get("n_samples") or 5)
    except (TypeError, ValueError) as exc:
        return {"ok": False, "error": f"bad numeric param: {exc}"}
    n_samples = max(1, min(n_samples, 50))
    delta = 2.0 ** log2_delta

    outputs: list[str] = []
    sample_errors: list[str] = []
    if kwargs.get("candidate_output") is not None:
        outputs = [str(kwargs["candidate_output"])]
        effective_n = 1
    else:
        prompt = kwargs.get("prompt") or ""
        if not prompt.strip():
            return {"ok": False,
                    "error": "prompt is required when no "
                             "candidate_output is given"}
        try:
            max_tokens = int(kwargs.get("max_tokens") or 1024)
        except (TypeError, ValueError):
            max_tokens = 1024
        for _ in range(n_samples):
            res = llm_chat(prompt, model=kwargs.get("model") or None,
                           max_tokens=max_tokens, temperature=0.7)
            if not res.get("ok"):
                return {"ok": False,
                        "error": f"sampling failed: {res.get('error')}"}
            outputs.append(res["answer"])
        effective_n = len(outputs)

    k = 0
    for out in outputs:
        ok, why = _check_one(out, check)
        if not ok:
            k += 1
            sample_errors.append(why)
    empirical = k / effective_n
    upper = clopper_pearson_upper(k, effective_n, delta)
    passed = upper <= threshold

    # Tamper check: same criterion on corrupted output must FAIL.
    base = outputs[0] if outputs else ""
    tampered = _tamper(base, check)
    t_ok, t_why = _check_one(tampered, check)
    tamper_passed = not t_ok
    tamper_detail = ("tampered output correctly flagged: " + t_why) \
        if tamper_passed else \
        ("WARNING: tampered output PASSED the check — criterion is "
         "too weak to trust")

    return {
        "ok": True,
        "n_samples": effective_n,
        "errors": k,
        "value_errors": sample_errors,
        "empirical_error_rate": round(empirical, 4),
        "effective_error_rate": round(upper, 4),
        "threshold": threshold,
        "log2_delta": log2_delta,
        "delta": delta,
        "pass": passed,
        "tamper_test": {"passed": tamper_passed,
                        "detail": tamper_detail},
        "note": ("effective_error_rate is the Clopper-Pearson upper "
                 "bound at confidence 1-delta; with small n it stays "
                 "high even at 0 observed errors — that is honest, "
                 "not a bug."),
    }


if __name__ == "__main__":
    import json
    # Deterministic check on a given output (no LLM call).
    print(json.dumps(verifikasi_output(
        candidate_output='{"answer": 4, "unit": "count"}',
        check={"type": "json_schema", "schema": {
            "type": "object", "required": ["answer"],
            "properties": {"answer": {"type": "integer"}}}},
        threshold=1 / 16), indent=2))
    # Live sampling check.
    print(json.dumps(verifikasi_output(
        prompt="Reply with exactly the word YES and nothing else.",
        check={"type": "equals", "expected": "YES"},
        n_samples=3, max_tokens=256), indent=2))

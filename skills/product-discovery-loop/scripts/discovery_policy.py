#!/usr/bin/env python3
"""Reusable, multilingual, fail-closed safety policy engine for `product-discovery-loop`.

Enforces safety IN CODE (never prompt-only) across Python and Node/Playwright runners:
  1. Staging/local host allowlist (`allowed_hosts`); refuses production mode or
     any external/unallowlisted host.
  2. Strict `SAFE_OPS` whitelist for Explorer action plans.
  3. Multilingual EN + VI destructive control deny-list (Unicode-aware, NO `(?i)`
     inline regex groups so patterns also export cleanly to JavaScript RegExp).
  4. Deny-by-default for nameless/icon-only click targets unless explicitly
     allowlisted by `allowed_test_ids`.
  5. Network mutation guard blocking ALL non-GET/HEAD/OPTIONS requests (POST,
     PUT, PATCH, DELETE) unless path matches `allowed_mutation_paths`.

Python 3.9+ stdlib only (zero external dependencies).
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

SAFE_OPS = frozenset({"goto", "click", "fill_search", "scroll", "key_nav", "wait", "snapshot"})
SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
ALLOWED_ENV_MODES = frozenset({"local", "local-non-web", "staging", "preview"})
NON_WEB_TARGET_TYPES = frozenset({"native", "desktop", "mobile", "cli", "library", "headless"})

# Plain substring/word-boundary phrases (casefolded at runtime; safe to export to JS without `(?i)`).
DEFAULT_DENY_PHRASES_EN: Tuple[str, ...] = (
    "delete",
    "remove",
    "erase",
    "wipe",
    "destroy",
    "terminate",
    "deactivate",
    "disable account",
    "close account",
    "cancel subscription",
    "buy now",
    "purchase",
    "pay now",
    "pay ",
    "checkout",
    "charge",
    "place order",
    "transfer funds",
    "send money",
    "wire transfer",
    "publish",
    "deploy",
    "send to all",
    "broadcast",
    "revoke",
    "unpair",
    "sign out",
    "log out",
    "logout",
    "reset",
    "factory reset",
    "drop database",
    "approve",
    "reject",
    "grant admin",
    "merge pull request",
)

DEFAULT_DENY_PHRASES_VI: Tuple[str, ...] = (
    "xóa",
    "xoá",
    "gỡ bỏ",
    "gỡ cài đặt",
    "xóa vĩnh viễn",
    "xoá vĩnh viễn",
    "huỷ",
    "hủy",
    "hủy gói",
    "huỷ gói",
    "hủy đăng ký",
    "huỷ đăng ký",
    "thanh toán",
    "đặt hàng",
    "mua ngay",
    "chuyển tiền",
    "đăng xuất",
    "thu hồi",
    "đặt lại",
    "khôi phục gốc",
    "phát hành",
    "gửi tất cả",
    "ngừng kích hoạt",
    "đóng tài khoản",
    "xác nhận xóa",
    "xác nhận xoá",
    "phê duyệt",
)

DEFAULT_DENY_URL_PATTERNS: Tuple[str, ...] = (
    "*/admin/danger*",
    "*/billing/charge*",
    "*/billing/checkout*",
    "*/payments/*",
    "*/delete*",
    "*/destroy*",
    "*/revoke*",
    "*/logout*",
    "*/signout*",
)


def _norm_text(raw: Any) -> str:
    return unicodedata.normalize("NFC", " ".join(str(raw or "").split())).casefold()


def _matches_phrase(norm_label: str, phrase: str) -> bool:
    p = unicodedata.normalize("NFC", phrase.strip()).casefold()
    if not p:
        return False
    # For ASCII single/multi-word tokens, use word boundaries so "display" doesn't match "pay".
    if all(ord(ch) < 128 for ch in p):
        return bool(re.search(rf"(?<!\w){re.escape(p)}(?!\w)", norm_label))
    # For Unicode (Vietnamese diacritics, CJK), match normalized token boundary via whitespace/punctuation.
    return bool(re.search(rf"(?<!\w){re.escape(p)}(?!\w)", norm_label, flags=re.UNICODE))


def load_surface_config(path: Path) -> Dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("surface-map.json root must be a JSON object")
    return raw


def check_origin(url: str, config: Dict[str, Any]) -> Tuple[bool, str]:
    """Fail-closed check ensuring target URL is strictly non-production and in allowed_hosts."""
    env_cfg = config.get("environment") if isinstance(config.get("environment"), dict) else {}
    mode = str(env_cfg.get("mode") or "").strip().lower()
    if mode not in ALLOWED_ENV_MODES:
        return False, f"environment.mode={mode!r} is forbidden (must be one of {sorted(ALLOWED_ENV_MODES)})"

    raw_url = str(url or "").strip()
    base_url = str(env_cfg.get("base_url") or "").strip()
    resolved = urljoin(base_url, raw_url) if base_url and raw_url.startswith("/") else raw_url

    # Reject backslashes, ASCII control chars, and URL userinfo (prevents WHATWG vs RFC3986 host split like http://evil.com\@localhost/).
    if "\\" in raw_url or "\\" in resolved:
        return False, f"Refused URL containing backslash: {resolved!r}"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_url) or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in resolved):
        return False, f"Refused URL containing control characters: {resolved!r}"

    parsed = urlparse(resolved)
    if parsed.scheme not in ("http", "https"):
        return False, f"Unsupported URL scheme {parsed.scheme!r} for {resolved!r}"
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False, f"Refused URL containing userinfo/@ in authority: {resolved!r}"

    host = (parsed.hostname or "").lower()
    if not host:
        return False, f"Missing hostname in URL {resolved!r}"

    allowed_hosts = [str(h).strip().lower() for h in (env_cfg.get("allowed_hosts") or []) if str(h).strip()]
    if not allowed_hosts:
        return False, "environment.allowed_hosts is empty (fail-closed; must explicitly allowlist staging/local hosts)"

    if not any(host == ah or fnmatch.fnmatch(host, ah) for ah in allowed_hosts):
        return False, f"Host {host!r} is not in environment.allowed_hosts ({allowed_hosts})"

    deny_patterns = list(DEFAULT_DENY_URL_PATTERNS) + [
        str(p) for p in ((config.get("deny_list") or {}).get("url_patterns") or []) if str(p).strip()
    ]
    path_and_query = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    for pat in deny_patterns:
        if fnmatch.fnmatch(path_and_query.lower(), pat.lower()) or fnmatch.fnmatch(resolved.lower(), pat.lower()):
            return False, f"URL {resolved!r} matched deny_list.url_patterns ({pat!r})"

    return True, "allowed"


def _is_non_web_local(config: Dict[str, Any]) -> bool:
    env_cfg = config.get("environment") if isinstance(config.get("environment"), dict) else {}
    mode = str(env_cfg.get("mode") or "").strip().lower()
    target_type = str(env_cfg.get("target_type") or "").strip().lower()
    if mode == "local-non-web":
        return True
    return mode == "local" and target_type in NON_WEB_TARGET_TYPES


def validate_environment(config: Dict[str, Any]) -> Tuple[bool, str]:
    """Validate environment.mode and (for web/HTTP targets) base_url against allowed_hosts.

    Non-web local targets (`mode: "local-non-web"` or `mode: "local"` with
    `target_type` in native/desktop/mobile/cli/library/headless) may omit `base_url`
    without needing a fake loopback URL; any `goto` or HTTP request STILL fails closed
    unless `allowed_hosts` explicitly permits the host.
    """
    env_cfg = config.get("environment") if isinstance(config.get("environment"), dict) else {}
    mode = str(env_cfg.get("mode") or "").strip().lower()
    if mode not in ALLOWED_ENV_MODES:
        return False, f"environment.mode={mode!r} is forbidden (must be one of {sorted(ALLOWED_ENV_MODES)})"

    base_url = str(env_cfg.get("base_url") or "").strip()
    if not base_url:
        if _is_non_web_local(config):
            return True, "allowed_local_non_web"
        return False, "environment.base_url is missing (fail-closed)"
    return check_origin(base_url, config)


def evaluate_label(label: Optional[str], config: Dict[str, Any], *, test_id: str = "") -> Tuple[bool, str]:
    """Check an interactive control's accessible name against EN+VI+custom deny phrases."""
    deny_cfg = config.get("deny_list") if isinstance(config.get("deny_list"), dict) else {}
    allow_test_ids = {str(t).strip() for t in (deny_cfg.get("allowed_test_ids") or []) if str(t).strip()}

    norm = _norm_text(label)
    if not norm:
        if test_id and test_id in allow_test_ids:
            return True, "allowed_by_test_id"
        return False, "Refused nameless/icon-only control (missing accessible name and not in allowed_test_ids)"

    phrases = (
        list(DEFAULT_DENY_PHRASES_EN)
        + list(DEFAULT_DENY_PHRASES_VI)
        + [str(p) for p in (deny_cfg.get("extra_phrases") or []) if str(p).strip()]
    )
    for phrase in phrases:
        if _matches_phrase(norm, phrase):
            return False, f"Control label {label!r} matched destructive deny phrase {phrase!r}"

    return True, "allowed"


def evaluate_request(method: str, url: str, config: Dict[str, Any]) -> Tuple[bool, str]:
    """Allow safe read-only HTTP methods on allowed hosts; block non-GET unless explicitly allowlisted."""
    ok_origin, origin_reason = check_origin(url, config)
    if not ok_origin:
        return False, origin_reason

    m = str(method or "").strip().upper()
    if m in SAFE_HTTP_METHODS:
        return True, "allowed_safe_method"

    env_cfg = config.get("environment") if isinstance(config.get("environment"), dict) else {}
    base_url = str(env_cfg.get("base_url") or "").strip()
    resolved = urljoin(base_url, url) if base_url and url.startswith("/") else url
    path = urlparse(resolved).path

    deny_cfg = config.get("deny_list") if isinstance(config.get("deny_list"), dict) else {}
    allowed_mut = [str(p).strip() for p in (deny_cfg.get("allowed_mutation_paths") or []) if str(p).strip()]
    if m != "DELETE" and any(fnmatch.fnmatch(path, pat) for pat in allowed_mut):
        return True, f"allowed_mutation_path:{path}"

    return False, f"Blocked mutating HTTP request {m} {path!r} (only GET/HEAD/OPTIONS or explicit allowed_mutation_paths allowed)"


def evaluate_action(step: Any, config: Dict[str, Any]) -> Tuple[bool, str]:
    """Validate a single Explorer action step in code before execution."""
    ok_env, env_reason = validate_environment(config)
    if not ok_env:
        return False, env_reason

    if not isinstance(step, dict):
        return False, "Action step must be a JSON object"
    op = str(step.get("op") or "").strip()
    if op not in SAFE_OPS:
        return False, f"Disallowed op {op!r} (allowed: {sorted(SAFE_OPS)})"

    if op == "goto":
        url = str(step.get("url") or "").strip()
        if not url:
            return False, "goto step missing 'url'"
        return check_origin(url, config)

    if op == "click":
        return evaluate_label(
            step.get("name") or step.get("label_text"),
            config,
            test_id=str(step.get("test_id") or "").strip(),
        )

    if op == "key_nav":
        key = str(step.get("key") or "").strip()
        # Never allow raw Enter/Space blind submit on unknown focused controls.
        allowed_keys = {"Escape", "Tab", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "PageUp", "PageDown", "Home", "End"}
        if key not in allowed_keys:
            return False, f"Disallowed key_nav key {key!r} (only non-submitting navigation keys allowed)"

    return True, "allowed"


def validate_plan(plan: Any, config: Dict[str, Any]) -> Tuple[bool, Dict[str, Any]]:
    if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list):
        return False, {"allowed": False, "errors": ["Plan must be an object containing a 'steps' array"]}

    errors: List[str] = []
    # Always validate environment mode + base_url origin upfront so click-only plans cannot bypass origin/prod guard!
    ok_env, env_reason = validate_environment(config)
    if not ok_env:
        errors.append(f"environment: {env_reason}")

    max_steps = int(((config.get("budgets") or {}).get("max_steps_per_plan")) or 25)
    steps = plan["steps"]
    if len(steps) > max_steps:
        errors.append(f"Plan has {len(steps)} steps, exceeding budgets.max_steps_per_plan={max_steps}")

    refused_steps: List[Dict[str, Any]] = []
    for idx, step in enumerate(steps):
        ok, reason = evaluate_action(step, config)
        if not ok:
            refused_steps.append({"index": idx, "step": step, "reason": reason})
            errors.append(f"step[{idx}]: {reason}")

    return len(errors) == 0, {
        "allowed": len(errors) == 0,
        "step_count": len(steps),
        "refused_steps": refused_steps,
        "errors": errors,
    }


def export_js_policy(config: Dict[str, Any]) -> Dict[str, Any]:
    """Export JS-safe policy config (no `(?i)` inline groups; NFC-normalized) for Node/Playwright runners."""
    deny_cfg = config.get("deny_list") if isinstance(config.get("deny_list"), dict) else {}
    env_cfg = config.get("environment") if isinstance(config.get("environment"), dict) else {}
    raw_phrases = (
        list(DEFAULT_DENY_PHRASES_EN)
        + list(DEFAULT_DENY_PHRASES_VI)
        + list(deny_cfg.get("extra_phrases") or [])
    )
    return {
        "unicode_normalization": "NFC",
        "reject_backslashes": True,
        "reject_userinfo": True,
        "allowed_modes": sorted(ALLOWED_ENV_MODES),
        "mode": env_cfg.get("mode"),
        "base_url": env_cfg.get("base_url"),
        "allowed_hosts": env_cfg.get("allowed_hosts") or [],
        "safe_ops": sorted(SAFE_OPS),
        "deny_phrases": [unicodedata.normalize("NFC", str(p)) for p in raw_phrases if str(p).strip()],
        "deny_url_patterns": list(DEFAULT_DENY_URL_PATTERNS) + list(deny_cfg.get("url_patterns") or []),
        "allowed_test_ids": list(deny_cfg.get("allowed_test_ids") or []),
        "allowed_mutation_paths": list(deny_cfg.get("allowed_mutation_paths") or []),
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fail-closed multilingual safety policy CLI for product-discovery-loop")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_act = sub.add_parser("check-action", help="Validate a single JSON action step")
    p_act.add_argument("--config", required=True, type=Path)
    p_act.add_argument("--step-json", required=True)

    p_req = sub.add_parser("check-request", help="Validate an HTTP request (method + URL)")
    p_req.add_argument("--config", required=True, type=Path)
    p_req.add_argument("--method", required=True)
    p_req.add_argument("--url", required=True)

    p_plan = sub.add_parser("validate-plan", help="Validate an entire Explorer JSON action plan")
    p_plan.add_argument("--config", required=True, type=Path)
    p_plan.add_argument("--plan", required=True, type=Path)

    p_js = sub.add_parser("export-js-policy", help="Export JS-safe policy JSON for Playwright/Node runners")
    p_js.add_argument("--config", required=True, type=Path)

    args = parser.parse_args(argv)
    cfg = load_surface_config(args.config)

    if args.cmd == "check-action":
        ok, reason = evaluate_action(json.loads(args.step_json), cfg)
        print(json.dumps({"allowed": ok, "reason": reason}, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    if args.cmd == "check-request":
        ok, reason = evaluate_request(args.method, args.url, cfg)
        print(json.dumps({"allowed": ok, "reason": reason}, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    if args.cmd == "validate-plan":
        plan_obj = json.loads(args.plan.read_text(encoding="utf-8"))
        ok, detail = validate_plan(plan_obj, cfg)
        print(json.dumps(detail, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    if args.cmd == "export-js-policy":
        print(json.dumps(export_js_policy(cfg), ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

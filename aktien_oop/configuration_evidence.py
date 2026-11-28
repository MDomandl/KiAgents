"""Observations of the existing loaders, never a second configuration resolver.

The tables describe provenance only. Values always come from the real loader
and, later, the actual CalcParams/active switches. No trading rule is changed.
All current results remain diagnostic until the other M1 packages are accepted.
"""

from __future__ import annotations

import copy
import hashlib
import logging
import math
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, time
from pathlib import Path


def plain(value):
    if isinstance(value, float) and not math.isfinite(value):
        return f"nonfinite: {value}"
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if is_dataclass(value):
        return plain(asdict(value))
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def source_record(path, content, values):
    return {
        "path": str(Path(path).resolve()),
        "sha256": hashlib.sha256(content).hexdigest(),
        "values": plain(values),
    }


def _leaves(values, prefix=""):
    out = {}
    for key, value in values.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(_leaves(value, name))
        else:
            out[name] = plain(value)
    return out


def _rules(kind):
    # Ordered source names, NOT value resolution. A loader mismatch is reported.
    common = "top_k buffer_k use_equal_weight friction_eps friction_eps_pct weight_round_step max_turnover_cap gap_filter use_sector_limits max_per_sector max_active_names include_cash cash_yield_annual require_above_sma regime_sma_days regime_below_action score_days vol_days".split()
    names = (
        common
        + "tickers_file sector_meta_file universe_name period adjusted as_of max_lookback_days force_rebalance rebalance_frequency min_price min_volume use_under_sma sma_days cost_bps slippage_bps min_history_days min_position_weight start end frequency rebalance_every_n benchmark benchmark_ticker benchmark2 dual_benchmark legacy_exposure_diagnostics regime_exposure_low vol_target_ann vol_lookback_days sector_limits days_win gap_th adv_min_dollars".split()
    )
    rules = {name: [f"cli.{name}", name] for name in names}
    if kind == "BT":
        for name in ("frequency", "rebalance_every_n"):
            rules[name].insert(1, f"rebalance.{name}")
        for name in "use_sector_limits max_per_sector gap_filter friction_eps weight_round_step max_active_names min_position_weight include_cash".split():
            rules[name] = [f"cli.{name}", f"limits.{name}", name]
        for name in ("score_days", "vol_days"):
            rules[name] = [f"cli.{name}", f"windows.{name}", name]
        for name in ("require_above_sma", "regime_sma_days"):
            rules[name] = [f"regime.{name}"]
        rules["regime_below_action"] = [
            "regime.regime_below_action",
            "regime.regime-below-action",
        ]
        for name in ("benchmark", "benchmark_ticker"):
            rules[name] = [
                "cli.benchmark",
                "cli.benchmark_ticker",
                "benchmark",
                "benchmark_ticker",
                "benchmark-ticker",
            ]
        rules["benchmark2"] += ["benchmark_2", "benchmark-2"]
        rules["dual_benchmark"] += ["dual-benchmark"]
        rules["max_active_names"] += ["names_limit"]
        rules["tickers_file"] = ["cli.tickers", "universe.tickers_file", "tickers_file"]
        rules["sector_meta"] = [
            "cli.sector_meta",
            "universe.meta_file",
            "meta_file",
            "sector_meta",
        ]
    else:
        for name in common + ["period", "max_lookback_days", "force_rebalance"]:
            rules[name] = [f"cli.{name}", f"core.{name}", name]
        for name in "use_sector_limits max_per_sector gap_filter friction_eps weight_round_step max_active_names max_lookback_days".split():
            rules[name] += [f"limits.{name}"]
        for name in ("top_k", "buffer_k"):
            rules[name] += [f"topk.{name}"]
        for name in ("score_days", "vol_days"):
            rules[name] = [f"core.{name}", name, f"windows.{name}"]
        for name in "require_above_sma regime_sma_days regime_below_action include_cash cash_yield_annual".split():
            rules[name] = [f"regime.{name}", name]
        rules["require_above_sma"].insert(1, "regime.regime_use_filter")
        rules["as_of"] = ["cli.as_of", "core.as_of", "as_of"]
        rules["execution_as_of"] = ["cli.execution_as_of", "core.execution_as_of", "execution_as_of"]
        rules["rebalance_frequency"] = [
            "cli.rebalance_frequency",
            "rebalance.frequency",
            "core.rebalance_frequency",
            "rebalance_frequency",
            "frequency",
            "rebalance",
        ]
        rules["tickers_file"] = [
            "cli.tickers_file",
            "universe.tickers_file",
            "core.tickers_file",
            "tickers_file",
        ]
        rules["sector_meta_file"] = [
            "cli.sector_meta_file",
            "universe.meta_file",
            "core.meta_file",
            "meta_file",
            "core.sector_meta_file",
            "sector_meta_file",
            "core.sector_meta",
            "sector_meta",
        ]
        rules["max_turnover_cap"] = ["max_turnover_cap"]
        for name in ("legacy_exposure_diagnostics", "regime_exposure_low", "vol_target_ann", "vol_lookback_days"):
            rules[name] = []  # BT diagnostic only; RUN never applies a legacy overlay.
        # Config.from_cli does not assign these declared keys to Config at all.
        for name in "adjusted days_win gap_th adv_min_dollars min_price min_volume use_under_sma sma_days sector_limits friction_eps_pct".split():
            rules[name] = []
    if kind == "BT":
        rules["adjusted"] = []  # runtime normalisation defaults to True
    rules["universe_name"] = ["universe.name", "universe_name"]
    if kind == "RUN":
        rules["universe_name"].insert(1, "core.universe_name")
    return rules


_OUTPUT_KEYS = set(
    "extends save_dir verbose lib_debug show_plots decision_prefix prefix decisions_dir dump_scores dump_selection dump_weights dump_friction_debug dump_decision_bundles dump_tag dump-decisions dump-selection dump-weights decisions-dir".split()
)


def attach_evidence(cfg, kind, raw, cli, sources):
    """Attach an immutable-in-use loader snapshot; no calculation consumes it."""
    flat = _leaves(raw)
    args = vars(cli)
    rules = _rules(kind)
    loaded = plain(vars(cfg))
    loaded.pop("configuration_evidence", None)
    if kind == "RUN":
        loaded["universe_name"] = cfg.universe.name
    report = {
        "schema": "aktien-oop-effective-config-v1",
        "kind": kind,
        "status": "diagnostic_not_m1_accepted",
        "binding_eligible": False,
        "pending_packages": ["M1.40", "M1.50", "M1.60", "M1.70", "M1.80", "M1.90"],
        "sources": copy.deepcopy(sources),
        "generated": plain(raw),
        "cli": plain(args),
        "declared_profile": plain(raw.get("m1_profile")),
        "parameters": {},
        "findings": [],
        "runtime": None,
        "core_parameter_usage": {
            "source": "core_calc.calculate_portfolio/compute_scores/apply_filters/size_weights",
            "use_equal_weight": "not passed; initial sizing is equal weights",
            "vol_days": "passed but not read by the current core scoring path",
            "use_under_sma/sma_days": "passed but not read; scoring uses its score_days-derived SMA penalty",
            "min_volume": "conditional on Volume input; close-only matrices have no Volume filter",
            "friction_eps": "absolute per-name delta before weight normalization",
            "friction_eps_pct": "passed but not applied",
            "weight_round_step": "passed but not applied to model weights",
            "max_turnover_cap": "not a core trade limiter; outside the core for legacy turnover",
        },
    }
    known = set(_OUTPUT_KEYS)
    for name, paths in rules.items():
        known.update(p for p in paths if not p.startswith("cli."))
        # Any section copy of a recognized parameter is relevant, even if ignored.
        candidates = {
            p: v
            for p, v in flat.items()
            if p.split(".")[-1] == name and not p.startswith("m1_profile.")
        }
        candidates.update({p: flat[p] for p in paths if p in flat})
        known.update(candidates)
        cli_candidates = {
            p: args[p[4:]]
            for p in paths
            if p.startswith("cli.") and args.get(p[4:]) is not None
        }
        candidates.update(plain(cli_candidates))
        selected = None
        for path in paths:
            if path not in candidates or candidates[path] is None:
                continue
            # Current special truthiness fallbacks; they are NOT repaired here.
            if (
                name in {"period", "as_of", "regime_below_action"}
                and not candidates[path]
            ):
                continue
            if (
                kind == "RUN"
                and path == "cli.max_lookback_days"
                and not candidates[path]
            ):
                continue
            if (
                kind == "BT"
                and path in {"cli.use_equal_weight", "cli.dual_benchmark"}
                and candidates[path] is False
            ):
                continue
            selected = path
            break
        value = loaded.get(name)
        owner = None
        if selected and not selected.startswith("cli."):
            owner = next(
                (
                    s["path"]
                    for s in reversed(sources)
                    if selected in _leaves(s["values"])
                ),
                None,
            )
        entry = {
            "generated_candidates": {
                p: v for p, v in candidates.items() if not p.startswith("cli.")
            },
            "cli_candidates": plain(cli_candidates),
            "precedence": paths + ["loader_default"],
            "source": (selected or "loader_default_or_fixed_runtime_default")
            if name in loaded
            else "not_loaded",
            "source_file": owner,
            "loaded": value,
            "present_in_loader": name in loaded,
            "runtime": None,
            "classification": "documented_override"
            if selected and selected.startswith("cli.")
            else "resolved_or_default",
        }
        report["parameters"][name] = entry
        if candidates and name not in loaded:
            report["findings"].append(
                {
                    "parameter": name,
                    "type": "ignored_configuration",
                    "candidates": plain(candidates),
                }
            )
            entry["source"] = "not_loaded"
        elif selected and not _equivalent(candidates[selected], value, name):
            report["findings"].append(
                {
                    "parameter": name,
                    "type": "loader_conversion_or_fallback",
                    "declared": candidates[selected],
                    "loaded": value,
                }
            )
        for path, declared in candidates.items():
            if path == selected or _equivalent(declared, value, name):
                continue
            category = (
                "documented_override"
                if selected and selected.startswith("cli.")
                else "shadowed_or_ignored_value"
            )
            report["findings"].append(
                {
                    "parameter": name,
                    "type": category,
                    "source": path,
                    "declared": declared,
                    "loaded": value,
                }
            )
        if selected is None and candidates:
            entry["classification"] = "ignored_legacy_declaration"
            report["findings"].append(
                {
                    "parameter": name,
                    "type": "ignored_declaration",
                    "candidates": plain(candidates),
                    "loaded": value,
                }
            )
    for path in flat:
        if path.startswith("m1_profile."):
            continue
        if path not in known and path.split(".")[-1] not in _OUTPUT_KEYS:
            report["findings"].append(
                {"parameter": path, "type": "unknown_key", "value": flat[path]}
            )
    covered_cli = {
        p[4:] for paths in rules.values() for p in paths if p.startswith("cli.")
    }
    for key, value in args.items():
        if (
            key in covered_cli
            or key in _OUTPUT_KEYS
            or key in {"config", "configs", "dump_decisions"}
        ):
            continue
        if value is not None and value is not False:
            report["findings"].append(
                {
                    "parameter": f"cli.{key}",
                    "type": "unused_cli_argument",
                    "value": plain(value),
                }
            )
    if "extends" in raw:
        report["findings"].append(
            {
                "parameter": "extends",
                "type": "unsupported_inheritance",
                "value": raw["extends"],
            }
        )
    profile = report["declared_profile"] or {}
    for key, declared in profile.items():
        name = "universe_name" if key == "universe" else key
        if name not in report["parameters"]:
            continue
        entry = report["parameters"][name]
        entry["declared_profile"] = declared
        if entry["present_in_loader"] and not _equivalent(
            declared, entry["loaded"], name
        ):
            report["findings"].append(
                {
                    "parameter": name,
                    "type": "profile_loader_difference",
                    "declared": declared,
                    "loaded": entry["loaded"],
                }
            )
    object.__setattr__(cfg, "configuration_evidence", report)
    if report["findings"]:
        logging.warning(
            "[M1 config] %s: %d configuration findings; diagnostic_not_m1_accepted",
            kind,
            len(report["findings"]),
        )
    return cfg


def _equivalent(a, b, name):
    if a is None or b is None:
        return a is b
    if name.endswith("_file") or name == "sector_meta":
        return (
            a is not None and b is not None and Path(a).resolve() == Path(b).resolve()
        )
    if name == "regime_below_action":
        return str(a).strip().upper() == b
    return a == b


def observe_runtime(cfg, kind, params=None, **switches):
    """Record actual call arguments, not reconstructed or predicted CalcParams."""
    report = copy.deepcopy(getattr(cfg, "configuration_evidence", None))
    if report is None:
        report = {
            "schema": "aktien-oop-effective-config-v1",
            "kind": kind,
            "status": "diagnostic_not_m1_accepted",
            "binding_eligible": False,
            "parameters": {},
            "findings": [{"type": "programmatic_config_without_loader_provenance"}],
            "runtime": None,
        }
    runtime = plain(params) if params is not None else {}
    if report.get("runtime"):
        runtime = {**report["runtime"], **runtime}
    runtime.update(plain(switches))
    if kind == "RUN" and "rebalance" in runtime:
        runtime["rebalance_frequency"] = runtime["rebalance"]
    if "gate_sma_days" in switches:
        runtime["regime_sma_days"] = switches["gate_sma_days"]
    report["runtime"] = runtime
    for name, entry in report["parameters"].items():
        if name not in runtime:
            continue
        entry["runtime"] = runtime[name]
        entry["runtime_source"] = "actual CalcParams/active call-site argument"
        if entry["present_in_loader"] and not _equivalent(
            entry["loaded"], runtime[name], name
        ):
            finding = {
                "parameter": name,
                "type": "runtime_overrides_loader",
                "loaded": entry["loaded"],
                "runtime": runtime[name],
            }
            if finding not in report["findings"]:
                report["findings"].append(finding)
    object.__setattr__(cfg, "configuration_evidence", report)
    return report


def evidence_snapshot(cfg):
    return copy.deepcopy(getattr(cfg, "configuration_evidence", None))


def require_binding_evidence(report):
    """Fail closed at the explicit M1 acceptance boundary; never alter legacy runs."""
    if (
        not report
        or report.get("binding_eligible") is not True
        or report.get("status") != "accepted_m1"
        or report.get("findings")
        or report.get("pending_packages")
        or not report.get("runtime")
    ):
        raise ValueError(
            "Configuration/result is diagnostic, not accepted for binding M1 results"
        )

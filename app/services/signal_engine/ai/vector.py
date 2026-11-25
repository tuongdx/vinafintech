"""Vector hoá feature cho 2 model AI của Signal Engine (dùng CHUNG khi train và suy luận).

Vì sao phải dùng chung: model chỉ đúng khi vector đầu vào ở lúc suy luận có CÙNG thứ tự
và CÙNG cách chuẩn hoá như lúc huấn luyện. Mọi thay đổi thứ tự/ý nghĩa feature phải
tăng ``SPEC_VERSION`` — checkpoint cũ sẽ bị từ chối nạp (``MODEL_UNAVAILABLE``) thay vì
âm thầm dự đoán sai.

Nguồn dữ liệu: ``features.build_features`` (trend/momentum/rsi/volume/money_flow/
relative_strength/price_structure/wavelet) — mỗi nhóm chỉ dùng dữ liệu ≤ thời điểm tính
nên vector KHÔNG look-ahead.
"""
from __future__ import annotations

import math
from typing import Any

SPEC_VERSION = "1.0.0"

# Model 1 — Wavelet Transformer: biểu diễn đa tầng tần số (MODWT) + feature dùng chung.
WAVELET_FEATURES: tuple[str, ...] = (
    "wt_energy_l1", "wt_energy_l2", "wt_energy_l3", "wt_energy_l4",
    "wt_high_freq_share", "wt_low_freq_share",
    "wt_smooth_slope", "wt_smooth_slope_short",
    "mom_short", "mom_medium", "mom_long",
    "rsi_dev", "cmf", "volume_delta", "rs_score", "trend_strength",
)

# Model 2 — CMDMamba: 2 nhánh state (nhanh/chậm) + tương tác feature (DConvFFN surrogate).
MAMBA_FEATURES: tuple[str, ...] = (
    "fast_mom_short", "fast_rsi_dev", "fast_cmf_short", "fast_volume_delta",
    "slow_mom_medium", "slow_mom_long", "slow_rs_short", "slow_rs_medium",
    "slow_ma_score", "slow_trend_strength",
    "x_mom_volume", "x_cmf_mom", "x_rsi_mom", "x_rs_mom", "x_volume_cmf",
    "range_position",
)


def _num(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _clip(value: float, lower: float = -6.0, upper: float = 6.0) -> float:
    return lower if value < lower else upper if value > upper else value


def _groups(features: dict[str, Any] | None) -> tuple[dict, dict, dict, dict, dict, dict, dict]:
    features = features or {}
    trend = features.get("trend") or {}
    momentum = features.get("momentum") or {}
    rsi = features.get("rsi") or {}
    volume = features.get("volume") or {}
    money_flow = features.get("money_flow") or {}
    rel = features.get("relative_strength") or {}
    structure = features.get("price_structure") or {}
    wavelet = features.get("wavelet") or {}
    return trend, momentum, rsi, volume, money_flow, rel, {"structure": structure, "wavelet": wavelet}


def missing_core_inputs(features: dict[str, Any] | None) -> list[str]:
    """Các nhóm feature tối thiểu mà model cần — thiếu ⇒ không được dự đoán."""
    trend, momentum, rsi, volume, money_flow, rel, rest = _groups(features)
    missing: list[str] = []
    if trend.get("strength") is None or trend.get("direction") in (None, "UNKNOWN"):
        missing.append("trend")
    if momentum.get("composite") is None:
        missing.append("momentum")
    if rsi.get("value") is None:
        missing.append("rsi")
    if volume.get("volume_ratio") is None:
        missing.append("volume")
    if money_flow.get("cmf") is None:
        missing.append("money_flow")
    if not rel.get("available"):
        missing.append("relative_strength")
    if not (rest["wavelet"] or {}).get("available"):
        missing.append("wavelet")
    return missing


def _wavelet_parts(features: dict[str, Any] | None) -> dict[str, float]:
    trend, momentum, rsi, volume, money_flow, rel, rest = _groups(features)
    wavelet = rest["wavelet"] or {}
    shares = [_num(v) for v in (wavelet.get("energy_share") or [])][:4]
    shares += [0.0] * (4 - len(shares))
    return {
        "wt_energy_l1": shares[0],
        "wt_energy_l2": shares[1],
        "wt_energy_l3": shares[2],
        "wt_energy_l4": shares[3],
        "wt_high_freq_share": _num(wavelet.get("high_frequency_energy_share")),
        "wt_low_freq_share": _num(wavelet.get("low_frequency_energy_share")),
        "wt_smooth_slope": _num(wavelet.get("smooth_slope_pct")) / 5.0,
        "wt_smooth_slope_short": _num(wavelet.get("smooth_slope_short_pct")) / 3.0,
        "mom_short": _num(momentum.get("short_term")) / 10.0,
        "mom_medium": _num(momentum.get("medium_term")) / 10.0,
        "mom_long": _num(momentum.get("long_term")) / 10.0,
        "rsi_dev": (_num(rsi.get("value"), 50.0) - 50.0) / 50.0,
        "cmf": _num(money_flow.get("cmf")),
        "volume_delta": _num(volume.get("volume_ratio"), 1.0) - 1.0,
        "rs_score": _num(rel.get("score")) / 10.0,
        "trend_strength": _num(trend.get("strength")) / 100.0,
    }


def wavelet_vector(features: dict[str, Any] | None) -> list[float]:
    """Vector 16 chiều cho model Wavelet Transformer (thứ tự = ``WAVELET_FEATURES``)."""
    parts = _wavelet_parts(features)
    return [_clip(parts[name]) for name in WAVELET_FEATURES]


def _mamba_parts(features: dict[str, Any] | None) -> dict[str, float]:
    trend, momentum, rsi, volume, money_flow, rel, rest = _groups(features)
    structure = rest["structure"] or {}
    ma = trend.get("ma") or {}
    periods = rel.get("periods") or {}
    short_period = periods.get("short") or {}
    medium_period = periods.get("medium") or {}

    mom_short = _num(momentum.get("short_term")) / 10.0
    rsi_dev = (_num(rsi.get("value"), 50.0) - 50.0) / 50.0
    cmf_short = _num(money_flow.get("cmf_short"), _num(money_flow.get("cmf")))
    volume_delta = _num(volume.get("volume_ratio"), 1.0) - 1.0
    rs_short = _num(short_period.get("rs")) / 5.0
    rs_medium = _num(medium_period.get("rs")) / 5.0
    ma_score = _num(ma.get("score"), 50.0) / 100.0
    trend_strength = _num(trend.get("strength")) / 100.0
    position = (_num(structure.get("position_in_range_pct"), 50.0) - 50.0) / 50.0

    return {
        "fast_mom_short": mom_short,
        "fast_rsi_dev": rsi_dev,
        "fast_cmf_short": cmf_short,
        "fast_volume_delta": volume_delta,
        "slow_mom_medium": _num(momentum.get("medium_term")) / 10.0,
        "slow_mom_long": _num(momentum.get("long_term")) / 10.0,
        "slow_rs_short": rs_short,
        "slow_rs_medium": rs_medium,
        "slow_ma_score": ma_score,
        "slow_trend_strength": trend_strength,
        # DConvFFN surrogate: tương tác giữa các feature để bắt "đồng thuận/xung đột".
        "x_mom_volume": mom_short * volume_delta,
        "x_cmf_mom": cmf_short * mom_short,
        "x_rsi_mom": rsi_dev * mom_short,
        "x_rs_mom": rs_short * mom_short,
        "x_volume_cmf": volume_delta * cmf_short,
        "range_position": position,
    }


def mamba_vector(features: dict[str, Any] | None) -> list[float]:
    """Vector 16 chiều cho model CMDMamba (thứ tự = ``MAMBA_FEATURES``)."""
    parts = _mamba_parts(features)
    return [_clip(parts[name]) for name in MAMBA_FEATURES]

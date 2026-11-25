"""Huấn luyện OFFLINE 2 model AI của Signal Engine (Wavelet Transformer + CMDMamba).

    py scripts/train_signal_models.py                          # VN30 mặc định, ~2 năm dữ liệu
    py scripts/train_signal_models.py --symbols FPT,ACB,HPG    # chọn mã cụ thể
    py scripts/train_signal_models.py --horizon 10 --step 3    # nhãn 10 phiên, bước lấy mẫu 3
    py scripts/train_signal_models.py --years 3 --hidden 16

Dữ liệu: OHLCV ngày từ KBS (lịch sử sâu) + VNINDEX làm benchmark cho relative strength.
Mẫu: mỗi phiên trong vùng benchmark có đủ 70 phiên lịch sử ⇒ feature tại phiên đó
(``features.build_features`` — không look-ahead) + nhãn "lợi suất ``horizon`` phiên tới > 0".
Checkpoint JSON ghi vào ``models/signal_engine/`` (đổi bằng ENV ``SIGNAL_MODEL_DIR``);
app đọc checkpoint này để tính Điểm AI trong block "VinaF AI Analysis".

YÊU CẦU: numpy + scikit-learn (numpy chỉ dùng để train, runtime app không cần):
    pip install -r requirements-train.txt
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

from app.services import vnstock_service as vs  # noqa: E402
from app.services.signal_engine import config as cfg_module  # noqa: E402
from app.services.signal_engine import features as feat  # noqa: E402
from app.services.signal_engine.ai import vector  # noqa: E402
from app.services.signal_engine.ai.cmdmamba import CMDMambaModel  # noqa: E402
from app.services.signal_engine.ai.wavelet_transformer import WaveletTransformerModel  # noqa: E402

# Rổ mặc định: VN30 — thanh khoản tốt, đủ lịch sử để feature ổn định.
VN30_DEFAULT = (
    "ACB", "BCM", "BID", "BVH", "CTG", "FPT", "GAS", "GVR", "HDB", "HPG",
    "LPB", "MBB", "MSN", "MWG", "PLX", "POW", "SAB", "SHB", "SSB", "SSI",
    "STB", "TCB", "TPB", "VCB", "VHM", "VIB", "VIC", "VJC", "VNM", "VPB",
)
MIN_FEATURE_BARS = 200      # engine.min_bars — dưới mức này feature không đáng tin
MIN_BENCH_BARS = 70         # RS dùng 63 phiên benchmark ⇒ cần tối thiểu ~70 phiên


def _log(message: str) -> None:
    print(message, flush=True)


def _date_of(bar: dict[str, Any]) -> str:
    """Chuẩn hoá 'time' của nến về YYYY-MM-DD (KBS trả unix string, Simplize trả ISO)."""
    raw = str(bar.get("time") or "")
    if raw.isdigit():
        return datetime.fromtimestamp(int(raw), tz=timezone.utc).strftime("%Y-%m-%d")
    return raw[:10]


def fetch_benchmark(symbol: str) -> list[dict[str, Any]]:
    """Nến benchmark (mặc định VNINDEX) ~1 năm — nguồn Simplize trả nến NGÀY ở period 1y."""
    bars = feat.normalize_bars(vs.get_history(symbol, "1d", "1y"))
    _log(f"  benchmark {symbol}: {len(bars)} phiên ({_date_of(bars[0]) if bars else '-'} → {_date_of(bars[-1]) if bars else '-'})")
    return bars


def fetch_stock_bars(symbol: str, years: float) -> list[dict[str, Any]]:
    now = int(time.time())
    rows = vs._kbs_chart(symbol, "1D", now - int(years * 365 * 86400), now)
    return feat.normalize_bars(rows)


def build_samples(symbols: list[str], benchmark_bars: list[dict], cfg: dict,
                  horizon: int, step: int, years: float) -> tuple[list[dict], dict[str, Any]]:
    """Trả (samples, thống kê). Mỗi sample: {symbol, time, x features, y}. """
    bench_dates = [_date_of(bar) for bar in benchmark_bars]
    samples: list[dict[str, Any]] = []
    stats: dict[str, Any] = {"symbols_used": [], "symbols_skipped": [], "skipped_no_core": 0,
                             "skipped_no_benchmark": 0, "errors": []}

    for symbol in symbols:
        try:
            bars = fetch_stock_bars(symbol, years)
        except Exception as exc:  # noqa: BLE001 — 1 mã lỗi không được làm hỏng cả lần train
            stats["errors"].append(f"{symbol}: {exc}")
            continue
        if len(bars) < MIN_FEATURE_BARS + horizon + 10:
            stats["symbols_skipped"].append(symbol)
            _log(f"  - {symbol}: bỏ qua (chỉ có {len(bars)} phiên)")
            continue

        cursor = 0
        kept = 0
        for index in range(MIN_FEATURE_BARS, len(bars) - horizon, step):
            sample_date = _date_of(bars[index])
            while cursor < len(bench_dates) and bench_dates[cursor] <= sample_date:
                cursor += 1
            if cursor < MIN_BENCH_BARS:
                stats["skipped_no_benchmark"] += 1
                continue
            feature_set = feat.build_features(bars[: index + 1], benchmark_bars[:cursor], cfg, symbol)
            if vector.missing_core_inputs(feature_set):
                stats["skipped_no_core"] += 1
                continue
            base_close = bars[index]["close"]
            future_close = bars[index + horizon]["close"]
            if base_close <= 0 or future_close <= 0:
                continue
            forward_return = future_close / base_close - 1.0
            samples.append({
                "symbol": symbol,
                "time": sample_date,
                "features": feature_set,
                "forward_return": round(forward_return, 6),
                "y": 1 if forward_return > 0 else 0,
            })
            kept += 1
        stats["symbols_used"].append(symbol)
        _log(f"  - {symbol}: {kept} mẫu")

    return samples, stats


def train_models(samples: list[dict], cfg: dict, args: argparse.Namespace) -> dict[str, Any]:
    wavelet_samples = [{"x": vector.wavelet_vector(s["features"]), "y": s["y"], "time": s["time"]} for s in samples]
    mamba_samples = [{"x": vector.mamba_vector(s["features"]), "y": s["y"], "time": s["time"]} for s in samples]
    label_rule = f"lợi suất {args.horizon} phiên tới > 0 ⇒ 1 (0 nếu ≤ 0)"
    symbols_used = sorted({s["symbol"] for s in samples})

    results: dict[str, Any] = {}
    for model in (WaveletTransformerModel(cfg), CMDMambaModel(cfg)):
        payload = wavelet_samples if model.name == "wavelet_transformer" else mamba_samples
        _log(f"\n== Train {model.name}: {len(payload)} mẫu · {len(payload[0]['x'])} feature ==")
        metrics = model.train(
            payload,
            hidden=args.hidden,
            test_fraction=args.test_fraction,
            seed=args.seed,
            max_iter=args.max_iter,
            label_rule=label_rule,
            train_symbols=symbols_used,
        )
        results[model.name] = {"metrics": metrics, "artifact": str(model.artifact_path()),
                               "status": model.status()}
        val = (metrics.get("validation") or {}).get(metrics.get("head") or "", {}) or {}
        _log(f"   head={metrics['head']} · val_auc={val.get('val_auc')} · "
             f"test accuracy={metrics['accuracy']} (đa số {metrics['majority_rate_test']}) · "
             f"test auc={metrics['auc']} · {metrics['test_samples']} mẫu test")
        _log(f"   checkpoint → {model.artifact_path()}  [{model.status()}]")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Huấn luyện model AI cho VinaFintech Signal Engine")
    parser.add_argument("--symbols", default="", help="Danh sách mã, cách nhau bởi dấu phẩy (mặc định VN30)")
    parser.add_argument("--years", type=float, default=2.0, help="Số năm dữ liệu mỗi mã (mặc định 2)")
    parser.add_argument("--horizon", type=int, default=10, help="Số phiên dự báo (mặc định 10)")
    parser.add_argument("--step", type=int, default=2, help="Bước lấy mẫu theo phiên (mặc định 2)")
    parser.add_argument("--hidden", type=int, default=16, help="Số neuron lớp ẩn (mặc định 16)")
    parser.add_argument("--test-fraction", type=float, default=0.2, help="Tỉ lệ mẫu mới nhất dùng để test")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-iter", type=int, default=800)
    parser.add_argument("--limit", type=int, default=0, help="Giới hạn số mã (0 = tất cả)")
    args = parser.parse_args()

    cfg = cfg_module.get_config()
    symbols = [s.strip().upper() for s in (args.symbols or "").split(",") if s.strip()] or list(VN30_DEFAULT)
    if args.limit > 0:
        symbols = symbols[: args.limit]
    benchmark_symbol = str((cfg.get("engine") or {}).get("benchmark") or "VNINDEX")

    _log(f"Huấn luyện AI · {len(symbols)} mã · horizon {args.horizon} phiên · bước {args.step} · {args.years} năm dữ liệu")
    benchmark_bars = fetch_benchmark(benchmark_symbol)
    if len(benchmark_bars) < MIN_BENCH_BARS + 20:
        _log(f"❌ Không đủ dữ liệu benchmark ({len(benchmark_bars)} phiên) — cần ≥ {MIN_BENCH_BARS + 20}.")
        return 1

    started = time.time()
    samples, stats = build_samples(symbols, benchmark_bars, cfg, args.horizon, args.step, args.years)
    _log(f"\nTổng mẫu: {len(samples)} · mã dùng được: {len(stats['symbols_used'])}/{len(symbols)} "
         f"· bỏ qua (thiếu benchmark: {stats['skipped_no_benchmark']}, thiếu feature: {stats['skipped_no_core']})")
    if stats["errors"]:
        _log("Lỗi tải dữ liệu: " + "; ".join(stats["errors"][:5]))
    if len(samples) < 200:
        _log("❌ Chưa đủ 200 mẫu để train. Tăng --years/--symbols hoặc giảm --step.")
        return 1
    positives = sum(1 for s in samples if s["y"] == 1)
    _log(f"Tỉ lệ nhãn tăng: {positives}/{len(samples)} ({positives / len(samples) * 100:.1f}%)")

    results = train_models(samples, cfg, args)

    _log(f"\nXong sau {time.time() - started:.0f}s.")
    for name, info in results.items():
        status = info["status"]
        flag = "✅" if status == "MODEL_READY" else "⚠️"
        _log(f"{flag} {name}: {status} · {info['artifact']}")
    _log("\nKiểm tra nhanh: py scripts/run_signal_engine.py --models")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

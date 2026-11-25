"""Adapter Model 2 — CMDMamba.

Kiến trúc THỰC TẾ đang chạy (không còn là spec rỗng):
- Nhánh NHANH (fast state): momentum ngắn hạn, RSI, CMF ngắn hạn, thay đổi khối lượng →
  phản ứng nhanh với biến động ngắn hạn.
- Nhánh CHẬM (slow state): momentum trung/dài hạn, relative strength 21/63 phiên, điểm MA,
  độ mạnh xu hướng → giữ xu hướng dài hạn.
- Tương tác feature (thay cho DConvFFN trong bản numpy): các tích chéo giữa feature để bắt
  trạng thái ĐỒNG THUẬN hay XUNG ĐỘT → MLP 1 lớp ẩn (tanh) → sigmoid.

Trọng số huấn luyện OFFLINE bằng ``scripts/train_signal_models.py``; checkpoint JSON tại
``models/signal_engine/cmdmamba.json``; suy luận bằng Python thuần (không cần torch/mamba
runtime). Model KHÔNG tạo prediction khi chưa có checkpoint hợp lệ.
"""
from __future__ import annotations

from typing import Any

from app.services.signal_engine.ai import vector
from app.services.signal_engine.ai.base import AIModel


class CMDMambaModel(AIModel):
    name = "cmdmamba"
    version = "1.0.0"
    artifact_name = "cmdmamba.json"
    feature_names = vector.MAMBA_FEATURES
    spec_version = vector.SPEC_VERSION
    horizon_days = 10

    def __init__(self, cfg: dict | None = None) -> None:
        super().__init__(cfg)
        ai_cfg = (cfg or {}).get("ai") or {}
        self.sequence_length = int(ai_cfg.get("sequence_length", 60))
        self.fast_state = 16
        self.slow_state = 128
        self.d_conv = 4
        self.ffn_mult = 2

    def build_vector(self, features: dict) -> list[float]:
        return vector.mamba_vector(features)

    def describe(self) -> dict[str, Any]:
        info = self.checkpoint_info()
        head = (info.get("metrics") or {}).get("head") or "mlp"
        return {
            "name": self.name,
            "version": self.version,
            "backend": f"Dual-timescale state features (fast + slow) + interactions + {head} head",
            "status": self.status(),
            "artifact": str(self.artifact_path()),
            "trained": bool(info),
            "note": "Train lại bằng `py scripts/train_signal_models.py`; runtime suy luận thuần Python.",
            "checkpoint": info,
            "config": {
                "sequence_length": self.sequence_length,
                "fast_state_dim": self.fast_state,
                "slow_state_dim": self.slow_state,
                "d_conv": self.d_conv,
                "ffn_mult": self.ffn_mult,
                "horizon_days": self.horizon_days,
                "fusion": "concat(fast, slow) + interactions -> linear",
            },
        }

    def feature_vector_spec(self) -> dict[str, Any]:
        return {
            "fast_state": ["momentum_short", "rsi_dev", "cmf_short", "volume_delta"],
            "slow_state": ["momentum_medium", "momentum_long", "rs_short(21)", "rs_medium(63)",
                           "ma_score", "trend_strength"],
            "interactions": ["mom×volume", "cmf×mom", "rsi×mom", "rs×mom", "volume×cmf", "range_position"],
            "feature_names": list(self.feature_names),
            "scaling": "z-score theo mean/std của tập train (lưu trong checkpoint)",
            "spec_version": self.spec_version,
        }

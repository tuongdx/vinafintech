"""Adapter Model 1 — Wavelet Transformer.

Kiến trúc THỰC TẾ đang chạy (không còn là spec rỗng):
- Chuỗi giá → MODWT (Haar, à trous) tách ``levels`` tầng tần số (``wavelet.py`` — code thật,
  giữ nguyên độ dài, không lệch timing).
- Mỗi tầng được đặc trưng hoá bằng tỉ trọng năng lượng + độ dốc tầng smooth (biểu diễn
  per-level, tương đương một nhánh encoder riêng cho từng tầng).
- Đầu ra của các nhánh + feature kỹ thuật dùng chung → MLP 1 lớp ẩn (tanh) → sigmoid.
  Trọng số được huấn luyện OFFLINE bằng ``scripts/train_signal_models.py`` (numpy +
  scikit-learn), lưu checkpoint JSON tại ``models/signal_engine/`` và suy luận bằng
  Python thuần nên KHÔNG cần torch ở runtime.

Nhãn huấn luyện: lợi suất 10 phiên tới > 0 ⇒ 1 (xem ``horizon_days`` / ``label_rule``
trong checkpoint). Model KHÔNG tạo prediction khi chưa có checkpoint hợp lệ.
"""
from __future__ import annotations

from typing import Any

from app.services.signal_engine.ai import vector
from app.services.signal_engine.ai.base import AIModel


class WaveletTransformerModel(AIModel):
    name = "wavelet_transformer"
    version = "1.0.0"
    artifact_name = "wavelet_transformer.json"
    feature_names = vector.WAVELET_FEATURES
    spec_version = vector.SPEC_VERSION
    horizon_days = 10
    artifact_ext = ".json"

    def __init__(self, cfg: dict | None = None) -> None:
        super().__init__(cfg)
        ai_cfg = (cfg or {}).get("ai") or {}
        feat_cfg = (cfg or {}).get("features") or {}
        self.levels = int(feat_cfg.get("wavelet_levels", 4))
        self.sequence_length = int(ai_cfg.get("sequence_length", 60))
        self.d_model = 64
        self.n_head = 4
        self.num_layers = 2

    def build_vector(self, features: dict) -> list[float]:
        return vector.wavelet_vector(features)

    def describe(self) -> dict[str, Any]:
        info = self.checkpoint_info()
        head = (info.get("metrics") or {}).get("head") or "mlp"
        return {
            "name": self.name,
            "version": self.version,
            "backend": f"MODWT (Haar, à trous) per-level features + {head} head (numpy-trained)",
            "status": self.status(),
            "artifact": str(self.artifact_path()),
            "trained": bool(info),
            "note": "Train lại bằng `py scripts/train_signal_models.py`; runtime suy luận thuần Python.",
            "checkpoint": info,
            "config": {
                "levels": self.levels,
                "sequence_length": self.sequence_length,
                "d_model": self.d_model,
                "n_head": self.n_head,
                "num_layers": self.num_layers,
                "share_weights_across_levels": False,
                "horizon_days": self.horizon_days,
            },
        }

    def feature_vector_spec(self) -> dict[str, Any]:
        """Mô tả input của model (thứ tự cố định trong ``ai/vector.WAVELET_FEATURES``)."""
        return {
            "per_level": ["energy_share[j] (4 tầng MODWT)", "smooth_slope_pct", "smooth_slope_short_pct"],
            "shared": ["momentum short/medium/long", "rsi_dev", "cmf", "volume_ratio_delta",
                       "rs_score_vs_benchmark", "trend_strength"],
            "feature_names": list(self.feature_names),
            "scaling": "z-score theo mean/std của tập train (lưu trong checkpoint)",
            "spec_version": self.spec_version,
        }

"""Interface + runtime checkpoint cho AI model của Signal Engine.

Quy ước:
- ``predict(features)`` là điểm vào DUY NHẤT. Model chưa có checkpoint ⇒ ``ModelNotTrainedError``.
- ``status()`` cho biết: ``MODEL_READY`` (checkpoint hợp lệ + runtime sẵn sàng),
  ``MODEL_UNAVAILABLE`` (có checkpoint nhưng không nạp được — sai format/feature spec),
  ``MODEL_NOT_TRAINED`` (không có checkpoint).
- ``describe()`` trả metadata kiến trúc + metrics lần huấn luyện gần nhất (hiển thị cho Admin).

Runtime SUY LUẬN thuần Python (dot product + hàm kích hoạt) ⇒ bản deploy KHÔNG phải thêm
numpy/torch vào ``requirements.txt``. Pipeline HUẤN LUYỆN dùng numpy + scikit-learn và chạy
OFFLINE bằng ``scripts/train_signal_models.py`` (xem ``requirements-train.txt``).
"""
from __future__ import annotations

import enum
import json
import math
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CHECKPOINT_FORMAT = 1


class ModelStatus(str, enum.Enum):
    MODEL_READY = "MODEL_READY"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    MODEL_NOT_TRAINED = "MODEL_NOT_TRAINED"


class ModelNotTrainedError(NotImplementedError):
    """Raise khi model chưa có checkpoint — KHÔNG được thay bằng prediction giả."""


def model_dir() -> Path:
    """Thư mục chứa checkpoint (đổi bằng ENV ``SIGNAL_MODEL_DIR``).

    Mặc định ``<repo>/models/signal_engine`` (file này nằm ở app/services/signal_engine/ai/).
    """
    default = Path(__file__).resolve().parents[4] / "models" / "signal_engine"
    return Path(os.environ.get("SIGNAL_MODEL_DIR") or default)


# Cache checkpoint theo (path, mtime, size) — tránh đọc lại file JSON ở MỌI request phân tích.
_CHECKPOINT_CACHE: dict[str, dict[str, Any]] = {}


def clear_checkpoint_cache() -> None:
    """Xoá cache checkpoint (gọi sau khi ghi file mới để lần đọc kế tiếp dùng bản mới)."""
    _CHECKPOINT_CACHE.clear()


def _read_checkpoint(path: Path) -> dict[str, Any]:
    stat = path.stat()
    key = f"{path}|{stat.st_mtime_ns}|{stat.st_size}"
    cached = _CHECKPOINT_CACHE.get(key)
    if cached is not None:
        return cached
    data = json.loads(path.read_text(encoding="utf-8"))
    if len(_CHECKPOINT_CACHE) >= 4:      # mỗi model 1 checkpoint — chặn phình bộ nhớ
        _CHECKPOINT_CACHE.clear()
    _CHECKPOINT_CACHE[key] = data
    return data


def _activate(name: str, value: float) -> float:
    if name == "tanh":
        return math.tanh(value)
    if name == "relu":
        return value if value > 0 else 0.0
    if name == "sigmoid":
        return 1.0 / (1.0 + math.exp(-max(-60.0, min(60.0, value))))
    if name in ("", "linear", "identity"):
        return value
    raise ValueError(f"activation không hỗ trợ: {name}")


@dataclass
class Prediction:
    """Kết quả dự đoán. Mọi trường số là ``None`` khi model chưa train.

    KHÔNG được điền giá trị ước lượng/mô phỏng vào đây: Admin phải phân biệt được
    "model chưa chạy" với "model dự đoán 62%".
    """

    model: str
    status: str = ModelStatus.MODEL_NOT_TRAINED.value
    direction: str | None = None          # BULLISH | BEARISH | NEUTRAL
    probability_up: float | None = None   # 0..1
    confidence: float | None = None       # 0..1
    horizon_days: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def trained(self) -> bool:
        return self.status == ModelStatus.MODEL_READY.value

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "status": self.status,
            "trained": self.trained,
            "direction": self.direction,
            "probability_up": self.probability_up,
            "confidence": self.confidence,
            "horizon_days": self.horizon_days,
            "detail": self.detail,
        }


class AIModel(ABC):
    """Base class cho mọi model (spec §8)."""

    name: str = "base"
    version: str = "0.0.0"
    artifact_name: str = ""
    feature_names: tuple[str, ...] = ()
    spec_version: str = ""
    horizon_days: int = 10

    def __init__(self, cfg: dict | None = None) -> None:
        self.cfg = cfg or {}
        ai_cfg = self.cfg.get("ai") or {}
        self.bullish_threshold = float(ai_cfg.get("probability_bullish", 0.55))
        self.bearish_threshold = float(ai_cfg.get("probability_bearish", 0.45))
        self._checkpoint: dict[str, Any] | None = None
        self._loaded = False
        self._load_error: str | None = None

    # -- vòng đời ---------------------------------------------------------
    def artifact_path(self) -> Path:
        return model_dir() / self.artifact_name if self.artifact_name else model_dir()

    def load(self) -> bool:
        """Nạp checkpoint nếu có. Trả ``True`` khi model sẵn sàng suy luận."""
        if self._loaded:
            return True
        path = self.artifact_path()
        if not self.artifact_name or not path.exists():
            self._loaded = False
            self._load_error = None
            return False
        try:
            data = _read_checkpoint(path)
            if int(data.get("format") or 0) != CHECKPOINT_FORMAT:
                raise ValueError(f"format checkpoint {data.get('format')} != {CHECKPOINT_FORMAT}")
            if self.spec_version and str(data.get("spec_version") or "") != self.spec_version:
                raise ValueError("feature spec version không khớp — cần train lại model")
            if tuple(data.get("feature_names") or ()) != tuple(self.feature_names):
                raise ValueError("danh sách feature không khớp — cần train lại model")
            layers = data.get("layers") or []
            if not layers or not all(layer.get("weights") for layer in layers):
                raise ValueError("checkpoint thiếu trọng số")
            self._checkpoint = data
            self._loaded = True
            self._load_error = None
        except Exception as exc:  # noqa: BLE001 — checkpoint hỏng không được làm chết app
            self._checkpoint = None
            self._loaded = False
            self._load_error = str(exc)
        return self._loaded

    def status(self) -> str:
        if self.load():
            return ModelStatus.MODEL_READY.value
        if self.artifact_name and self.artifact_path().exists():
            return ModelStatus.MODEL_UNAVAILABLE.value   # có file nhưng không nạp được
        return ModelStatus.MODEL_NOT_TRAINED.value

    def ready(self) -> bool:
        return self.status() == ModelStatus.MODEL_READY.value

    def checkpoint_info(self) -> dict[str, Any]:
        """Metadata của checkpoint đang dùng (rỗng nếu chưa có)."""
        if not self.load():
            return {}
        data = self._checkpoint or {}
        return {
            "version": data.get("version"),
            "trained_at": data.get("trained_at"),
            "horizon_days": data.get("horizon_days"),
            "metrics": data.get("metrics") or {},
            "label_rule": data.get("label_rule"),
            "train_symbols": data.get("train_symbols") or [],
            "feature_spec_version": data.get("spec_version"),
        }

    # -- suy luận ---------------------------------------------------------
    @abstractmethod
    def build_vector(self, features: dict) -> list[float]:
        """Chuyển bộ feature của engine thành vector đúng thứ tự ``feature_names``."""

    def _forward(self, features_vector: list[float]) -> float:
        """MLP forward (pure Python): z-score → (ẩn: tanh) → (ra: sigmoid)."""
        data = self._checkpoint or {}
        scaling = data.get("scaling") or {}
        mean = scaling.get("mean") or []
        scale = scaling.get("scale") or []
        z: list[float] = []
        for index, value in enumerate(features_vector):
            mu = float(mean[index]) if index < len(mean) else 0.0
            sigma = float(scale[index]) if index < len(scale) else 1.0
            if not sigma:
                sigma = 1.0
            z.append(max(-6.0, min(6.0, (value - mu) / sigma)))
        for layer in data.get("layers") or []:
            weights = layer.get("weights") or []
            bias = layer.get("bias") or []
            activation = str(layer.get("activation") or "linear")
            out: list[float] = []
            for row_index, row in enumerate(weights):
                acc = float(bias[row_index]) if row_index < len(bias) else 0.0
                for weight, value in zip(row, z):
                    acc += float(weight) * value
                out.append(_activate(activation, acc))
            z = out
        return z[0] if z else 0.5

    def predict(self, features: dict) -> Prediction:
        """Suy luận. Model chưa train ⇒ raise ``ModelNotTrainedError``."""
        if not self.load():
            raise ModelNotTrainedError(
                f"{self.name} chưa có checkpoint hợp lệ ({self.artifact_name}). "
                "Chạy `py scripts/train_signal_models.py` để huấn luyện trước."
            )
        vector_values = self.build_vector(features)
        probability = max(0.0, min(1.0, self._forward(vector_values)))
        if probability >= self.bullish_threshold:
            direction = "BULLISH"
        elif probability <= self.bearish_threshold:
            direction = "BEARISH"
        else:
            direction = "NEUTRAL"
        info = self.checkpoint_info()
        return Prediction(
            model=self.name,
            status=ModelStatus.MODEL_READY.value,
            direction=direction,
            probability_up=round(probability, 4),
            confidence=round(min(1.0, abs(probability - 0.5) * 2.0), 4),
            horizon_days=self.horizon_days,
            detail={
                "feature_spec_version": info.get("feature_spec_version"),
                "trained_at": info.get("trained_at"),
                "test_accuracy": (info.get("metrics") or {}).get("accuracy"),
            },
        )

    def predict_safe(self, features: dict) -> Prediction:
        """Bọc ``predict`` để tầng trên không phải try/except — vẫn KHÔNG bịa kết quả."""
        try:
            return self.predict(features)
        except ModelNotTrainedError as exc:
            return Prediction(model=self.name, status=ModelStatus.MODEL_NOT_TRAINED.value, detail={"reason": str(exc)})
        except NotImplementedError as exc:
            return Prediction(model=self.name, status=ModelStatus.MODEL_NOT_TRAINED.value, detail={"reason": str(exc)})
        except Exception as exc:  # noqa: BLE001
            return Prediction(model=self.name, status=ModelStatus.MODEL_UNAVAILABLE.value, detail={"error": str(exc)})

    # -- huấn luyện (OFFLINE) ---------------------------------------------
    @staticmethod
    def _auc(y_true: Any, probabilities: Any) -> float | None:
        from sklearn.metrics import roc_auc_score
        if len(set(list(y_true))) < 2:
            return None
        return round(float(roc_auc_score(y_true, probabilities)), 4)

    def train(self, samples: list[dict], *, hidden: int = 16, test_fraction: float = 0.2,
              validation_fraction: float = 0.15, seed: int = 42, max_iter: int = 800,
              alpha: float = 1e-1,
              label_rule: str = "", train_symbols: list[str] | None = None) -> dict[str, Any]:
        """Huấn luyện từ ``[{"x": [...], "y": 0|1, "time": iso}, ...]`` rồi ghi checkpoint JSON.

        Quy trình (chống tự lừa mình):
        1. Chia theo THỜI GIAN: train (cũ) → validation → test (mới nhất).
        2. Huấn luyện 2 ứng viên head: logistic (linear) và MLP 1 lớp ẩn; chọn theo AUC
           trên validation — KHÔNG chọn trên test.
        3. Fit lại ứng viên thắng trên train+validation, đo trên test (metrics công bố)
           và ghi checkpoint (mean/std của tập fit được lưu để suy luận dùng lại).
        """
        if not self.feature_names:
            raise ValueError(f"{self.name}: chưa khai báo feature_names")
        if len(samples) < 200:
            raise ValueError(f"{self.name}: cần tối thiểu 200 mẫu, hiện có {len(samples)}")
        try:
            import numpy as np
            from sklearn.linear_model import LogisticRegression
            from sklearn.metrics import accuracy_score
            from sklearn.neural_network import MLPClassifier
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "Huấn luyện cần numpy + scikit-learn (pip install -r requirements-train.txt)."
            ) from exc

        ordered = sorted(samples, key=lambda item: str(item.get("time") or ""))
        x_matrix = np.asarray([item["x"] for item in ordered], dtype=float)
        y_vector = np.asarray([1 if item.get("y") else 0 for item in ordered], dtype=int)
        if x_matrix.shape[1] != len(self.feature_names):
            raise ValueError(f"{self.name}: vector {x_matrix.shape[1]} chiều != {len(self.feature_names)} feature")
        if len(set(y_vector.tolist())) < 2:
            raise ValueError(f"{self.name}: dataset chỉ có 1 lớp — không train được")

        total = len(ordered)
        test_size = max(20, int(round(total * test_fraction)))
        rest = total - test_size
        val_size = max(20, int(round(rest * validation_fraction)))
        fit_size = rest - val_size
        if fit_size < 100:
            raise ValueError(f"{self.name}: quá ít mẫu cho tập train ({fit_size}) — cần thêm dữ liệu")

        def scaled(fit_slice: slice):
            mean = x_matrix[fit_slice].mean(axis=0)
            scale = x_matrix[fit_slice].std(axis=0)
            scale[scale < 1e-9] = 1.0
            return mean, scale

        def candidates():
            return {
                "logistic": LogisticRegression(C=0.1, max_iter=2000, random_state=seed),
                "mlp": MLPClassifier(hidden_layer_sizes=(hidden,), activation="tanh", solver="adam",
                                     alpha=alpha, learning_rate_init=0.01, max_iter=max_iter,
                                     random_state=seed),
            }

        mean_fit, scale_fit = scaled(slice(0, fit_size))
        x_fit = (x_matrix[:fit_size] - mean_fit) / scale_fit
        y_fit = y_vector[:fit_size]
        x_val = (x_matrix[fit_size:rest] - mean_fit) / scale_fit
        y_val = y_vector[fit_size:rest]

        best_name, best_model, best_score = None, None, -1.0
        validation: dict[str, Any] = {}
        for name, model in candidates().items():
            model.fit(x_fit, y_fit)
            probability = model.predict_proba(x_val)[:, 1]
            auc = self._auc(y_val, probability)
            score = auc if auc is not None else -1.0
            validation[name] = {"val_auc": auc}
            if score > best_score:
                best_name, best_model, best_score = name, model, score
        if best_model is None:      # mọi ứng viên đều không tính được AUC → dùng logistic
            best_name = "logistic"
            best_model = candidates()["logistic"]

        # Fit lại trên train + validation (KHÔNG chạm test) rồi đo trên test.
        mean, scale = scaled(slice(0, rest))
        x_train_all = (x_matrix[:rest] - mean) / scale
        y_train_all = y_vector[:rest]
        x_test = (x_matrix[rest:] - mean) / scale
        y_test = y_vector[rest:]
        best_model.fit(x_train_all, y_train_all)

        probabilities = best_model.predict_proba(x_test)[:, 1]
        predicted = (probabilities >= 0.5).astype(int)
        majority = float(max(y_test.mean(), 1.0 - y_test.mean())) if len(y_test) else 0.0
        metrics = {
            "samples": int(total),
            "train_samples": int(rest),
            "test_samples": int(len(y_test)),
            "head": best_name,
            "validation": validation,
            "accuracy": round(float(accuracy_score(y_test, predicted)), 4),
            "majority_rate_test": round(majority, 4),
            "auc": self._auc(y_test, probabilities),
            "positive_rate": round(float(y_vector.mean()), 4),
            "iterations": int(getattr(best_model, "n_iter_", 0) or 0),
            "split": "time-based: train+validation (cũ) → test (mới nhất)",
        }

        if best_name == "logistic":
            layers = [{
                "activation": "sigmoid",
                "weights": np.round(best_model.coef_, 6).tolist(),
                "bias": np.round(best_model.intercept_, 6).tolist(),
            }]
        else:
            layers = []
            for index, (weights, biases) in enumerate(zip(best_model.coefs_, best_model.intercepts_)):
                is_output = index == len(best_model.coefs_) - 1
                layers.append({
                    "activation": "sigmoid" if is_output else "tanh",
                    "weights": np.round(weights, 6).tolist(),
                    "bias": np.round(biases, 6).tolist(),
                })

        checkpoint = {
            "format": CHECKPOINT_FORMAT,
            "name": self.name,
            "version": self.version,
            "spec_version": self.spec_version,
            "feature_names": list(self.feature_names),
            "horizon_days": self.horizon_days,
            "scaling": {
                "mean": [round(float(v), 6) for v in mean.tolist()],
                "scale": [round(float(v), 6) for v in scale.tolist()],
            },
            "layers": layers,
            "label_rule": label_rule or "forward return > 0 ⇒ 1",
            "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "train_symbols": sorted(set(train_symbols or [])),
            "metrics": metrics,
        }

        path = self.artifact_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(path.name + ".tmp")
        tmp_path.write_text(json.dumps(checkpoint, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(path)

        clear_checkpoint_cache()
        self._checkpoint = checkpoint
        self._loaded = True
        self._load_error = None
        return metrics

    # -- metadata ---------------------------------------------------------
    @abstractmethod
    def describe(self) -> dict[str, Any]:
        raise NotImplementedError

"""AI models cho VinaFintech Signal Engine.

Cơ chế (spec §8):
- Mỗi adapter có interface thật (``AIModel.predict``), metadata kiến trúc thật và runtime
  suy luận THUẦN PYTHON từ checkpoint JSON (``models/signal_engine/*.json``).
- Model chưa có checkpoint ⇒ ``status = MODEL_NOT_TRAINED`` và ``predict()`` **raise** —
  KHÔNG sinh prediction giả để hiển thị như prediction thật.
- Có checkpoint hợp lệ ⇒ adapter chuyển ``MODEL_READY``, ``probability_up`` được tính từ
  trọng số đã học và được đưa vào Signal Score (trọng số ``ai`` trong config).
- Huấn luyện OFFLINE: ``py scripts/train_signal_models.py`` (numpy + scikit-learn,
  xem ``requirements-train.txt``). Đổi thứ tự feature ⇒ tăng ``vector.SPEC_VERSION`` và
  train lại, vì checkpoint cũ sẽ bị từ chối nạp.
"""
from app.services.signal_engine.ai.base import (  # noqa: F401
    AIModel,
    ModelNotTrainedError,
    ModelStatus,
    Prediction,
)
from app.services.signal_engine.ai.cmdmamba import CMDMambaModel  # noqa: F401
from app.services.signal_engine.ai.ensemble import EnsembleModel  # noqa: F401
from app.services.signal_engine.ai.wavelet_transformer import WaveletTransformerModel  # noqa: F401

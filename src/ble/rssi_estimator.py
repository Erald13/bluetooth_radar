"""RSSI smoothing + approximate distance estimation.

Distance is an ESTIMATE based on the log-distance path loss model:

    d(m) = 10 ^ ((tx_power − rssi) / (10 · n))

where:
    tx_power = RSSI measured at 1 m (typical BLE: −50 to −70 dBm)
    rssi     = measured RSSI
    n        = path loss exponent (2.0 = free space, 2.7–3.5 = indoor)

BLE RSSI fluctuates ±10 dBm with body, orientation, obstacles and BLE
channel hopping. Use the output for *coarse proximity buckets*
(near / mid / far), NOT for precision ranging. Confidence reflects how
many samples the EMA has accumulated, not geometric accuracy.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import Optional


@dataclass
class DistanceEstimate:
    """One estimation result for a single device update."""
    address: str
    raw_rssi: int
    smoothed_rssi: float
    distance_m: float              # ESTIMATE — see module docstring
    confidence: str                # 'low' | 'medium' | 'high'
    samples: int                   # samples the EMA has seen
    tx_power_used: int             # dBm at 1 m used in the formula
    path_loss_exponent: float
    rejected: bool = False         # True if this sample was filtered


class EmaFilter:
    """Exponential moving average filter.

    new = alpha * sample + (1 - alpha) * old
    Smaller alpha → smoother but slower to react. Typical BLE: 0.2–0.4.
    """
    __slots__ = ("alpha", "min_samples", "_value", "_count")

    def __init__(self, alpha: float = 0.3, min_samples: int = 1):
        if not 0 < alpha <= 1:
            raise ValueError(f"alpha must be in (0, 1], got {alpha}")
        self.alpha = alpha
        self.min_samples = min_samples
        self._value: Optional[float] = None
        self._count = 0

    def update(self, sample: float) -> float:
        self._count += 1
        if self._value is None:
            self._value = float(sample)
        else:
            self._value = (self.alpha * float(sample)
                           + (1.0 - self.alpha) * self._value)
        return self._value

    @property
    def value(self) -> Optional[float]:
        return self._value

    @property
    def count(self) -> int:
        return self._count

    @property
    def ready(self) -> bool:
        return self._value is not None and self._count >= self.min_samples

    def reset(self) -> None:
        self._value = None
        self._count = 0


class RssiEstimator:
    """Stateful per-device EMA smoother + distance estimator.

    One instance is shared across all devices; internal state is keyed by
    address and guarded by a lock (safe to call from binder threads).
    """

    # Typical BLE Tx power at 1 m. Override per-device if the advertisement
    # carries a TX Power field (some devices advertise it; many don't).
    DEFAULT_TX_POWER = -59
    # Free-space path loss exponent. Indoor: 2.7–3.5.
    DEFAULT_PATH_LOSS_EXPONENT = 2.0

    # Outlier rejection: reject a sample if it jumps more than this many
    # dBm away from the current smoothed value (after warm-up).
    MAX_JUMP_DBM = 15.0
    WARMUP_SAMPLES = 3

    def __init__(self,
                 alpha: float = 0.3,
                 tx_power: int = DEFAULT_TX_POWER,
                 path_loss_exponent: float = DEFAULT_PATH_LOSS_EXPONENT,
                 outlier_rejection: bool = True):
        if path_loss_exponent <= 0:
            raise ValueError("path_loss_exponent must be > 0")
        self.alpha = alpha
        self.default_tx_power = int(tx_power)
        self.path_loss_exponent = float(path_loss_exponent)
        self.outlier_rejection = outlier_rejection

        self._filters: dict[str, EmaFilter] = {}
        self._tx_power_cache: dict[str, int] = {}
        self._lock = Lock()

    # ---- public API ----
    def update(self, address: str, raw_rssi: int,
               tx_power: Optional[int] = None) -> DistanceEstimate:
        """Feed one RSSI sample; return a smoothed distance estimate."""
        raw_rssi = int(raw_rssi)
        with self._lock:
            if tx_power is not None:
                self._tx_power_cache[address] = int(tx_power)

            filt = self._filters.get(address)
            if filt is None:
                filt = EmaFilter(alpha=self.alpha)
                self._filters[address] = filt

            rejected = False
            if (self.outlier_rejection
                    and filt.count >= self.WARMUP_SAMPLES
                    and filt.value is not None
                    and abs(raw_rssi - filt.value) > self.MAX_JUMP_DBM):
                rejected = True
                smoothed = filt.value
            else:
                smoothed = filt.update(raw_rssi)

            samples = filt.count
            tp = self._tx_power_cache.get(address, self.default_tx_power)

        distance = self.rssi_to_distance(
            smoothed, tp, self.path_loss_exponent)
        return DistanceEstimate(
            address=address,
            raw_rssi=raw_rssi,
            smoothed_rssi=round(smoothed, 2),
            distance_m=round(distance, 2),
            confidence=self._confidence(samples, rejected),
            samples=samples,
            tx_power_used=tp,
            path_loss_exponent=self.path_loss_exponent,
            rejected=rejected,
        )

    def reset(self, address: Optional[str] = None) -> None:
        with self._lock:
            if address is None:
                self._filters.clear()
                self._tx_power_cache.clear()
            else:
                self._filters.pop(address, None)
                self._tx_power_cache.pop(address, None)

    def current_smoothed(self, address: str) -> Optional[float]:
        with self._lock:
            f = self._filters.get(address)
            return f.value if f else None

    # ---- static helpers ----
    @staticmethod
    def rssi_to_distance(
        rssi: float,
        tx_power: int = DEFAULT_TX_POWER,
        path_loss_exponent: float = DEFAULT_PATH_LOSS_EXPONENT,
    ) -> float:
        """Log-distance path loss → meters. ESTIMATE only.

        See module docstring for caveats.
        """
        if path_loss_exponent <= 0:
            raise ValueError("path_loss_exponent must be > 0")
        exponent = (tx_power - rssi) / (10.0 * path_loss_exponent)
        # Clamp so pathological inputs (-200 dBm, +40 dBm) still return
        # a finite, sane number instead of 1e-20 or 1e+20.
        exponent = max(-3.0, min(3.0, exponent))
        return float(10.0 ** exponent)

    # ---- internals ----
    @staticmethod
    def _confidence(samples: int, rejected: bool) -> str:
        if rejected or samples < 3:
            return "low"
        if samples < 10:
            return "medium"
        return "high"
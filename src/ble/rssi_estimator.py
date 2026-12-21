"""RSSI smoothing + approximate distance estimation.

Distance is an ESTIMATE based on the log-distance path loss model:

    d(m) = 10 ^ ((ref_rssi − rssi) / (10 · n))

where:
    ref_rssi = RSSI measured at 1 m (typical BLE: −50 to −70 dBm)
    rssi     = measured RSSI
    n        = path loss exponent (2.0 = free space, 2.7–3.5 = indoor)

Note on the advertised "TX Power Level" field: it is the transmit power at
the antenna (typically −20…+12 dBm), NOT the RSSI at 1 m. It is converted
to a 1 m reference by subtracting the free-space loss at 1 m on 2.4 GHz
(about 41 dB) — see `advertised_tx_to_reference`.

BLE RSSI fluctuates ±10 dBm with body, orientation, obstacles and BLE
channel hopping. Use the output for *coarse proximity buckets*
(near / mid / far), NOT for precision ranging. Confidence reflects how
many samples the EMA has accumulated, not geometric accuracy.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import Optional

# Free-space path loss at 1 m, 2.4 GHz.
FSPL_1M_DB = 41.0
REF_RSSI_MIN, REF_RSSI_MAX = -100, -30


def advertised_tx_to_reference(tx_power_dbm: int) -> int:
    """Convert an advertised TX power (dBm) to an expected RSSI at 1 m."""
    ref = round(float(tx_power_dbm) - FSPL_1M_DB)
    return int(max(REF_RSSI_MIN, min(REF_RSSI_MAX, ref)))


@dataclass
class DistanceEstimate:
    """One estimation result for a single device update."""
    address: str
    raw_rssi: int
    smoothed_rssi: float
    distance_m: float              # ESTIMATE — see module docstring
    confidence: str                # 'low' | 'medium' | 'high'
    samples: int                   # samples the EMA has seen
    tx_power_used: int             # expected RSSI (dBm) at 1 m used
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

    # Typical RSSI at 1 m for BLE devices that do not advertise TX power.
    DEFAULT_TX_POWER = -59
    # Free-space path loss exponent. Indoor: 2.7–3.5.
    DEFAULT_PATH_LOSS_EXPONENT = 2.0

    # Outlier rejection: reject a sample if it jumps more than this many
    # dBm away from the current smoothed value (after warm-up).
    MAX_JUMP_DBM = 15.0
    WARMUP_SAMPLES = 3
    # If this many samples in a row are "outliers", the device really moved:
    # restart the filter from the new level instead of rejecting forever.
    MAX_REJECT_STREAK = 4

    def __init__(self,
                 alpha: float = 0.3,
                 tx_power: int = DEFAULT_TX_POWER,
                 path_loss_exponent: float = DEFAULT_PATH_LOSS_EXPONENT,
                 outlier_rejection: bool = True):
        if path_loss_exponent <= 0:
            raise ValueError("path_loss_exponent must be > 0")
        self.alpha = alpha
        self.default_tx_power = int(tx_power)   # RSSI at 1 m (dBm)
        self.path_loss_exponent = float(path_loss_exponent)
        self.outlier_rejection = outlier_rejection

        self._filters: dict = {}
        self._ref_cache: dict = {}       # address -> expected RSSI at 1 m
        self._reject_streak: dict = {}
        self._lock = Lock()

    # ---- public API ----
    def update(self, address: str, raw_rssi: int,
               tx_power: Optional[int] = None) -> DistanceEstimate:
        """Feed one RSSI sample; return a smoothed distance estimate.

        `tx_power` is the *advertised* TX power in dBm (if the device sent
        one); it is converted to a 1 m reference internally.
        """
        raw_rssi = int(raw_rssi)
        with self._lock:
            if tx_power is not None:
                self._ref_cache[address] = advertised_tx_to_reference(
                    tx_power)

            filt = self._filters.get(address)
            if filt is None:
                filt = EmaFilter(alpha=self.alpha)
                self._filters[address] = filt

            rejected = False
            if (self.outlier_rejection
                    and filt.count >= self.WARMUP_SAMPLES
                    and filt.value is not None
                    and abs(raw_rssi - filt.value) > self.MAX_JUMP_DBM):
                streak = self._reject_streak.get(address, 0) + 1
                if streak >= self.MAX_REJECT_STREAK:
                    # Sustained change → trust it and start over.
                    filt.reset()
                    smoothed = filt.update(raw_rssi)
                    streak = 0
                else:
                    rejected = True
                    smoothed = filt.value
                self._reject_streak[address] = streak
            else:
                self._reject_streak[address] = 0
                smoothed = filt.update(raw_rssi)

            samples = filt.count
            ref = self._ref_cache.get(address, self.default_tx_power)

        distance = self.rssi_to_distance(
            smoothed, ref, self.path_loss_exponent)
        return DistanceEstimate(
            address=address,
            raw_rssi=raw_rssi,
            smoothed_rssi=round(smoothed, 2),
            distance_m=round(distance, 2),
            confidence=self._confidence(samples, rejected),
            samples=samples,
            tx_power_used=ref,
            path_loss_exponent=self.path_loss_exponent,
            rejected=rejected,
        )

    def reset(self, address: Optional[str] = None) -> None:
        with self._lock:
            if address is None:
                self._filters.clear()
                self._ref_cache.clear()
                self._reject_streak.clear()
            else:
                self._filters.pop(address, None)
                self._ref_cache.pop(address, None)
                self._reject_streak.pop(address, None)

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

        `tx_power` here is the expected RSSI at 1 m.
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
"""Prior risk estimates used before live estimates are warm, and by limit calibration.

Daily volatility of simple returns and a normal-regime correlation matrix. They are deliberately
round numbers close to the simulator's normal regime; the gateway replaces them with an EWMA
estimate after enough observations, and `docs/risk-methodology.md` shows the stressed version.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Final

PRIOR_SYMBOLS: Final = ("FUTA", "FUTB", "PERPX", "ETFX")

PRIOR_DAILY_VOL: Final = MappingProxyType(
    {"FUTA": 0.020, "FUTB": 0.027, "PERPX": 0.040, "ETFX": 0.012}
)

PRIOR_CORR: Final = (
    (1.00, 0.75, 0.40, 0.85),
    (0.75, 1.00, 0.30, 0.65),
    (0.40, 0.30, 1.00, 0.35),
    (0.85, 0.65, 0.35, 1.00),
)

# Correlations observed in the simulator's stress regime: everything moves together.
STRESS_CORR: Final = (
    (1.00, 0.90, 0.90, 0.95),
    (0.90, 1.00, 0.85, 0.90),
    (0.90, 0.85, 1.00, 0.90),
    (0.95, 0.90, 0.90, 1.00),
)

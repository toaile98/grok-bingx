"""Signal path: Strategy Bot -> Signal Validator -> Risk Engine -> Order Manager.

Every strategy decision becomes a ``Signal`` with a deterministic ``signal_id``. Nothing in this
package can reach an exchange by itself: it only calls the Risk Engine and the Order Manager, and
the Order Manager refuses any request that was not approved by the Risk Engine.
"""

from hedge_fund.signals.models import Signal
from hedge_fund.signals.pipeline import PipelineResult, SignalPipeline
from hedge_fund.signals.runner import BotRunner, open_position_view
from hedge_fund.signals.validator import SignalValidator, ValidationResult, enabled_bot_ids

__all__ = [
    "BotRunner",
    "PipelineResult",
    "Signal",
    "SignalPipeline",
    "SignalValidator",
    "ValidationResult",
    "enabled_bot_ids",
    "open_position_view",
]

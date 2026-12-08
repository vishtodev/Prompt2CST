"""Training-data layer for Prompt2CST's own antenna-design model.

Version 1 covers the probe-fed rectangular patch family only.  Records are
exported as JSON Lines by ``convert.export_dataset`` from existing,
approval-gated CST runs; nothing here contacts CST or trains a model.
"""

from .schema import SCHEMA_VERSION

__all__ = ["SCHEMA_VERSION"]

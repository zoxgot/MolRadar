"""Экономический радар молекул: клинические таблицы Excel -> рейтинг выгодности для производства."""
from .pipeline import RadarResult, run_radar

__all__ = ["run_radar", "RadarResult"]
__version__ = "1.0.0"

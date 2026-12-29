"""Locate packaged inputs independently of the process working directory."""

from pathlib import Path

TRANSLATION_DIR = Path(__file__).resolve().parent / "translation"

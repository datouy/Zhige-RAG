"""Zhige release metadata shared by the API, logs and deployment manifests."""
from __future__ import annotations

import os

APP_NAME = "Zhige"
APP_SLUG = "zhige"
APP_VERSION = os.getenv("APP_VERSION", "0.4.0").strip() or "0.4.0"

__all__ = ["APP_NAME", "APP_SLUG", "APP_VERSION"]

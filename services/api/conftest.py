"""Rend le paquet `app` importable par pytest, depuis la racine du dépôt."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

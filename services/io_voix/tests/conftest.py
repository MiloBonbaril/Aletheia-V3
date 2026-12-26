"""Pas de carte son dans les tests : `import sounddevice` ouvre le serveur audio, absent en CI."""

import sys
from unittest.mock import MagicMock

sys.modules["sounddevice"] = MagicMock()

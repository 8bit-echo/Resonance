"""DroppedNeedle's entrypoint for Resonance (`plugin:Resonance` in plugin.toml).

The code lives in the resonance/ package beside this file; see its
__init__.py for what the plugin does and where each part is. This file only
makes that package importable and hands the host the plugin class.

The host (v3.4.0) runs `python3 -m droppedneedle_plugin` from the plugin's
data folder, with this folder only on PYTHONPATH. `-m` puts the working folder
first on sys.path, so anything named `resonance` in the data folder would win
the import. This folder is therefore moved to the front before importing.
"""

import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
while _HERE in sys.path:
    sys.path.remove(_HERE)
sys.path.insert(0, _HERE)

from resonance import DEFAULTS, PLUGIN_API_VERSION, VERSION, Config, Resonance  # noqa: E402 - needs the path above

__all__ = ["DEFAULTS", "PLUGIN_API_VERSION", "VERSION", "Config", "Resonance"]

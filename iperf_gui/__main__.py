import sys
import tempfile
from pathlib import Path

if sys.stderr is None:      # a Windows app has no console, so keep messages in a file
    try:
        sys.stdout = sys.stderr = open(Path(tempfile.gettempdir(), "iperf-gui-log.txt"), "w",
                                       encoding="utf-8", buffering=1)
    except OSError:
        pass

from iperf_gui.app import main  # noqa: E402

if __name__ == "__main__":
    main()

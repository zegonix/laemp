import os
import sys

sys.dont_write_bytecode = True
_HERE = os.path.dirname(os.path.abspath(__file__))
_PCBKIT = os.path.dirname(_HERE)
if _PCBKIT not in sys.path:
    sys.path.insert(0, _PCBKIT)
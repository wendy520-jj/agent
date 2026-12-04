"""One new authorized run; reuse existing hybrid runner with isolated output."""
import importlib
from pathlib import Path
runner=importlib.import_module('reports.a9-local-hybrid.run_group')
runner.ROOT=Path(__file__).resolve().parent
if __name__=='__main__':runner.main()

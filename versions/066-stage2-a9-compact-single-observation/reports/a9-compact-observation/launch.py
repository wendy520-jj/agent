"""New user-authorized observation; reuse frozen runner, change output root only."""
import importlib
from pathlib import Path
runner=importlib.import_module('reports.a9-compact-input.run_group')
runner.ROOT=Path(__file__).resolve().parent
if __name__=='__main__': runner.main()

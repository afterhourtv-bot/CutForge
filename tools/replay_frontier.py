"""Run the 20 real exports in order on this build. Never reuse a proof directory."""
import runpy,sys
from pathlib import Path
if not __debug__:raise SystemExit('Verification requires Python assertions.')
root=Path(sys.argv[1]).resolve()
root.mkdir(exist_ok=False)
for i in range(1,21):
    script=Path(__file__).resolve().with_name('prove_frontier.py')
    sys.argv=[str(script),str(root),str(i)]
    runpy.run_path(str(script),run_name='__main__')

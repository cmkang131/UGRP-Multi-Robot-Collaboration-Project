"""Copy from the train snapshot every local module reachable (static imports, incl. lazy ones in functions) from the
student runner/worker/recovery scripts that the wide snapshot tree does not have. Prints what it copied and what stays missing."""
import ast, shutil, sys
from pathlib import Path
out, train = Path(sys.argv[1]), Path(sys.argv[2])
tops = {'harness', 'sim', 'scripts', 'calibration', 'config', 'third_party', 'maps'}
def find(root, m):
    p = root / (m.replace('.', '/') + '.py')
    if p.exists(): return p
    p = root / m.replace('.', '/') / '__init__.py'
    return p if p.exists() else None
copied, seen, stack = [], set(), ['scripts.run_grasp_act_student', 'scripts.grasp_act_student_worker', 'scripts.run_grasp_act_recovery']
while stack:
    m = stack.pop()
    if m in seen: continue
    seen.add(m)
    f = find(out, m)
    if f is None:
        g = find(train, m)
        if g is not None:
            dst = out / g.relative_to(train); dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(g, dst); copied.append(str(g.relative_to(train))); f = dst
    if f is None: continue
    for n in ast.walk(ast.parse(f.read_text())):
        names = []
        if isinstance(n, ast.Import): names = [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0: names = [n.module] + [n.module + '.' + a.name for a in n.names]
        for nm in names:
            if nm.split('.')[0] in tops and nm not in seen: stack.append(nm)
print('copied from train snapshot:', sorted(copied))
still = sorted(m for m in seen if find(out, m) is None and find(out, m.rsplit('.', 1)[0]) is None)
print('still unresolved (lazy/optional):', still)

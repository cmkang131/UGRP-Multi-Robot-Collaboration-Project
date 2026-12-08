"""The ORIGINAL (unpatched) GraspActor.load must refuse the masked checkpoint (never silently run it with full history); the patched loader accepts it and old checkpoints still load."""
import sys, importlib.util
sys.path.insert(0, '<LOCAL_ROOT>/train/src')
spec = importlib.util.spec_from_file_location('stock_policy', '<LOCAL_ROOT>/histmask/grasp_act_policy.orig.py')
stock = importlib.util.module_from_spec(spec); spec.loader.exec_module(stock)
import harness.grasp_act_policy as patched
masked = sys.argv[1]; old = sys.argv[2]
try:
    stock.GraspActor.load(masked); print('STOCK LOADER ACCEPTED masked model: BAD')
except ValueError as e:
    print('stock loader rejects masked checkpoint:', e)
a = patched.GraspActor.load(masked); print('patched loader: masked model history_mask =', a.history_mask)
b = patched.GraspActor.load(old); print('patched loader: old model history_mask =', b.history_mask)
s = stock.GraspActor.load(old); print('stock loader still loads old model: ok')

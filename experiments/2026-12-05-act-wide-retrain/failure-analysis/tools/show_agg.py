import json,sys
d=json.load(open(sys.argv[1]))
print({k:d[k] for k in ("tag","episodes_planned","episodes_with_summary","lift_success","release_success","physical_success_lift_and_release","by_kind","failure_reasons","not_complete")})
ok=d["episodes"]
z=sum(1 for e in ok if e.get("wheel_rows")==0)
print("zero-wheel episodes:",z,"of",len(ok),"; lift among zero-wheel:",sum(1 for e in ok if e.get("wheel_rows")==0 and e.get("lift_success")),"; wheel_rows median",sorted(e.get("wheel_rows") or 0 for e in ok)[len(ok)//2])
print("lifted seeds:",[e["seed"] for e in ok if e.get("lift_success")],"full:",[e["seed"] for e in ok if e.get("physical_success")])
print("models:",set(e.get("model_sha256") for e in ok),"src:",set(e.get("source_sha") for e in ok))

import json
d=json.load(open("/home/ubuntu/train/out-mask1/summary.json"))
print({k:d.get(k) for k in ("status","complete","steps_completed","readback_verified","wall_s","history_causal_split_v1","training_rows","training_episodes","normalization")})
a=json.load(open("/home/ubuntu/train/out-mask1/step-008000/actor/adapter.json"))
print(a["schema"], a["history_causal_split_v1"], len(a["input_transform"]["columns"]), a["image_frontend"], a["done_mode"])
b=json.load(open("/home/ubuntu/train/models/solo-act-model-gseg-step4000/actor/adapter.json"))
print("stats equal to base:", all(a["stats"][k]==b["stats"][k] for k in ("state_mean","state_std","action_mean","action_std")))
print(open("/home/ubuntu/train/out-mask1/step-008000/actor/SHA256.json").read())

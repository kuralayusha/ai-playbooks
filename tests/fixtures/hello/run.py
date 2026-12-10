import datetime, json, os, sys, time

def env(path):
    out = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            if "=" in line:
                k, v = line.rstrip("\n").split("=", 1)
                out[k] = v
    return out

cfg = env(os.environ["AIPB_CONFIG"])
if os.environ.get("HELLO_SLEEP"):
    time.sleep(float(os.environ["HELLO_SLEEP"]))
msg = {"greeting": cfg.get("GREETING"), "at": datetime.datetime.now().isoformat()}
with open(os.environ["AIPB_STATE"], "w", encoding="utf-8") as f:
    json.dump(msg, f)
if cfg.get("HISTORY") != "none":
    day = datetime.date.today().isoformat()
    with open(os.path.join(os.environ["AIPB_DATA"], f"{day}.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(msg) + "\n")
from aipb import delivery, notify  # available because aipb run sets PYTHONPATH
try:
    chans = delivery.channels_for("hello")
except Exception:  # no delivery route set: this fixture then sends nothing
    chans = None
if chans is not None:
    res = notify.send(chans, f"Hello says {cfg.get('GREETING')}", "body çğüşöı", "warning", source="hello")
    print("notify", res)
print("said", cfg.get("GREETING"))
sys.exit(int(os.environ.get("HELLO_EXIT", "0")))

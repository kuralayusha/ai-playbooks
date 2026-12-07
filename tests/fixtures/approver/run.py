import json, os
from aipb import approvals

state_path = os.environ["AIPB_STATE"]
state = json.load(open(state_path)) if os.path.exists(state_path) else {"decided": []}
state["decided"] += approvals.take_decided("approver")
if not state.get("asked"):
    state["asked"] = approvals.request("approver", "journal-vacuum", "Vacuum the journal?", "Frees about 1 GB.")
json.dump(state, open(state_path, "w"))

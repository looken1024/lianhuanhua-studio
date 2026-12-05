import json, time, urllib.request

BASE = "http://127.0.0.1:8000"

def call(path, data=None, method=None):
    url = BASE + path
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method=method or ("POST" if data is not None else "GET"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read().decode())

p = call("/api/projects", {"title": "山那边的一封信", "brief":
    "抗战时期，一个山村少年替游击队送信。路上遇到暴雨、断桥和巡逻的伪军，"
    "他把信缝在草鞋底里，绕了一整夜山路。天亮时信送到了，他也第一次看见山那边的世界。",
    "template_id": 1, "chat_model_id": None, "image_model_id": None})
print("project", p["id"])
clar = call(f"/api/projects/{p['id']}/clarify", {})
print("questions", [q["title"] for q in clar["questions"]])
plan = call(f"/api/projects/{p['id']}/answers", {"answers": {"q1": "少年", "q2": "12 页", "q3": "经典连环画", "q4": "温暖励志", "q5": ""}})
print("plan pages", plan["page_count"], "degraded", plan.get("degraded"))
print("start", call(f"/api/projects/{p['id']}/start", {}))
for i in range(40):
    time.sleep(2)
    s = call(f"/api/projects/{p['id']}/state")
    print(s["project"]["status"], (s.get("job") or {}).get("progress"), (s.get("job") or {}).get("message"))
    if s["project"]["status"] in ("done", "failed", "canceled"):
        print("pages:", len(s["pages"]), "has_html", s["has_html"], "has_pdf", s["has_pdf"])
        print("sample page", s["pages"][0]["status"], s["pages"][0]["url"])
        break
print("events:", len(call(f"/api/projects/{p['id']}/events?after=0") if False else []))

"""Fill the tracker with sample calls via the real webhooks (server must be running).
Usage: python seed_demo.py           Delete calls.db afterwards to start clean."""
import json
import random
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

BASE = "http://localhost:8080"
CFG = json.load(open(__file__.replace("seed_demo.py", "config.json")))
people = [("0722111222", "Jane Wanjiku", "Kamau Hardware"), ("0711333444", "Peter Otieno", "Otieno Logistics"),
          ("0733555666", "", ""), ("0790777888", "Grace Muthoni", "Nairobi Supplies"),
          ("0101999000", "", ""), ("0745123456", "Ali Hassan", "Coast Traders")]
random.seed(4)
now = datetime.now()


def post(path, data, form=False):
    body = urllib.parse.urlencode(data).encode() if form else json.dumps(data).encode()
    req = urllib.request.Request(BASE + path, body, {"Content-Type":
                                 "application/x-www-form-urlencoded" if form else "application/json"})
    return urllib.request.urlopen(req).read().decode()


for i in range(60):
    num, name, _ = random.choice(people)
    t = now - timedelta(days=random.randint(0, 20), hours=random.randint(0, 9), minutes=random.randint(0, 59))
    t = t.replace(hour=max(8, min(t.hour, 18)))
    missed = random.random() < 0.18
    dur = 0 if missed else random.randint(15, 900)
    post(f"/webhook/phone?key={CFG['webhook_key']}", {
        "number": num, "name": name, "timestamp": t.strftime("%Y-%m-%d %H:%M:%S"), "duration": dur,
        "type": "missed" if missed else random.choice(["incoming", "incoming", "outgoing"])})

# One Africa's Talking call: start (isActive=1) then end (isActive=0) with a recording
print(post("/webhook/africastalking", {"sessionId": "ATVId_demo1", "isActive": "1", "direction": "Inbound",
           "callerNumber": "+254722111222", "destinationNumber": CFG["business_number"]}, form=True))
post("/webhook/africastalking", {"sessionId": "ATVId_demo1", "isActive": "0", "direction": "Inbound",
     "callerNumber": "+254722111222", "durationInSeconds": "214", "callSessionState": "Completed",
     "recordingUrl": "https://example.com/recording.mp3"}, form=True)
print("Seeded demo calls.")

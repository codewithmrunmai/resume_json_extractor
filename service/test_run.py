"""Run every scenario in order against a fresh database and print a status table.

Run:  python3 -m service.test_run
"""
import os
import tempfile

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")

from fastapi.testclient import TestClient  # noqa: E402
from service.app import app  # noqa: E402

c = TestClient(app)
TEXT = "Jane Doe\njane@example.com\nSkills: Python, SQL, FastAPI"


def show(step, r, extra=""):
    print(f"{step:<34} {r.status_code} {extra}")
    return r


def auth(token):
    return {"Authorization": f"Bearer {token}"}


show("signup alice", c.post("/signup", json={"username": "alice", "password": "secret1"}))
show("signup bob", c.post("/signup", json={"username": "bob", "password": "secret2"}))
show("signup alice again", c.post("/signup", json={"username": "alice", "password": "secret1"}))
show("login wrong password", c.post("/login", json={"username": "alice", "password": "nope!!"}))
alice = show("login alice", c.post("/login", json={"username": "alice", "password": "secret1"})).json()["access_token"]
bob = show("login bob", c.post("/login", json={"username": "bob", "password": "secret2"})).json()["access_token"]

show("create, no token", c.post("/resumes", json={"text": TEXT}))
show("create, garbage token", c.post("/resumes", json={"text": TEXT}, headers=auth("garbage")))
r = show("create (Idempotency-Key k-1)",
         c.post("/resumes", json={"text": TEXT}, headers={**auth(alice), "Idempotency-Key": "k-1"}))
rid = r.json()["id"]
r = c.post("/resumes", json={"text": TEXT}, headers={**auth(alice), "Idempotency-Key": "k-1"})
show("retry same key k-1", r, f"(replayed, same id: {r.json()['id'] == rid})"
     if r.headers.get("Idempotent-Replayed") else "")
show("alice reads own", c.get(f"/resumes/{rid}", headers=auth(alice)))
show("bob reads alice's", c.get(f"/resumes/{rid}", headers=auth(bob)))
show("read missing", c.get("/resumes/9999", headers=auth(alice)))
show("create, text too short", c.post("/resumes", json={"text": "too short"}, headers=auth(alice)))

burst = [c.post("/resumes", json={"text": TEXT}, headers=auth(bob)) for _ in range(8)]
print(f"{'8-request burst (bob)':<34} {' '.join(str(b.status_code) for b in burst)}"
      f"  Retry-After={burst[-1].headers.get('Retry-After')}")

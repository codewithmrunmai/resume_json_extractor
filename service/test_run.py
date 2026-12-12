"""Run every scenario in order against a fresh database and print a status table.

Run:  python3 -m service.test_run              # fake LLM (fast, no Ollama needed)
      REAL_LLM=1 MODEL=llama2 python3 -m service.test_run   # real Ollama calls (slow)
"""
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")

from fastapi.testclient import TestClient  # noqa: E402
import service.app as svc  # noqa: E402
from resume_parser import Resume  # noqa: E402

if not os.getenv("REAL_LLM"):  # swap only the LLM call; the API code under test is unchanged
    fake = Resume(name="Jane Doe", email="jane@example.com",
                  skills=["Python", "SQL", "FastAPI"], years_experience=3, jobs=[])
    svc.extract = lambda text: (fake, 1, [])

c = TestClient(svc.app)
TEXT = "Jane Doe\njane@example.com\nSkills: Python, SQL, FastAPI\nData Engineer, Acme Corp 2022 - Present"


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

# A burst = 8 requests at the SAME time (sent one-by-one, slow LLM calls let the bucket refill)
with ThreadPoolExecutor(8) as pool:
    burst = list(pool.map(lambda _: c.post("/resumes", json={"text": TEXT}, headers=auth(bob)), range(8)))
burst.sort(key=lambda b: b.status_code)
print(f"{'8-request burst (bob)':<34} {' '.join(str(b.status_code) for b in burst)}"
      f"  Retry-After={burst[-1].headers.get('Retry-After')}")
